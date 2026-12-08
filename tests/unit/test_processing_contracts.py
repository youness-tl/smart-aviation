"""Contrats de la Phase 3 côté hôte : règles qualité, schémas Pandera, manifeste MLflow."""
import json

import pandas as pd
import pytest
from pandera.errors import SchemaError

from src.processing import quality_rules as qr
from src.processing import register_dataset as rd
from src.processing.feature_contract import (CATEGORICAL_FEATURES, FEATURE_COLUMNS, FORBIDDEN_FEATURES,
                                             NUMERIC_FEATURES)
from src.processing.schema_validator import SCHEMAS, validate


def silver_flight(**over):
    row = {"flight_date": "2024-01-15", "airline_iata": "AA", "flight_number": 100, "dep_iata": "JFK",
           "arr_iata": "LAX", "crs_dep_hhmm": "0905", "cancelled": 0, "diverted": 0, "dep_delay": -4.0,
           "distance_miles": 2475.0, "cancellation_code": None}
    row.update(over)
    return pd.DataFrame([row])


def test_negative_delay_is_valid():
    validate(silver_flight(dep_delay=-120.0), "silver_flights_bts")


@pytest.mark.parametrize("over", [{"dep_delay": 5000.0}, {"cancellation_code": "Z"}, {"dep_iata": None},
                                  {"cancelled": 2}])
def test_bts_violations_raise(over):
    with pytest.raises(SchemaError):
        validate(silver_flight(**over), "silver_flights_bts")


def test_airlabs_status_rule():
    ok = pd.DataFrame([{"flight_iata": "AT200", "dep_iata": "CMN", "ingested_at": "x", "dep_delayed": 25,
                        "arr_delayed": 0, "status": "active"}])
    validate(ok, "silver_flights_live")
    with pytest.raises(SchemaError):
        validate(ok.assign(status="teleported"), "silver_flights_live")


def test_bronze_bts_coerces_numeric_columns():
    from src.ingestion.historical.bts_schema import STANDARD_COLUMNS
    df = pd.DataFrame([{c: "1" for c in STANDARD_COLUMNS}])
    out = validate(df, "bronze_bts")
    assert out["DEP_DELAY"].dtype == float


def gold_row(**over):
    row = {c: 1.0 for c in NUMERIC_FEATURES}
    row.update({c: "x" for c in CATEGORICAL_FEATURES})
    row.update(dep_hour_local=9, cancellation_rate_7d_airline=0.02, is_delayed=1, delay_minutes=30.0,
               delay_cause="weather")
    row.update(over)
    return pd.DataFrame([row])


def test_gold_schema():
    validate(gold_row(), "gold_features")
    validate(gold_row(avg_dep_delay_7d_origin=None), "gold_features")   # pas d'historique : autorisé
    for bad in ({"is_delayed": 3}, {"delay_minutes": -1.0}, {"cancellation_rate_7d_airline": 1.5},
                {"delay_cause": "aliens"}):
        with pytest.raises(SchemaError):
            validate(gold_row(**bad), "gold_features")


def test_every_layer_has_a_schema():
    assert {"bronze_bts", "silver_flights_bts", "silver_flights_live", "silver_weather_hourly",
            "silver_sensor_readings", "gold_features"} <= set(SCHEMAS)


def test_rules_labels_and_contract():
    assert "dep_delay_out_of_range" in qr.violation_labels(qr.BTS_FLIGHTS)
    assert qr.BTS_FLIGHTS["ranges"]["dep_delay"][0] < 0
    assert not FORBIDDEN_FEATURES & set(FEATURE_COLUMNS)


def test_host_url():
    if rd.Path("/.dockerenv").exists():
        pytest.skip("hôte uniquement")
    assert rd.host_url("http://minio:9000", "d") == "http://localhost:9000"
    assert rd.host_url("http://mlflow:5000", "d") == "http://localhost:5000"
    assert rd.host_url("", "http://localhost:5000") == "http://localhost:5000"


class FakeBody:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeS3:
    def __init__(self, manifest):
        self.manifest = manifest

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": Prefix + "_SUCCESS", "Size": 0},
                             {"Key": Prefix + "part-00000-abc.txt", "Size": 10}]}

    def get_object(self, Bucket, Key):
        return {"Body": FakeBody(json.dumps(self.manifest).encode())}


MANIFEST = {"dataset": "features_ml", "path": "s3a://gold/features_ml", "sha256": "ab" * 32, "rows": 10,
            "feature_columns": FEATURE_COLUMNS, "min_date": "2024-01-01", "max_date": "2024-01-31",
            "delay_rate": 0.2}


def test_read_manifest():
    assert rd.read_manifest(FakeS3(MANIFEST))["rows"] == 10


class FakeRun:
    class info:
        run_id = "run-1"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeMlflow:
    def __init__(self, existing):
        self.existing, self.logged = existing, []

    def set_experiment(self, name):
        pass

    def get_experiment_by_name(self, name):
        return object()

    def search_runs(self, experiment_names, filter_string):
        return pd.DataFrame({"run_id": ["old-run"]} if self.existing else {"run_id": []})

    def start_run(self, run_name):
        return FakeRun()

    def set_tags(self, t):
        self.logged.append(("tags", t))

    def log_params(self, p):
        self.logged.append(("params", p))

    def log_metric(self, k, v):
        self.logged.append(("metric", k))

    def log_dict(self, d, path):
        self.logged.append(("dict", path))


def test_register_is_idempotent():
    assert rd.register(MANIFEST, FakeMlflow(existing=True)) == "old-run"
    fake = FakeMlflow(existing=False)
    assert rd.register(MANIFEST, fake) == "run-1"
    assert ("tags", {"dataset": "features_ml", "dataset_sha256": "ab" * 32,
                     "dataset_path": "s3a://gold/features_ml"}) in fake.logged
