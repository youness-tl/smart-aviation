"""Construction des features d'un vol à prédire, avec les MÊMES définitions que la couche Gold.

Sources, dans l'ordre :
  horaire   : requête (si dep/arr/heure fournis) -> PostgreSQL vols (programme, simulateur ou CDC) -> AirLabs /schedules
              (si AIRLABS_API_KEY est configurée, dans la limite du quota mensuel)
  calendrier: heure, jour (1 = dimanche, convention Spark dayofweek) et mois en heure LOCALE de l'aéroport de départ
  distance  : grand cercle entre les deux aéroports (airports.csv)
  stats 7 j : tables serving_* (src/serving/build_serving.py) ; inconnues -> valeur manquante (imputée par le modèle)
  météo     : prévision horaire Open-Meteo à l'heure arrondie du départ et de l'arrivée (cache 30 min)
"""
import csv
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from src.api.config import settings
from src.processing.feature_contract import FEATURE_COLUMNS

OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
WEATHER_VARS = {"wind_speed_10m": "wind_speed_kmh", "wind_gusts_10m": "wind_gusts_kmh",
                "precipitation": "precipitation_mm", "snowfall": "snowfall_cm", "cloud_cover": "cloud_cover_pct"}
AIRLABS = "https://airlabs.co/api/v9/schedules"


class FlightNotFound(LookupError):
    pass


@dataclass
class Airport:
    iata: str
    lat: float
    lon: float
    tz: str


@dataclass
class Schedule:
    flight_iata: str
    airline_iata: str
    dep_iata: str
    arr_iata: str
    sched_dep_utc: datetime
    sched_arr_utc: datetime
    source: str


@dataclass
class FlightFeatures:
    schedule: Schedule
    row: dict
    weather_available: bool
    missing: list[str] = field(default_factory=list)

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame([{c: self.row.get(c) for c in FEATURE_COLUMNS}])


# ---------------------------------------------------------------- référentiel aéroports
_airports: dict[str, Airport] | None = None


def airports() -> dict[str, Airport]:
    global _airports
    if _airports is None:
        with open(settings.airports_csv, encoding="utf-8", newline="") as f:
            _airports = {r["iata_code"]: Airport(r["iata_code"], float(r["latitude_deg"]), float(r["longitude_deg"]),
                                                 r["timezone"]) for r in csv.DictReader(f) if r["iata_code"]}
    return _airports


def airport(iata: str) -> Airport:
    try:
        return airports()[iata]
    except KeyError:
        raise FlightNotFound(f"aéroport inconnu : {iata}") from None


def haversine_km(a: Airport, b: Airport) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def spark_dow(d: datetime) -> int:
    """Convention Spark dayofweek : 1 = dimanche ... 7 = samedi (comme l'entraînement)."""
    return d.isoweekday() % 7 + 1


def nearest_hour(ts: datetime) -> datetime:
    return (ts + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)


def airline_of(flight_iata: str) -> str:
    return re.match(r"^([A-Z0-9]{2})", flight_iata).group(1)


def as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


# ---------------------------------------------------------------- horaire
def schedule_from_request(req) -> Schedule | None:
    if not (req.dep_iata and req.arr_iata and req.sched_dep_utc):
        return None
    dep = as_utc(req.sched_dep_utc)
    arr = as_utc(req.sched_arr_utc) if req.sched_arr_utc else None
    if arr is None:   # durée estimée : ~810 km/h + 35 min de roulage (comme le simulateur)
        arr = dep + timedelta(minutes=haversine_km(airport(req.dep_iata), airport(req.arr_iata)) / 13.5 + 35)
    return Schedule(req.flight_iata, airline_of(req.flight_iata), req.dep_iata, req.arr_iata, dep, arr, "request")


def schedule_from_postgres(flight_iata: str, cursor_factory) -> Schedule | None:
    """Prochain départ du vol (ou le plus récent s'il est parti depuis moins de 6 h)."""
    with cursor_factory() as cur:
        cur.execute("""SELECT aeroport_dep, aeroport_arr, heure_dep, heure_arr FROM vols
                       WHERE numero_vol = %s AND heure_dep >= (NOW() AT TIME ZONE 'UTC') - INTERVAL '6 hours'
                       ORDER BY heure_dep LIMIT 1""", (flight_iata,))
        row = cur.fetchone()
    if not row:
        return None
    dep, arr, hdep, harr = row
    return Schedule(flight_iata, airline_of(flight_iata), dep, arr, as_utc(hdep), as_utc(harr), "postgres")


def schedule_from_airlabs(flight_iata: str) -> Schedule | None:
    key = settings.airlabs_key
    if not key or key.startswith("your_"):
        return None
    from src.ingestion.airlabs_producer import ARCHIVE_DIR, Quota, QuotaExceeded

    try:
        Quota(ARCHIVE_DIR / "quota.json").consume()
        resp = requests.get(AIRLABS, params={"api_key": key, "flight_iata": flight_iata}, timeout=15)
        resp.raise_for_status()
        rows = resp.json().get("response") or []
    except (requests.RequestException, QuotaExceeded, ValueError, OSError):
        return None
    for r in rows:
        if r.get("dep_iata") and r.get("arr_iata") and r.get("dep_time_utc"):
            dep = datetime.strptime(r["dep_time_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            arr = (datetime.strptime(r["arr_time_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                   if r.get("arr_time_utc") else dep + timedelta(hours=2))
            return Schedule(flight_iata, r.get("airline_iata") or airline_of(flight_iata), r["dep_iata"],
                            r["arr_iata"], dep, arr, "airlabs")
    return None


def resolve_schedule(req, cursor_factory) -> Schedule:
    for fn in (lambda: schedule_from_request(req), lambda: schedule_from_postgres(req.flight_iata, cursor_factory),
               lambda: schedule_from_airlabs(req.flight_iata)):
        s = fn()
        if s:
            return s
    raise FlightNotFound(f"vol {req.flight_iata} introuvable (programme PostgreSQL, AirLabs) : préciser dep_iata, "
                         "arr_iata et sched_dep_utc")


# ---------------------------------------------------------------- météo prévue
_weather_cache: dict[tuple, tuple[float, dict | None]] = {}
_weather_lock = threading.Lock()
WEATHER_TTL_S = 1800


def weather_code_group(code) -> str:
    """Code météo WMO -> groupe (identique à gold_layer.weather_group)."""
    if code is None or (isinstance(code, float) and math.isnan(code)):
        return "inconnu"
    code = int(code)
    if code <= 1:
        return "clair"
    if code <= 3:
        return "nuageux"
    if code in (45, 48):
        return "brouillard"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "pluie"
    if 71 <= code <= 77 or 85 <= code <= 86:
        return "neige"
    if 95 <= code <= 99:
        return "orage"
    return "autre"


def forecast(ap: Airport, hour_utc: datetime) -> dict | None:
    """Variables météo prévues à l'heure donnée (None si indisponible : hors horizon, réseau)."""
    key = (ap.iata, hour_utc)
    with _weather_lock:
        hit = _weather_cache.get(key)
        if hit and time.monotonic() - hit[0] < WEATHER_TTL_S:
            return hit[1]
    params = {"latitude": ap.lat, "longitude": ap.lon, "hourly": ",".join([*WEATHER_VARS, "weather_code"]),
              "timezone": "UTC", "start_hour": hour_utc.strftime("%Y-%m-%dT%H:00"),
              "end_hour": hour_utc.strftime("%Y-%m-%dT%H:00")}
    try:
        resp = requests.get(OPEN_METEO, params=params, timeout=10)
        resp.raise_for_status()
        hourly = resp.json()["hourly"]
        values = {dst: hourly[src][0] for src, dst in WEATHER_VARS.items()}
        values["weather_group"] = weather_code_group(hourly["weather_code"][0])
    except (requests.RequestException, KeyError, IndexError, ValueError):
        values = None
    with _weather_lock:
        _weather_cache[key] = (time.monotonic(), values)
    return values


# ---------------------------------------------------------------- statistiques récentes
def recent_stats(s: Schedule, cursor_factory) -> dict:
    out = {"avg_dep_delay_7d_origin": None, "avg_delay_7d_route": None, "cancellation_rate_7d_airline": None,
           "traffic_index": None}
    queries = [
        ("avg_dep_delay_7d_origin", "SELECT avg_dep_delay_7d FROM serving_origin_stats WHERE dep_iata = %s",
         (s.dep_iata,)),
        ("avg_delay_7d_route", "SELECT avg_delay_7d FROM serving_route_stats WHERE dep_iata = %s AND arr_iata = %s",
         (s.dep_iata, s.arr_iata)),
        ("cancellation_rate_7d_airline",
         "SELECT cancellation_rate_7d FROM serving_airline_stats WHERE airline_iata = %s", (s.airline_iata,)),
        ("traffic_index", "SELECT traffic_index FROM serving_traffic WHERE dep_iata = %s AND hour_utc = %s",
         (s.dep_iata, s.sched_dep_utc.hour)),
    ]
    try:
        with cursor_factory() as cur:
            for name, sql, params in queries:
                cur.execute(sql, params)
                row = cur.fetchone()
                out[name] = float(row[0]) if row and row[0] is not None else None
    except Exception:  # noqa: BLE001 - tables serving absentes : features manquantes, le modèle impute
        pass
    return out


# ---------------------------------------------------------------- assemblage
def build(req, cursor_factory, weather_fn=forecast) -> FlightFeatures:
    s = resolve_schedule(req, cursor_factory)
    dep_ap, arr_ap = airport(s.dep_iata), airport(s.arr_iata)
    local = s.sched_dep_utc.astimezone(ZoneInfo(dep_ap.tz))
    row = {"dep_hour_local": local.hour, "dep_dow": spark_dow(local), "dep_month": local.month,
           "distance_km": round(haversine_km(dep_ap, arr_ap), 1), "airline_iata": s.airline_iata}
    row.update(recent_stats(s, cursor_factory))
    weather_ok = True
    for side, ap, ts in (("dep", dep_ap, s.sched_dep_utc), ("arr", arr_ap, s.sched_arr_utc)):
        wx = weather_fn(ap, nearest_hour(ts))
        weather_ok &= wx is not None
        for dst in WEATHER_VARS.values():
            row[f"{side}_{dst}"] = (wx or {}).get(dst)
        row[f"{side}_weather_group"] = (wx or {}).get("weather_group", "inconnu")
    missing = sorted(c for c in FEATURE_COLUMNS if row.get(c) is None)
    return FlightFeatures(s, row, weather_ok, missing)
