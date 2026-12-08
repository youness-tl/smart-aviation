"""Historique météo horaire Open-Meteo (archive ERA5) -> data/raw/weather/*.parquet.

Aéroports : tous ceux présents dans les CSV BTS de data/raw/bts/ + CMN, CDG, ORY.
Période : par défaut celle des CSV BTS, élargie (-1 jour, +2 jours) pour couvrir les heures UTC. Découpage par tranches d'un an,
plusieurs aéroports par requête, pause entre les requêtes et reprise sur erreur 429.

Exemple : python -m src.ingestion.historical.load_weather_history
"""
import argparse
import csv
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

from src.ingestion.common import DATA_DIR, get_logger
from src.ingestion.historical.bts_schema import resolve_columns
from src.ingestion.weather_producer import VARIABLES

API_URL = "https://archive-api.open-meteo.com/v1/archive"
BTS_DIR = DATA_DIR / "raw" / "bts"
OUTPUT_DIR = DATA_DIR / "raw" / "weather"
AIRPORTS_CSV = DATA_DIR / "reference" / "airports.csv"
EXTRA_AIRPORTS = ["CMN", "CDG", "ORY"]

log = get_logger("load_weather_history")


def bts_scope(bts_dir: Path = BTS_DIR) -> tuple[set[str], date, date]:
    """Aéroports et période couverts par les CSV BTS."""
    airports, dmin, dmax = set(), None, None
    for f in sorted(bts_dir.glob("*.csv")):
        header = pd.read_csv(f, nrows=0).columns.tolist()
        m = resolve_columns(header)
        df = pd.read_csv(f, usecols=[m["FL_DATE"], m["ORIGIN"], m["DEST"]], dtype=str)
        airports |= set(df[m["ORIGIN"]].dropna()) | set(df[m["DEST"]].dropna())
        dates = pd.to_datetime(df[m["FL_DATE"]], errors="coerce").dropna()
        lo, hi = dates.min().date(), dates.max().date()
        dmin = lo if dmin is None else min(dmin, lo)
        dmax = hi if dmax is None else max(dmax, hi)
    if dmin is None:
        raise FileNotFoundError(f"aucun CSV BTS dans {bts_dir}")
    return airports, dmin, dmax


def year_chunks(start: date, end: date) -> list[tuple[date, date]]:
    chunks, cur = [], start
    while cur <= end:
        stop = min(date(cur.year, 12, 31), end)
        chunks.append((cur, stop))
        cur = stop + timedelta(days=1)
    return chunks


def get_with_retry(params: dict, retries: int = 5, base_wait: float = 20.0, session=requests) -> list[dict]:
    for attempt in range(1, retries + 1):
        resp = session.get(API_URL, params=params, timeout=120)
        if resp.status_code == 429:
            wait = base_wait * attempt
            log.warning("rate_limited", attempt=attempt, wait_s=wait)
            time.sleep(wait)
            continue
        resp.raise_for_status()
        body = resp.json()
        return body if isinstance(body, list) else [body]
    raise RuntimeError("Open-Meteo : trop d'erreurs 429, réessayer plus tard")


def to_frame(codes: list[str], results: list[dict]) -> pd.DataFrame:
    frames = []
    for code, res in zip(codes, results):
        h = res["hourly"]
        df = pd.DataFrame({v: h.get(v) for v in VARIABLES})
        df.insert(0, "time", pd.to_datetime(h["time"], utc=True))
        df.insert(0, "airport_iata", code)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat)
    p.add_argument("--batch", type=int, default=25, help="aéroports par requête")
    p.add_argument("--pause-s", type=float, default=2.0)
    args = p.parse_args(argv)

    airports, start, end = bts_scope()
    # Les dates BTS sont locales : en UTC, un vol du soir du dernier jour part le lendemain (et une arrivée
    # peut tomber deux jours après) -> marge d'un jour avant et de deux jours après la période BTS
    start, end = args.start or start - timedelta(days=1), args.end or end + timedelta(days=2)
    airports |= set(EXTRA_AIRPORTS)

    coords = {}
    with open(AIRPORTS_CSV, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["iata_code"] in airports:
                coords[row["iata_code"]] = (row["latitude_deg"], row["longitude_deg"])
    unknown = sorted(airports - coords.keys())
    if unknown:
        log.warning("airports_without_coordinates", count=len(unknown), sample=unknown[:10])
    codes = sorted(coords)
    log.info("scope", airports=len(codes), start=str(start), end=str(end))

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for c_start, c_end in year_chunks(start, end):
        frames = []
        for i in range(0, len(codes), args.batch):
            batch = codes[i:i + args.batch]
            params = {
                "latitude": ",".join(coords[c][0] for c in batch),
                "longitude": ",".join(coords[c][1] for c in batch),
                "start_date": c_start.isoformat(),
                "end_date": c_end.isoformat(),
                "hourly": ",".join(VARIABLES),
                "timezone": "UTC",
            }
            frames.append(to_frame(batch, get_with_retry(params)))
            log.info("batch_done", chunk=f"{c_start}..{c_end}", done=min(i + args.batch, len(codes)), total=len(codes))
            time.sleep(args.pause_s)
        out = OUTPUT_DIR / f"weather_{c_start:%Y%m%d}_{c_end:%Y%m%d}.parquet"
        df = pd.concat(frames, ignore_index=True)
        df.to_parquet(out, index=False, coerce_timestamps="us", allow_truncated_timestamps=True)
        log.info("chunk_written", path=str(out), rows=len(df))
    return 0


if __name__ == "__main__":
    sys.exit(main())
