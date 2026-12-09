"""Phase 7 : règles d'alerte, rapport Evidently, exportateur Prometheus, webhook Alertmanager, configurations."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from src.monitoring import drift_report as dr
from src.monitoring import prometheus_exporter as ex

MONITORING = Path(__file__).resolve().parents[2] / "src" / "monitoring"


# ---------------------------------------------------------------- règles d'alerte
@pytest.mark.parametrize("metrics,expected", [
    ({"drift_score": 0.2, "auc": 0.8, "max_null_rate": 0.0}, []),
    ({"drift_score": 0.31}, ["DataDriftModerate"]),
    ({"drift_score": 0.5}, ["DataDriftModerate"]),          # strictement supérieur
    ({"drift_score": 0.51}, ["DataDriftHigh"]),             # rouge seulement, pas orange en plus
    ({"auc": 0.74}, ["ModelAUCDegraded"]),
    ({"auc": 0.75}, []),
    ({"max_null_rate": 0.06, "max_null_column": "x"}, ["DataQualityNulls"]),
    ({"drift_score": 0.4, "auc": 0.6}, ["DataDriftModerate", "ModelAUCDegraded"]),
])
def test_alert_rules(metrics, expected):
    assert [a.name for a in dr.alerts_for(metrics)] == expected


def test_alert_level():
    assert dr.alert_level([]) == 0
    assert dr.alert_level(dr.alerts_for({"drift_score": 0.4})) == 1
    assert dr.alert_level(dr.alerts_for({"drift_score": 0.4, "auc": 0.5})) == 2


def test_daily_auc_skips_single_class_days():
    df = pd.DataFrame({"flight_date": ["d1"] * 4 + ["d2"] * 2, "is_delayed": [0, 1, 0, 1, 1, 1],
                       "prediction": [0.1, 0.9, 0.2, 0.8, 0.5, 0.6]})
    assert dr.daily_auc(df) == {"d1": 1.0}


# ---------------------------------------------------------------- rapport Evidently (petit jeu synthétique)
def frame(rng, n, shift=0.0, labelled=True):
    x = rng.normal(shift, 1, n)
    df = pd.DataFrame({"x": x, "z": rng.normal(0, 1, n), "c": rng.choice(["a", "b"], n),
                       "flight_date": rng.choice(["2024-01-01", "2024-01-02"], n)})
    df.loc[df.sample(frac=0.1, random_state=1).index, "z"] = np.nan
    df["prediction"] = 1 / (1 + np.exp(-x))
    if labelled:
        df["is_delayed"] = (rng.random(n) < df["prediction"]).astype(int)
    return df


def test_report_detects_shift_and_computes_auc():
    rng = np.random.default_rng(0)
    metrics, report = dr.generate_daily_report(frame(rng, 2000), frame(rng, 1000, shift=2.0), None, ["x", "z"], ["c"])
    assert metrics["feature_drift"]["x"]["drifted"] and not metrics["feature_drift"]["c"]["drifted"]
    assert metrics["prediction_drift"] and metrics["labelled"]
    assert 0.6 < metrics["auc"] <= 1 and set(metrics["daily_auc"]) == {"2024-01-01", "2024-01-02"}
    assert metrics["max_null_column"] == "z" and metrics["max_null_rate"] == pytest.approx(0.1, abs=0.01)
    assert "DataQualityNulls" in [a["name"] for a in metrics["alerts"]]
    names = [m["metric"] for m in report.as_dict()["metrics"]]
    assert "DatasetDriftMetric" in names and "DatasetSummaryMetric" in names   # DataQualityPreset


def test_report_without_labels_skips_target_and_auc():
    rng = np.random.default_rng(1)
    metrics, _ = dr.generate_daily_report(frame(rng, 1000), frame(rng, 500, labelled=False), None, ["x", "z"], ["c"])
    assert not metrics["labelled"] and "auc" not in metrics and metrics["drift_score"] <= 0.5


# ---------------------------------------------------------------- exportateur
def test_exporter_families():
    rows = [("auc", 0.63, 100.0), ("share_drifted_columns", 0.38, 120.0), ("alert_level", 2, 120.0),
            ("feature_drift:distance_km", 0.02, 120.0), ("feature_drift:prediction", 0.3, 120.0), ("delay_rate", None, 1)]
    fams = {f.name: f for f in ex.build_families(rows, [("2024-01-25", 0.64)], [("2", 13)])}
    value = lambda name: fams[name].samples[0].value  # noqa: E731
    assert value("sa_model_auc") == 0.63 and value("sa_data_drift_score") == 0.38
    assert value("sa_monitoring_alert_level") == 2 and value("sa_monitoring_last_run_timestamp") == 120.0
    assert "sa_delay_rate" not in fams                               # valeur absente -> pas de série
    assert {s.labels["feature"] for s in fams["sa_feature_drift_score"].samples} == {"distance_km", "prediction"}
    assert fams["sa_model_auc_daily"].samples[0].labels == {"day": "2024-01-25"}
    assert fams["sa_predictions_logged"].samples[0].value == 13


def test_exporter_without_report_exposes_nothing_misleading():
    fams = {f.name: f for f in ex.build_families([], [], [])}
    assert "sa_model_auc" not in fams and "sa_monitoring_last_run_timestamp" not in fams


def test_alertmanager_payload_to_notifications():
    payload = {"status": "firing", "alerts": [
        {"status": "firing", "labels": {"alertname": "ModelAUCDegraded", "severity": "page"},
         "annotations": {"summary": "AUC 0.628 < 0.75"}, "fingerprint": "abc", "startsAt": "t0"},
        {"status": "resolved", "labels": {"alertname": "ModelAUCDegraded", "severity": "page"},
         "annotations": {}, "fingerprint": "abc", "startsAt": "t0"}]}
    rows = ex.notification_rows(payload)
    assert rows[0][0] == "[FIRING] ModelAUCDegraded (page) : AUC 0.628 < 0.75" and rows[0][1] == "alerte"
    assert rows[0][2] != rows[1][2]                      # déclenchement et résolution : deux notifications
    assert rows[0][2] == ex.notification_rows(payload)[0][2]   # même alerte renvoyée : même clé (idempotent)
    assert len(rows[0][2]) <= 100


# ---------------------------------------------------------------- configurations
def test_prometheus_rules_match_python_thresholds():
    rules = {r.get("alert") or r.get("record"): r for g in yaml.safe_load((MONITORING / "alertmanager_rules.yml")
             .read_text(encoding="utf-8"))["groups"] for r in g["rules"]}
    assert {"ModelAUCDegraded", "DataDriftHigh", "APIHighLatency"} <= set(rules)
    assert f"< {dr.AUC_RED}" in rules["ModelAUCDegraded"]["expr"] and rules["ModelAUCDegraded"]["for"] == "30m"
    assert f"> {dr.DRIFT_RED}" in rules["DataDriftHigh"]["expr"] and rules["DataDriftHigh"]["for"] == "1h"
    assert "> 0.5" in rules["APIHighLatency"]["expr"] and rules["APIHighLatency"]["for"] == "5m"
    assert "/chat" not in rules["sa:api_latency_seconds:p99"]["expr"]
    assert rules["ModelAUCDegraded"]["labels"]["severity"] == "page"


def test_alertmanager_routes_to_webhook():
    cfg = yaml.safe_load((MONITORING / "alertmanager.yml").read_text(encoding="utf-8"))
    urls = {w["url"] for r in cfg["receivers"] for w in r.get("webhook_configs", [])}
    assert urls == {"http://monitoring-exporter:8001/alertmanager"}
    assert any('severity="page"' in m for r in cfg["route"]["routes"] for m in r["matchers"])


def test_grafana_dashboard_panels():
    dash = json.loads((MONITORING / "grafana_dashboards" / "smart_aviation_ml.json").read_text(encoding="utf-8"))
    titles = " | ".join(p["title"] for p in dash["panels"])
    for word in ("AUC en production", "Score de dérive", "par feature", "Latence", "Prédictions par heure",
                 "Alertes actives"):
        assert word in titles
    exprs = " ".join(t.get("expr", "") for p in dash["panels"] for t in p.get("targets", []))
    for metric in ("sa_model_auc", "sa_data_drift_score", "sa_feature_drift_score", "sa_api_request_seconds_bucket",
                   "sa_predictions_total", "ALERTS"):
        assert metric in exprs
    ids = [p["id"] for p in dash["panels"]]
    assert len(ids) == len(set(ids))
