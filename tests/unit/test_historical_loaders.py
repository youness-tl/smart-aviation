"""Chargeurs historiques : schéma BTS, aéroports, archive BTS, météo Open-Meteo, OpenSky."""
import zipfile
from datetime import date

import pandas as pd
import pytest

from src.ingestion.historical import download_bts, load_opensky, load_weather_history as lwh
from src.ingestion.historical.bts_schema import STANDARD_COLUMNS, resolve_columns
from src.ingestion.historical.load_airports import transform

TRANSTATS = ["Year", "FlightDate", "Reporting_Airline", "Flight_Number_Reporting_Airline", "Origin", "Dest",
             "CRSDepTime", "DepTime", "DepDelay", "CRSArrTime", "ArrTime", "ArrDelay", "Cancelled",
             "CancellationCode", "Diverted", "Distance", "CarrierDelay", "WeatherDelay", "NASDelay",
             "SecurityDelay", "LateAircraftDelay"]
KAGGLE = ["FL_DATE", "AIRLINE_CODE", "FL_NUMBER", "ORIGIN", "DEST", "CRS_DEP_TIME", "DEP_TIME", "DEP_DELAY",
          "CRS_ARR_TIME", "ARR_TIME", "ARR_DELAY", "CANCELLED", "CANCELLATION_CODE", "DIVERTED", "DISTANCE",
          "DELAY_DUE_CARRIER", "DELAY_DUE_WEATHER", "DELAY_DUE_NAS", "DELAY_DUE_SECURITY",
          "DELAY_DUE_LATE_AIRCRAFT"]


@pytest.mark.parametrize("columns", [TRANSTATS, KAGGLE])
def test_bts_columns_resolved(columns):
    m = resolve_columns(columns)
    assert set(m) == set(STANDARD_COLUMNS)


def test_bts_transtats_names():
    m = resolve_columns(TRANSTATS)
    assert m["OP_CARRIER"] == "Reporting_Airline" and m["NAS_DELAY"] == "NASDelay"


def test_bts_missing_column_raises():
    with pytest.raises(ValueError, match="ARR_DELAY"):
        resolve_columns([c for c in TRANSTATS if c != "ArrDelay"])


def test_airports_transform():
    rows = [
        {"iata_code": "CMN", "icao_code": "GMMN", "ident": "GMMN", "name": "Mohammed V", "iso_country": "MA",
         "latitude_deg": "33.3675", "longitude_deg": "-7.5899", "type": "large_airport"},
        {"iata_code": "CMN", "ident": "DUP", "latitude_deg": "0", "longitude_deg": "0", "type": "small_airport"},
        {"iata_code": "XXX", "ident": "X", "latitude_deg": "0", "longitude_deg": "0", "type": "closed"},
        {"iata_code": "", "ident": "Y", "latitude_deg": "0", "longitude_deg": "0", "type": "heliport"},
        {"iata_code": "JFK", "icao_code": "", "gps_code": "KJFK", "ident": "KJFK", "latitude_deg": "40.6398",
         "longitude_deg": "-73.7789", "type": "large_airport"},
    ]
    out = transform(rows)
    assert [r["iata_code"] for r in out] == ["CMN", "JFK"]
    assert out[0]["ident"] == "GMMN" and out[0]["timezone"] == "Africa/Casablanca"
    assert out[1]["timezone"] == "America/New_York"


def test_bts_zip_extraction(tmp_path):
    z = tmp_path / "m.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("On_Time_2024_1.csv", "FlightDate\n2024-01-01\n")
        zf.writestr("readme.html", "<html/>")
    out = download_bts.extract_csv(z, tmp_path / "bts" / "bts_2024_01.csv")
    assert out.read_text() == "FlightDate\n2024-01-01\n"


def test_bts_zip_rejects_paths(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../evil.csv", "x")
    with pytest.raises(RuntimeError):
        download_bts.extract_csv(z, tmp_path / "out.csv")


def test_weather_year_chunks():
    chunks = lwh.year_chunks(date(2023, 11, 1), date(2025, 2, 10))
    assert chunks == [(date(2023, 11, 1), date(2023, 12, 31)), (date(2024, 1, 1), date(2024, 12, 31)),
                      (date(2025, 1, 1), date(2025, 2, 10))]


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.body


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), 0

    def get(self, *a, **k):
        self.calls += 1
        return self.responses.pop(0)


def test_weather_retry_on_429(monkeypatch):
    monkeypatch.setattr(lwh.time, "sleep", lambda s: None)
    s = Session([Resp(429), Resp(429), Resp(200, {"hourly": {}})])
    assert lwh.get_with_retry({}, session=s) == [{"hourly": {}}]
    assert s.calls == 3


def test_weather_gives_up_after_retries(monkeypatch):
    monkeypatch.setattr(lwh.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="429"):
        lwh.get_with_retry({}, retries=2, session=Session([Resp(429), Resp(429)]))


def test_weather_frame_one_row_per_airport_hour():
    hourly = {"time": ["2024-01-01T00:00", "2024-01-01T01:00"], **{v: [1, 2] for v in lwh.VARIABLES}}
    df = lwh.to_frame(["ATL", "CMN"], [{"hourly": hourly}, {"hourly": hourly}])
    assert len(df) == 4 and list(df.columns[:2]) == ["airport_iata", "time"]
    assert str(df["time"].dt.tz) == "UTC"


def test_weather_bts_scope(tmp_path):
    pd.DataFrame({"FlightDate": ["2024-01-01", "2024-01-31"], "Origin": ["ATL", "JFK"], "Dest": ["JFK", "LAX"],
                  **{c: [""] * 2 for c in TRANSTATS if c not in ("FlightDate", "Origin", "Dest")}}) \
        .to_csv(tmp_path / "bts_2024_01.csv", index=False)
    airports, lo, hi = lwh.bts_scope(tmp_path)
    assert airports == {"ATL", "JFK", "LAX"} and lo == date(2024, 1, 1) and hi == date(2024, 1, 31)


def test_opensky_frame_maps_icao_to_iata():
    recs = [
        {"icao24": "abc", "callsign": "RAM200  ", "estDepartureAirport": "GMMN", "estArrivalAirport": "LFPG",
         "firstSeen": 1733650000, "lastSeen": 1733660000},
        {"icao24": "abc", "callsign": "RAM200  ", "estDepartureAirport": "GMMN", "estArrivalAirport": "LFPG",
         "firstSeen": 1733650000, "lastSeen": 1733660000},  # même vol vu au départ et à l'arrivée
    ]
    df = load_opensky.to_frame(recs, {"GMMN": "CMN", "LFPG": "CDG"})
    assert len(df) == 1
    assert df.loc[0, "callsign"] == "RAM200" and df.loc[0, "dep_iata"] == "CMN" and df.loc[0, "arr_iata"] == "CDG"
    assert str(df["firstSeen"].dt.tz) == "UTC"


def test_opensky_fetch_day_ignores_404():
    s = Session([Resp(404), Resp(200, [{"icao24": "x"}])])
    assert load_opensky.fetch_day("tok", "GMMN", date(2026, 12, 1), session=s) == [{"icao24": "x"}]


def test_opensky_without_credentials_exits_2(monkeypatch):
    monkeypatch.setenv("OPENSKY_CLIENT_ID", "your_opensky_client_id_here")
    monkeypatch.setenv("OPENSKY_CLIENT_SECRET", "your_opensky_client_secret_here")
    assert load_opensky.main([]) == 2


def test_airports_legacy_iata_alias():
    rows = [{"iata_code": "DJT", "icao_code": "KPBI", "ident": "KPBI", "latitude_deg": "26.68",
             "longitude_deg": "-80.09", "type": "large_airport"}]
    out = {r["iata_code"]: r for r in transform(rows)}
    assert out["PBI"]["ident"] == "KPBI" and out["DJT"]["ident"] == "KPBI"
