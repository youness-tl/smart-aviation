"""Phase 9 : fonctions pures du site web (explication, tableau de bord, administration, réentraînement)."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder

from src.api import explain as ex
from src.api import web
from src.orchestration.airflow_client import verdict
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES


# ---------------------------------------------------------------- explication par occlusion
@pytest.fixture(scope="module")
def model_and_row():
    rng = np.random.default_rng(0)
    n = 400
    X = pd.DataFrame({c: rng.normal(10, 3, n) for c in NUMERIC_FEATURES})
    for c in CATEGORICAL_FEATURES:
        X[c] = rng.choice(["clair", "pluie", "orage"] if "weather" in c else ["AT", "AF"], n)
    y = (X[NUMERIC_FEATURES[0]] > 10).astype(int)          # seule la 1re variable compte
    pre = ColumnTransformer([("num", SimpleImputer(strategy="median"), NUMERIC_FEATURES),
                             ("cat", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL_FEATURES)])
    model = Pipeline([("pre", pre), ("clf", LogisticRegression(max_iter=1000))]).fit(X, y)
    row = X.iloc[[0]].copy()
    row[NUMERIC_FEATURES[0]] = 18.0                          # bien au-dessus de la médiane -> risque accru
    return model, row


def test_reference_values_use_training_medians(model_and_row):
    model, _ = model_and_row
    ref = ex.reference_values(model)
    assert set(NUMERIC_FEATURES) <= set(ref)
    assert ref["airline_iata"] == "__autre__"
    assert 8 < ref[NUMERIC_FEATURES[0]] < 12


def test_explain_ranks_the_driving_feature_first(model_and_row):
    model, row = model_and_row
    out = ex.explain(model, row, top=3)
    assert 1 <= len(out) <= 3
    first = out[0]
    assert first["feature"] == NUMERIC_FEATURES[0]
    assert first["effect"] > 0                               # 18 > médiane : augmente le risque
    assert first["value"] == 18.0
    assert first["label"] == ex.LABELS.get(first["feature"], first["feature"])
    assert all(abs(a["effect"]) >= abs(b["effect"]) for a, b in zip(out, out[1:]))


def test_explain_empty_when_row_is_the_reference(model_and_row):
    model, row = model_and_row
    ref = ex.reference_values(model)
    typical = row.copy()
    for c in NUMERIC_FEATURES + CATEGORICAL_FEATURES:
        typical[c] = ref[c]
    assert ex.explain(model, typical) == []


def test_explain_reports_missing_value_as_none(model_and_row):
    model, row = model_and_row
    r = row.copy()
    r[NUMERIC_FEATURES[0]] = np.nan                          # imputée par la médiane -> effet nul, ignorée
    assert all(e["feature"] != NUMERIC_FEATURES[0] for e in ex.explain(model, r, min_effect=0.0001))


# ---------------------------------------------------------------- tableau de bord
def test_summarize_counts_only_evaluated_routes():
    routes = [{"is_delayed": 1}, {"is_delayed": 0}, {"status": "inconnu"}]
    s = web.summarize({"vols_du_jour": 21}, routes)
    assert s == {"vols_du_jour": 21, "routes_surveillees": 3, "routes_evaluees": 2, "retards_prevus": 1}


def test_latest_monitoring_maps_metrics():
    rows = [("2026-12-09", "auc", 0.63), ("2026-12-09", "share_drifted_columns", 0.38),
            ("2026-12-09", "alert_level", 2.0), ("2026-12-09", "feature_drift:a", 0.1),
            ("2026-12-09", "feature_drift:b", 0.4), ("2026-01-02", "auc_daily", 0.7),
            ("2026-01-01", "auc_daily", 0.6)]
    m = web.latest_monitoring(rows)
    assert m["auc"] == 0.63 and m["drift_score"] == 0.38 and m["alert_level"] == 2.0
    assert m["run_date"] == "2026-12-09"
    assert [d["feature"] for d in m["top_drift"]] == ["b", "a"]
    assert [d["day"] for d in m["daily_auc"]] == ["2026-01-01", "2026-01-02"]


def test_latest_monitoring_empty():
    m = web.latest_monitoring([])
    assert m["auc"] is None and m["top_drift"] == [] and m["daily_auc"] == []


# ---------------------------------------------------------------- administration
def test_require_admin(monkeypatch):
    monkeypatch.setattr(web, "settings", replace(web.settings, admin_token=""))
    with pytest.raises(HTTPException) as e:
        web.require_admin("x")
    assert e.value.status_code == 503
    monkeypatch.setattr(web, "settings", replace(web.settings, admin_token="secret-de-test"))
    for bad in (None, "", "mauvais"):
        with pytest.raises(HTTPException) as e:
            web.require_admin(bad)
        assert e.value.status_code == 401
    assert web.require_admin("secret-de-test") is None


@pytest.mark.parametrize("state,tasks,expected", [
    ("running", {}, "en cours"),
    ("failed", {}, "ÉCHEC"),
    ("success", {"dataset_check": "skipped"}, "données identiques"),
    ("success", {"compare_promote": "success"}, "promu en Staging"),
    ("success", {"compare_promote": "skipped"}, "modèle en place conservé"),
])
def test_verdict(state, tasks, expected):
    assert expected in verdict(state, tasks)
