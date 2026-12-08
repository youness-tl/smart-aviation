"""Mouvements ADS-B OpenSky (départs + arrivées) -> data/raw/opensky/*.parquet.

Sert uniquement à calculer traffic_index : OpenSky n'a pas d'horaire prévu, donc pas de retard.
Authentification OAuth2 (client credentials) : OPENSKY_CLIENT_ID / OPENSKY_CLIENT_SECRET dans .env.

Exemple : python -m src.ingestion.historical.load_opensky --start 2026-12-01 --end 2026-12-03
"""
import argparse
import csv
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

from src.ingestion.common import DATA_DIR, get_logger, load_env

TOKEN_URL = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
API_URL = "https://opensky-network.org/api/flights/{kind}"
AIRPORTS_CSV = DATA_DIR / "reference" / "airports.csv"
OUTPUT_DIR = DATA_DIR / "raw" / "opensky"
FIELDS = ["icao24", "callsign", "estDepartureAirport", "estArrivalAirport", "firstSeen", "lastSeen"]
PLACEHOLDERS = {"", "your_opensky_client_id_here", "your_opensky_client_secret_here"}

log = get_logger("load_opensky")


def get_token(client_id: str, client_secret: str, session=requests) -> str:
    resp = session.post(TOKEN_URL, data={
        "grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
    }, timeout=30)
    resp.raise_for_status()
    return resp.json()["access_token"]


def icao_to_iata(path=AIRPORTS_CSV) -> dict[str, str]:
    with open(path, encoding="utf-8", newline="") as f:
        return {r["ident"]: r["iata_code"] for r in csv.DictReader(f) if r["ident"]}


def to_frame(records: list[dict], mapping: dict[str, str]) -> pd.DataFrame:
    df = pd.DataFrame(records, columns=FIELDS)
    if df.empty:
        return df.assign(dep_iata=pd.Series(dtype=str), arr_iata=pd.Series(dtype=str))
    df["callsign"] = df["callsign"].fillna("").str.strip()
    df = df.drop_duplicates(subset=["icao24", "firstSeen", "lastSeen"])
    df["dep_iata"] = df["estDepartureAirport"].map(mapping)
    df["arr_iata"] = df["estArrivalAirport"].map(mapping)
    df["firstSeen"] = pd.to_datetime(df["firstSeen"], unit="s", utc=True)
    df["lastSeen"] = pd.to_datetime(df["lastSeen"], unit="s", utc=True)
    return df.reset_index(drop=True)


def fetch_day(token: str, airport_icao: str, day: date, session=requests) -> list[dict]:
    begin = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
    end = begin + 86400
    records = []
    for kind in ("departure", "arrival"):
        resp = session.get(API_URL.format(kind=kind), params={"airport": airport_icao, "begin": begin, "end": end},
                           headers={"Authorization": f"Bearer {token}"}, timeout=60)
        if resp.status_code == 404:  # OpenSky répond 404 quand il n'y a aucun vol
            continue
        resp.raise_for_status()
        records.extend(resp.json())
    return records


def main(argv=None) -> int:
    load_env()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--airports", default="GMMN,LFPG,LFPO")
    p.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=2))
    p.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1))
    p.add_argument("--pause-s", type=float, default=1.0)
    args = p.parse_args(argv)

    cid, secret = os.environ.get("OPENSKY_CLIENT_ID", ""), os.environ.get("OPENSKY_CLIENT_SECRET", "")
    if cid in PLACEHOLDERS or secret in PLACEHOLDERS:
        log.error("missing_credentials",
                  hint="renseigner OPENSKY_CLIENT_ID et OPENSKY_CLIENT_SECRET dans .env (compte gratuit opensky-network.org)")
        return 2

    token = get_token(cid, secret)
    mapping = icao_to_iata()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    day = args.start
    while day <= args.end:
        records = []
        for icao in [a.strip() for a in args.airports.split(",") if a.strip()]:
            records.extend(fetch_day(token, icao, day))
            time.sleep(args.pause_s)
        df = to_frame(records, mapping)
        out = OUTPUT_DIR / f"opensky_{day:%Y%m%d}.parquet"
        df.to_parquet(out, index=False, coerce_timestamps="us", allow_truncated_timestamps=True)
        log.info("day_written", day=str(day), movements=len(df), path=str(out))
        day += timedelta(days=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
