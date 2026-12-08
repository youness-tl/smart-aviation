"""Producteurs temps réel : AirLabs, simulateur IoT, météo courante."""
import json
from datetime import datetime, timezone

import pytest

from src.ingestion import airlabs_producer as al
from src.ingestion import weather_producer as wp
from src.ingestion.simulator_producer import AIRCRAFT, SENSORS, SensorSimulator

AIRLABS_REC = {
    "flight_iata": "AT200", "airline_iata": "AT", "dep_iata": "CMN", "arr_iata": "CDG",
    "dep_time_utc": "2026-12-08 09:00", "arr_time_utc": "2026-12-08 12:10",
    "dep_delayed": 25, "arr_delayed": None, "status": "active",
}


class FakeProducer:
    def __init__(self):
        self.sent = []

    def send(self, topic, key=None, value=None):
        self.sent.append((topic, key, value))

    def flush(self):
        pass


def test_airlabs_message_uses_utc_times_and_defaults_delay():
    msg = al.to_message(AIRLABS_REC, "2026-12-08T09:30:00+00:00")
    assert msg["dep_time"] == "2026-12-08 09:00"
    assert msg["dep_delayed"] == 25 and msg["arr_delayed"] == 0
    assert msg["source"] == "airlabs" and msg["event_type"] == "flight_status"
    assert len(msg["event_id"]) == 36


def test_airlabs_record_without_flight_number_is_skipped():
    assert al.to_message({"dep_iata": "CMN"}, "x") is None


def test_quota_counts_per_month_and_stops(tmp_path):
    q = al.Quota(tmp_path / "quota.json", monthly_limit=2)
    dec = datetime(2026, 12, 8, tzinfo=timezone.utc)
    assert q.consume(dec) == 1
    assert q.consume(dec) == 2
    with pytest.raises(al.QuotaExceeded):
        q.consume(dec)
    assert q.consume(datetime(2027, 1, 1, tzinfo=timezone.utc)) == 1  # nouveau mois


def test_replay_and_publish(tmp_path):
    f = tmp_path / "schedules_CMN.json"
    f.write_text(json.dumps({"response": [AIRLABS_REC, {"dep_iata": "CMN"}]}), encoding="utf-8")
    producer = FakeProducer()
    assert al.publish(producer, al.replay_records([f])) == 1
    topic, key, value = producer.sent[0]
    assert topic == "flights-raw" and key == "AT200" and value["arr_iata"] == "CDG"


def test_fetch_archive_does_not_keep_api_key(tmp_path, monkeypatch):
    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"request": {"params": {"api_key": "SECRET"}}, "response": [AIRLABS_REC]}

    monkeypatch.setattr(al, "ARCHIVE_DIR", tmp_path)
    monkeypatch.setattr(al.requests, "get", lambda *a, **k: Resp())
    records = al.fetch("SECRET", "CMN", al.Quota(tmp_path / "quota.json"))
    assert records == [AIRLABS_REC]
    archived = list(tmp_path.glob("schedules_CMN_*.json"))
    assert len(archived) == 1 and "SECRET" not in archived[0].read_text(encoding="utf-8")


def test_airlabs_without_key_exits_2(monkeypatch):
    monkeypatch.setenv("AIRLABS_API_KEY", al.PLACEHOLDER)
    monkeypatch.setattr(al, "create_producer", lambda log: FakeProducer())
    assert al.main(["--once"]) == 2


def test_simulator_tick_shape():
    msgs = SensorSimulator(seed=1).tick()
    assert len(msgs) == len(AIRCRAFT) * len(SENSORS) == 30
    m = msgs[0]
    for field in ("event_id", "aircraft_id", "sensor_type", "value", "unit", "threshold_min",
                  "threshold_max", "is_anomaly", "timestamp"):
        assert field in m


def test_simulator_out_of_range_only_when_anomalous():
    sim = SensorSimulator(anomaly_rate=0.05, seed=42)
    msgs = [m for _ in range(200) for m in sim.tick()]
    rate = sum(m["is_anomaly"] for m in msgs) / len(msgs)
    assert 0.03 < rate < 0.07
    for m in msgs:
        inside = m["threshold_min"] <= m["value"] <= m["threshold_max"]
        assert inside != m["is_anomaly"]


def test_weather_messages_have_no_visibility():
    res = [{"current": {"time": "2026-12-08T09:00", **{v: 1.0 for v in wp.VARIABLES}}}]
    msgs = wp.to_messages(["CMN"], res)
    assert msgs[0]["airport_iata"] == "CMN" and msgs[0]["time"] == "2026-12-08T09:00:00Z"
    assert "visibility" not in msgs[0] and "visibility" not in wp.VARIABLES
