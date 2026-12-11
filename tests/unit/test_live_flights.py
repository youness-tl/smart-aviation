"""Vols réels AirLabs -> table vols : conversion des réponses /schedules (sans réseau ni base)."""
from datetime import datetime

import pytest

from src.api import live_flights as lf


def rec(flight="AT716", arr="NTE", dep="2026-12-11 13:55", status="scheduled", delay=None, **extra):
    return {"flight_iata": flight, "airline_iata": flight[:2], "dep_iata": "CMN", "arr_iata": arr,
            "dep_time_utc": dep, "arr_time_utc": "2026-12-11 16:40", "status": status, "dep_delayed": delay, **extra}


@pytest.mark.parametrize("status,delay,expected", [
    ("scheduled", None, "ON_TIME"), ("scheduled", 14, "ON_TIME"), ("scheduled", 15, "DELAYED"),
    ("active", 40, "ACTIVE"), ("landed", 0, "LANDED"), ("cancelled", None, "CANCELLED"), (None, None, "ON_TIME"),
])
def test_status_mapping(status, delay, expected):
    assert lf.status_of({"status": status, "dep_delayed": delay}) == expected


def test_row_carries_real_times_delay_and_airline_name():
    (row,) = lf.to_rows([rec(delay=40, status="active", dep_estimated_utc="2026-12-11 14:35",
                             dep_actual_utc="2026-12-11 14:36", arr_estimated_utc="2026-12-11 17:20")])
    flight, airline, dep, arr, dep_t, arr_t, statut, delay, dep_est, dep_real, arr_est = row
    assert (flight, airline, dep, arr) == ("AT716", "Royal Air Maroc", "CMN", "NTE")
    assert dep_t == datetime(2026, 12, 11, 13, 55) and arr_t == datetime(2026, 12, 11, 16, 40)
    assert (statut, delay) == ("ACTIVE", 40)
    assert dep_est == datetime(2026, 12, 11, 14, 35) and dep_real == datetime(2026, 12, 11, 14, 36)
    assert arr_est == datetime(2026, 12, 11, 17, 20)


def test_codeshares_and_incomplete_records_are_dropped():
    records = [rec("EK752", "DXB", "2026-12-11 14:10"),
               rec("QF8752", "DXB", "2026-12-11 14:10", cs_flight_iata="EK752"),   # même avion, autre numéro
               rec("AT9900", "DXB", "2026-12-11 14:10", cs_flight_iata="EK752"),
               {"flight_iata": "XX1", "arr_iata": "CDG"},                          # pas d'heure
               rec("AT1", "CDG", "pas une date"),
               rec("AT700", "CDG", dep_iata="ORY")]                                # pas un départ de Casablanca
    assert [r[0] for r in lf.to_rows(records)] == ["EK752"]


def test_duplicates_kept_once_and_missing_arrival_uses_duration():
    r = rec("AT400", "RAK", "2026-12-11 18:00", duration=55)
    r["arr_time_utc"] = None
    rows = lf.to_rows([r, dict(r)])
    assert len(rows) == 1 and rows[0][5] == datetime(2026, 12, 11, 18, 55)


def test_unknown_airline_keeps_its_code():
    assert lf.to_rows([rec("ZZ12", "CDG")])[0][1] == "ZZ"


@pytest.mark.parametrize("value,expected", [("", False), ("your_airlabs_api_key_here", False), ("  ", False),
                                            ("abc", True)])
def test_key_check(value, expected):
    assert lf.key_configured(value) is expected
