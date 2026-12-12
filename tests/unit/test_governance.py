"""Gouvernance et analyse : Great Expectations, cube, catalogue de métadonnées, RGPD (sans Spark ni base)."""
import json

import pandas as pd
import pytest
from fastapi import HTTPException

from src.api import analytics, privacy
from src.governance import catalog, rgpd_purge
from src.processing import ge_checks
from src.processing import quality_rules as qr


# ---------------------------------------------------------------- Great Expectations
def test_suite_is_derived_from_quality_rules():
    suite = ge_checks.expectations(qr.BTS_FLIGHTS, keys=["flight_date", "flight_number"], mostly=0.95)
    names = [m for m, _ in suite]
    assert names.count("expect_column_values_to_not_be_null") == len(qr.BTS_FLIGHTS["required"])
    assert names.count("expect_column_values_to_be_between") == len(qr.BTS_FLIGHTS["ranges"])
    assert names.count("expect_column_values_to_be_in_set") == len(qr.BTS_FLIGHTS["allowed"])
    assert names[-1] == "expect_compound_columns_to_be_unique"
    assert all(kw["mostly"] == 0.95 for m, kw in suite if "mostly" in kw)


def test_ge_detects_out_of_range_and_duplicates():
    from great_expectations.dataset import PandasDataset

    rules = {"required": ["airport_iata"], "ranges": {"temperature_2m": (-90, 60)}, "allowed": {}}
    df = pd.DataFrame({"airport_iata": ["CMN", "CMN", "CDG"], "obs": [1, 1, 2], "temperature_2m": [20.0, 20.0, 99.0]})
    results = ge_checks.run_suite(PandasDataset(df), ge_checks.expectations(rules, keys=["airport_iata", "obs"]))
    failed = {r["expectation"] for r in results if not r["success"]}
    assert failed == {"expect_column_values_to_be_between", "expect_compound_columns_to_be_unique"}
    summary = ge_checks.summarize("meteo", "sortie", results, len(df))
    assert not summary["success"] and summary["evaluated"] == len(results)


def test_quality_endpoint_reads_latest_results(tmp_path, monkeypatch):
    folder = tmp_path / "flights_bts"
    folder.mkdir()
    (folder / "latest_sortie.json").write_text(json.dumps({"table": "flights_bts", "stage": "sortie",
                                                           "success": True}), encoding="utf-8")
    monkeypatch.setattr(analytics, "GE_DIR", tmp_path)
    body = analytics.quality()
    assert body["all_passed"] and body["validations"][0]["table"] == "flights_bts"


# ---------------------------------------------------------------- cube
def test_cube_dimensions_are_validated_and_ordered():
    assert analytics.parse_dims("meteo_depart, compagnie") == ["compagnie", "meteo_depart"]
    assert analytics.parse_dims("") == []
    with pytest.raises(HTTPException):
        analytics.parse_dims("compagnie,pays")


def test_cube_rejects_unknown_sort_and_filter_outside_dims():
    with pytest.raises(HTTPException):
        analytics.cube(dims="compagnie", sort="nom; DROP TABLE x")
    with pytest.raises(HTTPException):
        analytics.cube(dims="compagnie", meteo_depart="pluie")


# ---------------------------------------------------------------- catalogue
def test_catalog_is_consistent():
    assert catalog.check() == []


def test_every_layer_is_catalogued_with_lineage():
    layers = {d["layer"] for d in catalog.DATASETS}
    assert {"source", "bronze", "silver", "gold", "serving"} <= layers
    edges = catalog.lineage()
    assert {"from": "silver.flights_bts", "to": "gold.cube_retards"} in edges
    assert {"from": "bronze.stream_bookings_cdc", "to": "silver.bookings_passagers"} in edges


def test_personal_data_always_has_a_measure():
    personal = [d for d in catalog.DATASETS if d["sensitivity"] == "personnelle"]
    assert personal and all(d["pii_columns"] and d["rgpd_measure"] for d in personal)


def test_catalog_load_without_scan_or_database(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog, "TECH_FILE", tmp_path / "absent.json")
    monkeypatch.setattr(catalog, "postgres_columns", lambda: {})
    body = catalog.load()
    assert len(body["datasets"]) == len(catalog.DATASETS) and body["technical_scan_at"] is None


# ---------------------------------------------------------------- RGPD
def test_erasure_condition_keeps_the_erasure_event():
    cond = rgpd_purge.erasure_condition([(42, 1_700_000_000_000), (7, 5)])
    assert cond.startswith("cdc_table = 'passagers'")
    assert "(id = 42 AND cdc_ts_ms < 1700000000000)" in cond and "(id = 7 AND cdc_ts_ms < 5)" in cond
    assert rgpd_purge.erasure_condition([]) is None


def test_erasure_condition_only_accepts_integers():
    with pytest.raises((TypeError, ValueError)):
        rgpd_purge.erasure_condition([("1 OR 1=1", 0)])


class FakeCursor:
    def __init__(self):
        self.sql, self.rowcount = [], 1

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))

    def fetchone(self):
        return (9,)


def test_erase_pseudonymises_and_records_the_request(monkeypatch):
    from contextlib import contextmanager

    cur = FakeCursor()

    @contextmanager
    def cursor():
        yield cur

    monkeypatch.setattr(privacy.db, "cursor", cursor)
    done = privacy.erase(5)
    joined = " | ".join(cur.sql)
    for table in ["sessions", "conversations", "notifications", "passenger_recommendations", "passenger_segments",
                  "comptes"]:
        assert f"DELETE FROM {table}" in joined
    assert "email = NULL" in joined and "telephone = NULL" in joined
    assert "INSERT INTO rgpd_demandes" in cur.sql[-1] and done["demande"] == 9
    assert "DELETE FROM passagers" not in joined     # la fiche reste (réservations comptables), sans identité


def test_delete_requires_explicit_confirmation():
    with pytest.raises(HTTPException) as e:
        privacy.delete_account(privacy.DeleteRequest(password="x", confirmation="oui"), None, None, {"id": 1})
    assert e.value.status_code == 422
