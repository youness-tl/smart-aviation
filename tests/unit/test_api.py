"""Phase 6 : fonctions de l'API, du RAG, du simulateur et de la segmentation (sans réseau ni base)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from src.api import features, model_loader, rag_service
from src.api.main import anomaly_sequence, confidence
from src.api.schemas import FEATURES_SCHEMA, ChatRequest, DelayRequest, SensorReading
from src.ingestion import booking_simulator as sim
from src.processing.feature_contract import FEATURE_COLUMNS
from src.rag.indexer import chunk_markdown


# ---------------------------------------------------------------- features : mêmes définitions que Gold
def test_spark_day_of_week_convention():
    assert features.spark_dow(datetime(2026, 12, 6)) == 1    # dimanche
    assert features.spark_dow(datetime(2026, 12, 7)) == 2    # lundi
    assert features.spark_dow(datetime(2026, 12, 12)) == 7   # samedi


@pytest.mark.parametrize("code, group", [(None, "inconnu"), (0, "clair"), (3, "nuageux"), (45, "brouillard"),
                                         (61, "pluie"), (81, "pluie"), (73, "neige"), (95, "orage"), (90, "autre")])
def test_weather_groups_match_gold(code, group):
    assert features.weather_code_group(code) == group


def test_distance_and_rounding():
    cmn, cdg = features.airport("CMN"), features.airport("CDG")
    assert 1850 < features.haversine_km(cmn, cdg) < 1950
    assert features.nearest_hour(datetime(2026, 1, 1, 7, 31)) == datetime(2026, 1, 1, 8, 0)
    assert features.nearest_hour(datetime(2026, 1, 1, 7, 29)) == datetime(2026, 1, 1, 7, 0)


class FakeCursor:
    def __init__(self, rows):
        self.rows, self.last = rows, None

    def execute(self, sql, params=None):
        self.last = sql

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_build_features_from_request_without_network():
    req = DelayRequest(flight_iata="AT700", dep_iata="CMN", arr_iata="CDG",
                       sched_dep_utc=datetime(2026, 7, 4, 7, 0, tzinfo=timezone.utc))
    wx = {"wind_speed_kmh": 20.0, "wind_gusts_kmh": 35.0, "precipitation_mm": 0.0, "snowfall_cm": 0.0,
          "cloud_cover_pct": 10.0, "weather_group": "clair"}
    ff = features.build(req, lambda: FakeCursor([(5.0,), None, (0.01,), (0.8,)]), weather_fn=lambda ap, h: wx)
    row = ff.row
    assert ff.schedule.source == "request" and ff.weather_available
    assert row["dep_hour_local"] == 8          # Casablanca = UTC+1
    assert row["dep_dow"] == 7 and row["dep_month"] == 7   # samedi 4 juillet
    assert row["avg_dep_delay_7d_origin"] == 5.0 and row["avg_delay_7d_route"] is None
    assert ff.missing == ["avg_delay_7d_route"]
    X = FEATURES_SCHEMA.validate(ff.frame())
    assert list(X.columns) == FEATURE_COLUMNS and np.isnan(X.loc[0, "avg_delay_7d_route"])


def test_unknown_flight_raises():
    req = DelayRequest(flight_iata="ZZ999")
    with pytest.raises(features.FlightNotFound):
        features.resolve_schedule(req, lambda: FakeCursor([]))


def test_features_schema_rejects_out_of_range():
    row = {c: 1.0 for c in FEATURE_COLUMNS}
    row.update(airline_iata="AT", dep_weather_group="clair", arr_weather_group="pluie", dep_hour_local=25)
    with pytest.raises(Exception):
        FEATURES_SCHEMA.validate(pd.DataFrame([row]))


# ---------------------------------------------------------------- schémas Pydantic
def test_flight_number_normalized_and_validated():
    assert DelayRequest(flight_iata=" at 700 ").flight_iata == "AT700"
    for bad in ["A", "AT", "bad!", "AT12345"]:
        with pytest.raises(ValidationError):
            DelayRequest(flight_iata=bad)
    with pytest.raises(ValidationError):
        DelayRequest(flight_iata="AT700", unexpected=1)          # extra="forbid"
    with pytest.raises(ValidationError):
        ChatRequest(user_id=0, message="x")
    with pytest.raises(ValidationError):
        SensorReading(type="VIBRATION", value=float("nan"), timestamp=datetime.now(timezone.utc))


def test_confidence_levels():
    assert confidence(0.9, 0.5) == "high" and confidence(0.62, 0.5) == "medium" and confidence(0.55, 0.5) == "low"


# ---------------------------------------------------------------- anomalies
CONFIG = {"seq_len": 50, "sensor_order": ["TEMPERATURE", "VIBRATION", "PRESSION"], "threshold": 0.02,
          "normalization": {"TEMPERATURE": {"min": 60, "max": 110}, "VIBRATION": {"min": 20, "max": 120},
                            "PRESSION": {"min": 2.5, "max": 3.5}}}


def readings(n, vib=70.0):
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [SensorReading(type=t, value=v, timestamp=t0 + timedelta(minutes=2 * i))
            for i in range(n) for t, v in (("TEMPERATURE", 85.0), ("VIBRATION", vib), ("PRESSION", 3.0))]


def test_anomaly_sequence_padding_and_normalization():
    seq, n, padded, out = anomaly_sequence(readings(10), CONFIG)
    assert seq.shape == (50, 3) and n == 10 and padded == 40 and out == []
    assert np.allclose(seq, 0.5)               # valeurs nominales = milieu de plage
    seq, n, padded, _ = anomaly_sequence(readings(80), CONFIG)
    assert n == 50 and padded == 0             # on garde les 50 derniers pas


def test_anomaly_sequence_flags_out_of_range():
    _, _, _, out = anomaly_sequence(readings(5, vib=150.0), CONFIG)
    assert out == ["VIBRATION=150"]


# ---------------------------------------------------------------- cache des modèles
def make_client(versions):
    def search(query):
        return versions["list"]
    return SimpleNamespace(search_model_versions=search)


def version(v, stage="Staging"):
    return SimpleNamespace(version=str(v), current_stage=stage, run_id=f"run{v}", tags={"decision_threshold": "0.5"},
                           name="m")


def test_registry_cache_reloads_only_on_new_version(monkeypatch):
    monkeypatch.setattr(model_loader.settings.__class__, "model_check_s", 300, raising=False)
    now = {"t": 0.0}
    state = {"list": [version(1)]}
    loads = []
    reg = model_loader.RegistryModel("m", lambda c, v: (loads.append(v.version) or f"model{v.version}", {}),
                                     clock=lambda: now["t"], client_factory=lambda: make_client(state))
    assert reg.get().model == "model1"
    now["t"] = 100                         # avant le délai de vérification : cache
    state["list"] = [version(1), version(2)]
    assert reg.get().version == "1"
    now["t"] = 400                         # vérification : nouvelle version -> rechargement
    assert reg.get().version == "2"
    now["t"] = 800                         # même version : pas de rechargement
    reg.get()
    assert loads == ["1", "2"]
    state["list"] = [version(2), version(3, "Production")]
    now["t"] = 1200
    assert reg.get().stage == "Production"  # Production prioritaire sur Staging


def test_registry_keeps_cache_when_registry_down():
    now = {"t": 0.0}
    ok = {"up": True}

    def factory():
        if not ok["up"]:
            raise ConnectionError("mlflow down")
        return make_client({"list": [version(1)]})

    reg = model_loader.RegistryModel("m", lambda c, v: ("model", {}), clock=lambda: now["t"], client_factory=factory)
    reg.get()
    ok["up"], now["t"] = False, 10_000
    assert reg.get().version == "1"
    empty = model_loader.RegistryModel("m", lambda c, v: ("model", {}), client_factory=factory)
    with pytest.raises(model_loader.ModelUnavailable):
        empty.get()


# ---------------------------------------------------------------- RAG
def test_chunk_markdown_sections_and_titles():
    text = "# Titre\n\nIntro.\n\n## Section A\n" + "Phrase longue. " * 120 + "\n## Section B\nCourt."
    chunks = chunk_markdown(text, max_chars=500, overlap=100)
    assert chunks[0]["content"].startswith("Titre\nIntro")
    assert all(c["content"].startswith("Titre — Section A") for c in chunks if c["section"] == "Section A")
    assert sum(c["section"] == "Section A" for c in chunks) >= 3
    assert chunks[-1]["section"] == "Section B"


@pytest.mark.parametrize("message, codes", [
    ("Mon vol AT700 est-il retardé ?", ["AT700"]), ("et af1234 puis U2123 ?", ["AF1234", "U2123"]),
    ("En 2024 il y a eu 15 retards", []), ("vol AT700 et AT700", ["AT700"]),
])
def test_flight_codes(message, codes):
    assert rag_service.flight_codes(message) == codes


def test_rerank_prefers_keyword_overlap():
    rows = [("Document sur la météo et le vent", "a.md", "A", 0.60),
            ("Les bagages endommagés : réclamation sous 7 jours", "b.md", "B", 0.58)]
    ranked = rag_service.rerank("bagage endommagé réclamation", rows)
    assert ranked[0].source == "b.md"


def test_fallback_answer_uses_facts_then_documents():
    pred = {"flight": "AT700", "dep_iata": "CMN", "arr_iata": "CDG", "sched_dep_utc": "2026-12-10 07:00",
            "is_delayed": 1, "delay_minutes_predicted": 30, "probability": 0.7, "confidence": "medium",
            "model_version": "2", "model_stage": "Staging"}
    passage = rag_service.Passage("Titre\nCorps du document.", "x.md", "Titre", 0.7, 0.8)
    text = rag_service.fallback_answer("q", [passage], [pred], {"reservations": [], "recommendations": []})
    assert "AT700" in text and "70%" in text and "probabilité" in text and "Corps du document" in text
    none = rag_service.fallback_answer("q", [], [], {"reservations": [], "recommendations": []})
    assert "compagnie" in none


# ---------------------------------------------------------------- simulateur de réservations
def test_simulator_is_deterministic_and_marked_synthetic():
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    p1, f1, b1, t1 = sim.generate(80, 7, now)
    p2, _, b2, _ = sim.generate(80, 7, now)
    assert [b["prix"] for b in b1] == [b["prix"] for b in b2]
    assert all(p["email"].endswith("@sim.example.com") and p["nom"].startswith("SIM-") for p in p1)
    assert {t["profile"] for t in t1} <= {p.name for p in sim.PROFILES}
    future = [f for f in f1 if f["heure_dep"] > now.replace(tzinfo=None)]
    assert len(future) >= 14 * len(sim.ROUTES)
    assert all(f["heure_arr"] > f["heure_dep"] and f["aeroport_dep"] == "CMN" for f in f1)
    assert all(b["created_at"] < next(f["heure_dep"] for f in f1 if (f["numero_vol"], f["heure_dep"]) == b["flight"])
               for b in b1[:50])


def test_business_profile_pays_more():
    _, _, bookings, truth = sim.generate(300, 1, datetime(2026, 12, 9, tzinfo=timezone.utc))
    profile = {f"passager{i:05d}@{sim.SIM_DOMAIN}": t["profile"] for i, t in enumerate(truth, 1)}
    by = pd.DataFrame([{**b, "profile": profile[b["email"]]} for b in bookings]).groupby("profile")["prix"].mean()
    assert by["affaires_frequent"] > 2 * by["etudiant_petit_budget"]


# ---------------------------------------------------------------- segmentation et couche de service
def test_segment_names_are_unique_and_follow_dominant_trait():
    pytest.importorskip("pyspark")
    from src.ml.passenger_segmentation import PROFILE_FEATURES, name_segments

    means = {f: 1.0 for f in PROFILE_FEATURES}
    stds = {f: 1.0 for f in PROFILE_FEATURES}
    centers = {0: {**means, "share_business": 3.0}, 1: {**means, "share_long_haul": 3.0},
               2: {**means, "share_business": 2.5}}
    names = name_segments(centers, means, stds)
    assert names[0] == "affaires" and names[1] == "long-courrier" and len(set(names.values())) == 3


def test_serving_latest_uses_last_day_per_key():
    from src.serving.build_serving import latest, stats_tables

    df = pd.DataFrame({"flight_date": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-02", "2024-01-01"]).date,
                       "dep_iata": ["JFK", "JFK", "JFK", "LAX"], "arr_iata": ["LAX"] * 3 + ["JFK"],
                       "airline_iata": ["AA"] * 4, "avg_dep_delay_7d_origin": [10.0, 20.0, 22.0, 5.0],
                       "avg_delay_7d_route": [1.0, 2.0, 2.0, 3.0], "cancellation_rate_7d_airline": [0.01] * 4,
                       "traffic_index": [0.5, 0.7, 0.9, 0.4], "is_delayed": [1, 0, 1, 0],
                       "sched_dep_utc": pd.to_datetime(["2024-01-01 10:00", "2024-01-02 10:30", "2024-01-02 11:00",
                                                        "2024-01-01 10:00"])})
    out = latest(df, ["dep_iata"], "avg_dep_delay_7d_origin").set_index("dep_iata")
    assert out.loc["JFK", "value"] == 21.0 and out.loc["LAX", "value"] == 5.0
    tables = stats_tables(df)
    assert ("JFK", 10, 0.6) in tables["serving_traffic"][1]
    cols, rows = tables["serving_airline_stats"]
    aa = dict(zip(cols, rows[0]))
    assert aa["delay_rate_7d"] == 0.5 and aa["n_flights_7d"] == 4          # taux de retard du site web (Phase 9)
