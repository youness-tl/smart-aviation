"""Producteur météo Open-Meteo (Forecast API, gratuite, sans clé) -> Kafka (topic weather).

Un seul appel pour tous les aéroports (coordonnées lues dans data/reference/airports.csv).
Mêmes variables que l'historique (load_weather_history.py) : pas de visibility,
absente de l'archive, donc inutilisable par le modèle.
"""
import argparse
import csv
import os
import sys
import time

import requests

from src.ingestion.common import DATA_DIR, create_producer, envelope, get_logger, load_env

API_URL = "https://api.open-meteo.com/v1/forecast"
TOPIC = "weather"
VARIABLES = [
    "temperature_2m", "precipitation", "snowfall", "wind_speed_10m", "wind_gusts_10m",
    "wind_direction_10m", "cloud_cover", "pressure_msl", "weather_code",
]
AIRPORTS_CSV = DATA_DIR / "reference" / "airports.csv"

log = get_logger("weather_producer")


def load_coordinates(iata_codes: list[str], path=AIRPORTS_CSV) -> dict[str, tuple[float, float]]:
    wanted = set(iata_codes)
    coords = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["iata_code"] in wanted:
                coords[row["iata_code"]] = (float(row["latitude_deg"]), float(row["longitude_deg"]))
    missing = wanted - coords.keys()
    if missing:
        raise ValueError(f"aéroports absents de {path.name} : {sorted(missing)}")
    return coords


def fetch_current(coords: dict[str, tuple[float, float]]) -> list[dict]:
    codes = list(coords)
    params = {
        "latitude": ",".join(str(coords[c][0]) for c in codes),
        "longitude": ",".join(str(coords[c][1]) for c in codes),
        "current": ",".join(VARIABLES),
        "timezone": "UTC",
    }
    resp = requests.get(API_URL, params=params, timeout=30)
    resp.raise_for_status()
    body = resp.json()
    results = body if isinstance(body, list) else [body]  # liste si plusieurs coordonnées
    return to_messages(codes, results)


def to_messages(codes: list[str], results: list[dict]) -> list[dict]:
    msgs = []
    for code, res in zip(codes, results):
        cur = res["current"]
        msgs.append(envelope("open-meteo", "weather_observation", {
            "airport_iata": code,
            "time": cur["time"] + ":00Z" if len(cur["time"]) == 16 else cur["time"],
            **{v: cur.get(v) for v in VARIABLES},
        }))
    return msgs


def main(argv=None) -> int:
    load_env()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--airports", default=os.environ.get("WEATHER_AIRPORTS", "CMN,CDG,ORY"))
    p.add_argument("--interval-min", type=int, default=60)
    p.add_argument("--once", action="store_true")
    args = p.parse_args(argv)

    coords = load_coordinates([a.strip() for a in args.airports.split(",") if a.strip()])
    producer = create_producer(log)
    while True:
        try:
            msgs = fetch_current(coords)
            for m in msgs:
                producer.send(TOPIC, key=m["airport_iata"], value=m)
            producer.flush()
            log.info("weather_published", messages=len(msgs), airports=list(coords))
        except requests.RequestException as e:
            log.error("open_meteo_error", detail=str(e))
        if args.once:
            return 0
        time.sleep(args.interval_min * 60)


if __name__ == "__main__":
    sys.exit(main())
