"""Bronze -> Silver : UTC, qualité, quarantaine, déduplication, flux."""
import os
from datetime import date, datetime

import pytest
from pyspark.sql import functions as F

from src.processing import silver_layer as sl
from src.processing.bronze_layer import parse_topic

BTS_COLS = ["FL_DATE", "OP_CARRIER", "OP_CARRIER_FL_NUM", "ORIGIN", "DEST", "CRS_DEP_TIME", "CRS_ARR_TIME",
            "DEP_DELAY", "ARR_DELAY", "CANCELLED", "CANCELLATION_CODE", "DIVERTED", "DISTANCE",
            "CARRIER_DELAY", "WEATHER_DELAY", "NAS_DELAY", "SECURITY_DELAY", "LATE_AIRCRAFT_DELAY", "ingestion_ts"]
SCHEMA = ("FL_DATE date, OP_CARRIER string, OP_CARRIER_FL_NUM int, ORIGIN string, DEST string, "
          "CRS_DEP_TIME string, CRS_ARR_TIME string, DEP_DELAY double, ARR_DELAY double, CANCELLED int, "
          "CANCELLATION_CODE string, DIVERTED int, DISTANCE double, CARRIER_DELAY double, WEATHER_DELAY double, "
          "NAS_DELAY double, SECURITY_DELAY double, LATE_AIRCRAFT_DELAY double, ingestion_ts timestamp")
TS = datetime(2024, 2, 1)


def flight(**over):
    base = dict(FL_DATE=date(2024, 1, 15), OP_CARRIER="AA", OP_CARRIER_FL_NUM=100, ORIGIN="JFK", DEST="LAX",
                CRS_DEP_TIME="0905", CRS_ARR_TIME="1210", DEP_DELAY=-4.0, ARR_DELAY=-10.0, CANCELLED=0,
                CANCELLATION_CODE="", DIVERTED=0, DISTANCE=2475.0, CARRIER_DELAY=None, WEATHER_DELAY=None,
                NAS_DELAY=None, SECURITY_DELAY=None, LATE_AIRCRAFT_DELAY=None, ingestion_ts=TS)
    base.update(over)
    return tuple(base[c] for c in BTS_COLS)


def airports(spark):
    return spark.createDataFrame([("JFK", "America/New_York"), ("LAX", "America/Los_Angeles"),
                                  ("ORD", "America/Chicago"), ("HNL", "Pacific/Honolulu")],
                                 "iata_code string, timezone string")


def silver(spark, rows):
    valid, quarantine = sl.bts_to_silver(spark.createDataFrame(rows, SCHEMA), airports(spark))
    return {r["flight_number"]: r for r in valid.collect()}, {r["flight_number"]: r for r in quarantine.collect()}


def test_local_times_converted_to_utc(spark):
    valid, _ = silver(spark, [flight()])
    r = valid[100]
    assert r["sched_dep_utc"] == datetime(2024, 1, 15, 14, 5)     # 09:05 New York (UTC-5)
    assert r["sched_arr_utc"] == datetime(2024, 1, 15, 20, 10)    # 12:10 Los Angeles (UTC-8)
    assert r["dep_hour_local"] == 9 and r["cancellation_code"] is None


def test_summer_time_and_overnight_arrival(spark):
    valid, _ = silver(spark, [flight(FL_DATE=date(2024, 7, 1), OP_CARRIER_FL_NUM=1, ORIGIN="LAX", DEST="JFK",
                                     CRS_DEP_TIME="2330", CRS_ARR_TIME="0750")])
    r = valid[1]
    assert r["sched_dep_utc"] == datetime(2024, 7, 2, 6, 30)      # 23:30 PDT (UTC-7)
    assert r["sched_arr_utc"] == datetime(2024, 7, 2, 11, 50)     # 07:50 EDT le lendemain


def test_midnight_2400(spark):
    valid, _ = silver(spark, [flight(OP_CARRIER_FL_NUM=2, CRS_DEP_TIME="2400", CRS_ARR_TIME="0300")])
    assert valid[2]["sched_dep_utc"] == datetime(2024, 1, 16, 5, 0)
    assert valid[2]["dep_hour_local"] == 0


def test_quality_rules_and_quarantine(spark, monkeypatch):
    monkeypatch.setenv("SA_GE_MIN_VALID", "0")   # échantillon volontairement très invalide : on teste la quarantaine
    rows = [flight(OP_CARRIER_FL_NUM=10, DEP_DELAY=-30.0),            # en avance : valide
            flight(OP_CARRIER_FL_NUM=11, DEP_DELAY=5000.0),           # aberrant
            flight(OP_CARRIER_FL_NUM=12, CANCELLATION_CODE="Z", CANCELLED=1, DEP_DELAY=None),
            flight(OP_CARRIER_FL_NUM=13, CANCELLATION_CODE="B", CANCELLED=1, DEP_DELAY=None),
            flight(OP_CARRIER_FL_NUM=14, ORIGIN="XXX"),               # fuseau inconnu
            flight(OP_CARRIER_FL_NUM=15, CRS_DEP_TIME=None)]
    valid, quarantine = silver(spark, rows)
    assert set(valid) == {10, 13}
    assert quarantine[11]["quarantine_reasons"] == ["dep_delay_out_of_range"]
    assert quarantine[12]["quarantine_reasons"] == ["cancellation_code_not_allowed"]
    assert "dep_timezone_unknown" in quarantine[14]["quarantine_reasons"]
    assert "crs_dep_hhmm_missing" in quarantine[15]["quarantine_reasons"]


def test_latest_per_key_dedup(spark):
    rows = [flight(DEP_DELAY=1.0, ingestion_ts=datetime(2024, 2, 1)),
            flight(DEP_DELAY=2.0, ingestion_ts=datetime(2024, 3, 1))]
    valid, _ = sl.bts_to_silver(spark.createDataFrame(rows, SCHEMA), airports(spark))
    out = sl.latest_per_key(valid, sl.BTS_KEY, "ingestion_ts").collect()
    assert len(out) == 1 and out[0]["dep_delay"] == 2.0


def test_weather_out_of_range_quarantined(spark, monkeypatch):
    monkeypatch.setenv("SA_GE_MIN_VALID", "0")   # échantillon volontairement très invalide : on teste la quarantaine
    df = spark.createDataFrame(
        [("JFK", datetime(2024, 1, 1, 0), 1.0, 0.0, 0.0, 10.0, 20.0, 180.0, 50.0, 1013.0, 3.0, TS),
         ("JFK", datetime(2024, 1, 1, 1), 1.0, -5.0, 0.0, 10.0, 20.0, 180.0, 150.0, 1013.0, 3.0, TS)],
        "airport_iata string, time timestamp, " + ", ".join(f"{v} double" for v in sl.WEATHER_VARS)
        + ", ingestion_ts timestamp")
    valid, quarantine = sl.weather_to_silver(df)
    assert valid.count() == 1
    assert sorted(quarantine.first()["quarantine_reasons"]) == ["cloud_cover_out_of_range", "precipitation_out_of_range"]


def kafka(spark, topic, values):
    return spark.createDataFrame([(topic, 0, i, datetime(2026, 12, 8, 10), v.encode()) for i, v in enumerate(values)],
                                 "topic string, partition int, offset long, timestamp timestamp, value binary")


def test_bronze_stream_rejects_incomplete_messages(spark):
    raw = kafka(spark, "sensors", [
        '{"event_id":"e1","aircraft_id":"AIRCRAFT_001","sensor_type":"VIBRATION","value":50.0,'
        '"timestamp":"2026-12-08T10:00:00+00:00","is_anomaly":false}',
        '{"event_id":"e2","sensor_type":"VIBRATION","value":50.0}',
        'pas du json'])
    valid, rejected = parse_topic(raw, "sensors")
    assert [r["event_id"] for r in valid.collect()] == ["e1"]
    assert valid.first()["day"] == 8 and valid.first()["kafka_offset"] == 0
    reasons = sorted(r["reason"] for r in rejected.collect())
    assert len(reasons) == 2 and "aircraft_id" in reasons[0] + reasons[1]


def test_live_flights_quality_and_latest_status(spark):
    raw = kafka(spark, "flights-raw", [
        '{"event_id":"a","flight_iata":"AT200","dep_iata":"CMN","dep_time":"2026-12-08 09:00","dep_delayed":5,'
        '"status":"scheduled","ingested_at":"2026-12-08T08:00:00+00:00"}',
        '{"event_id":"b","flight_iata":"AT200","dep_iata":"CMN","dep_time":"2026-12-08 09:00","dep_delayed":25,'
        '"status":"active","ingested_at":"2026-12-08T09:30:00+00:00"}',
        '{"event_id":"c","flight_iata":"AF1","dep_iata":"CDG","dep_time":"2026-12-08 10:00","dep_delayed":9999,'
        '"status":"teleported","ingested_at":"2026-12-08T09:30:00+00:00"}'])
    bronze, _ = parse_topic(raw, "flights-raw")
    valid, quarantine = sl.flights_live(bronze)
    rows = valid.collect()
    assert len(rows) == 1 and rows[0]["dep_delayed"] == 25 and rows[0]["status"] == "active"
    assert rows[0]["sched_dep_utc"] == datetime(2026, 12, 8, 9, 0)
    assert sorted(quarantine.first()["quarantine_reasons"]) == ["dep_delayed_out_of_range", "status_not_allowed"]


def test_bookings_cdc_current_state(spark):
    raw = kafka(spark, "bookings-cdc", [
        '{"id":1,"siege":"12A","statut":"CONFIRMED","__op":"r","__table":"reservations","__deleted":"false",'
        '"__source_ts_ms":1}',
        '{"id":1,"siege":"14C","statut":"CONFIRMED","__op":"u","__table":"reservations","__deleted":"false",'
        '"__source_ts_ms":2}',
        '{"id":2,"siege":"2C","__op":"d","__table":"reservations","__deleted":"true","__source_ts_ms":3}',
        '{"id":1,"numero_vol":"AT204","__op":"r","__table":"vols","__deleted":"false","__source_ts_ms":1}'])
    bronze, _ = parse_topic(raw, "bookings-cdc")
    state = {r["id"]: r for r in sl.bookings_state(bronze, "reservations").collect()}
    assert state[1]["siege"] == "14C" and state[1]["cdc_op"] == "u"
    assert state[2]["is_deleted"] is True
    assert sl.bookings_state(bronze, "vols").first()["numero_vol"] == "AT204"
    assert F is not None


# ---------------------------------------------------------------- Great Expectations (entrée de Silver)
def test_great_expectations_gate_blocks_a_mostly_invalid_batch(spark):
    import json
    from pathlib import Path

    from src.processing import ge_checks
    from src.processing import quality_rules as qr

    rows = [("CMN", f"2026-01-01 0{h}:00", 15.0 if h < 4 else 999.0) for h in range(8)]   # 50 % hors bornes
    df = spark.createDataFrame(rows, "airport_iata STRING, obs_time_utc STRING, temperature_2m DOUBLE")
    rules = {"required": ["airport_iata", "obs_time_utc"], "ranges": {"temperature_2m": (-90, 60)}, "allowed": {}}
    with pytest.raises(ge_checks.QualityGateError):
        ge_checks.validate_spark(df, rules, "test_meteo", "entree")
    summary = ge_checks.validate_spark(df.filter("temperature_2m < 60"), rules, "test_meteo", "sortie",
                                       keys=["airport_iata", "obs_time_utc"])
    assert summary["success"] and summary["rows"] == 4
    saved = json.loads((Path(os.environ["SA_DATA_DIR"]) / ge_checks.GE_DIR / "test_meteo/latest_sortie.json")
                       .read_text(encoding="utf-8"))
    assert saved["engine"] == "great_expectations" and saved["successful"] == saved["evaluated"]
    assert qr.WEATHER_HOURLY["ranges"]["temperature_2m"] == (-90, 60)


def test_passengers_minimised_in_silver(spark):
    rows = [(1, "SIM-00042", "Ali", 10), (2, "Dupont", "Marie", 20)]
    df = spark.createDataFrame(rows, "id INT, nom STRING, prenom STRING, created_at LONG")
    out = {r["id"]: r.asDict() for r in sl.minimise_passagers(df).collect()}
    assert set(out[1]) == {"id", "created_at", "sim_ref"}            # plus de nom ni de prénom
    assert out[1]["sim_ref"] == "SIM-00042" and out[2]["sim_ref"] is None   # un vrai nom n'est jamais gardé
