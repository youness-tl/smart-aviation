"""Phase 8 : validation des schémas de données (Pandera) et du contrat de l'API (Pydantic), exécutée par la CI.

- flights : ligne BTS brute (Bronze) et vol Silver (règles de quality_rules.py)
- features Gold : types, plages, non-nullité (schéma d'entraînement et schéma de l'API)
- requête /predict/delay : normalisation et rejets
"""
import pandas as pd
import pytest
from pandera.errors import SchemaError
from pydantic import ValidationError

from src.api.schemas import FEATURES_SCHEMA, ChatRequest, DelayRequest
from src.processing.feature_contract import CATEGORICAL_FEATURES, FEATURE_COLUMNS, NUMERIC_FEATURES
from src.processing.schema_validator import validate

BTS_ROW = {"FL_DATE": "2024-01-15", "OP_CARRIER": "AA", "OP_CARRIER_FL_NUM": "1234", "ORIGIN": "JFK", "DEST": "LAX",
           "CRS_DEP_TIME": "0830", "CRS_ARR_TIME": "1145", "DEP_TIME": "0842", "ARR_TIME": "1203",
           "DEP_DELAY": "12.0", "ARR_DELAY": "18.0", "CANCELLED": "0", "CANCELLATION_CODE": None, "DIVERTED": "0",
           "DISTANCE": "2475.0", "CARRIER_DELAY": "0", "WEATHER_DELAY": "0", "NAS_DELAY": "18", "SECURITY_DELAY": "0",
           "LATE_AIRCRAFT_DELAY": "0"}

SILVER_FLIGHT = {"flight_date": "2024-01-15", "airline_iata": "AA", "flight_number": "AA1234", "dep_iata": "JFK",
                 "arr_iata": "LAX", "crs_dep_hhmm": "0830", "cancelled": 0, "diverted": 0, "dep_delay": -5.0,
                 "distance_miles": 2475.0, "cancellation_code": None}


def gold_row(**overrides) -> dict:
    row = {c: 1.0 for c in NUMERIC_FEATURES}
    row.update(dep_hour_local=8, dep_dow=2, dep_month=1, distance_km=3983.0, traffic_index=1.2,
               cancellation_rate_7d_airline=0.02, airline_iata="AA", dep_weather_group="clear",
               arr_weather_group="rain", is_delayed=0, delay_minutes=0.0, delay_cause="none")
    row.update(overrides)
    return row


# ---------------------------------------------------------------- vols
def test_flights_schema():
    out = validate(pd.DataFrame([BTS_ROW]), "bronze_bts")
    assert out["DEP_DELAY"].iloc[0] == 12.0 and out["OP_CARRIER_FL_NUM"].iloc[0] == 1234   # types convertis
    validate(pd.DataFrame([SILVER_FLIGHT]), "silver_flights_bts")


@pytest.mark.parametrize("change", [
    {"cancelled": 2},                       # booléen 0/1
    {"dep_delay": 5000.0},                  # hors plage (-120, 1800)
    {"cancellation_code": "Z"},             # code inconnu
    {"dep_iata": None},                     # colonne obligatoire
])
def test_flights_schema_rejects_invalid(change):
    with pytest.raises(SchemaError):
        validate(pd.DataFrame([{**SILVER_FLIGHT, **change}]), "silver_flights_bts")


def test_bronze_rejects_non_numeric_delay():
    with pytest.raises((SchemaError, ValueError)):
        validate(pd.DataFrame([{**BTS_ROW, "DEP_DELAY": "en retard"}]), "bronze_bts")


# ---------------------------------------------------------------- features Gold
def test_gold_features_schema():
    validate(pd.DataFrame([gold_row(), gold_row(is_delayed=1, delay_minutes=42.0, delay_cause="weather")]),
             "gold_features")


@pytest.mark.parametrize("change", [
    {"dep_hour_local": 24}, {"dep_hour_local": None}, {"is_delayed": 2}, {"delay_minutes": -3.0},
    {"cancellation_rate_7d_airline": 1.5}, {"traffic_index": -1.0}, {"delay_cause": "aliens"},
    {"airline_iata": None},
])
def test_gold_features_schema_rejects_invalid(change):
    with pytest.raises(SchemaError):
        validate(pd.DataFrame([gold_row(**change)]), "gold_features")


def test_api_features_schema_matches_training_contract():
    """Le schéma appliqué par l'API avant l'inférence couvre exactement les features d'entraînement."""
    assert set(FEATURES_SCHEMA.columns) == set(FEATURE_COLUMNS)
    row = {k: v for k, v in gold_row().items() if k in FEATURE_COLUMNS}
    FEATURES_SCHEMA.validate(pd.DataFrame([row]))
    for bad in ({"dep_dow": 8}, {"dep_month": 0}):
        with pytest.raises(SchemaError):
            FEATURES_SCHEMA.validate(pd.DataFrame([{**row, **bad}]))
    assert all(FEATURES_SCHEMA.columns[c].dtype is not None for c in CATEGORICAL_FEATURES)


# ---------------------------------------------------------------- requête de l'API
def test_api_request_schema():
    req = DelayRequest.model_validate({"flight_iata": " at 700 ", "dep_iata": "CMN", "arr_iata": "CDG",
                                       "sched_dep_utc": "2026-12-10T07:00:00Z"})
    assert req.flight_iata == "AT700" and req.sched_dep_utc.tzinfo is not None
    assert DelayRequest.model_validate({"flight_iata": "af1234"}).dep_iata is None


@pytest.mark.parametrize("body", [
    {"flight_iata": "bad!"}, {"flight_iata": "AT700", "dep_iata": "cmn1"}, {},
    {"flight_iata": "AT700", "unknown": 1},            # extra="forbid"
    {"flight_iata": "AT700", "sched_dep_utc": "demain"},
])
def test_api_request_schema_rejects_invalid(body):
    with pytest.raises(ValidationError):
        DelayRequest.model_validate(body)


def test_chat_request_schema():
    assert ChatRequest.model_validate({"user_id": 1, "message": "Bonjour"}).message == "Bonjour"
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"user_id": 1, "message": ""})
