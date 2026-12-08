"""Référentiel aéroports OurAirports -> data/reference/airports.csv.

Garde les aéroports qui ont un code IATA, ajoute le code ICAO et le fuseau horaire
(calculé à partir des coordonnées avec timezonefinder), nécessaire pour convertir
les heures locales BTS en UTC.
"""
import argparse
import csv
import io
import sys
from pathlib import Path

import requests
from timezonefinder import TimezoneFinder

from src.ingestion.common import DATA_DIR, get_logger

SOURCE_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
OUTPUT = DATA_DIR / "reference" / "airports.csv"
# Codes IATA renommés : les données historiques (BTS) gardent l'ancien code -> ancien: nouveau
LEGACY_IATA = {"PBI": "DJT"}  # West Palm Beach, renommé en 2025
FIELDS = ["iata_code", "ident", "name", "iso_country", "latitude_deg", "longitude_deg", "timezone", "type"]

log = get_logger("load_airports")


def transform(rows, tf: TimezoneFinder | None = None) -> list[dict]:
    tf = tf or TimezoneFinder()
    out, seen = [], set()
    for r in rows:
        iata = (r.get("iata_code") or "").strip().upper()
        if len(iata) != 3 or iata in seen or r.get("type") == "closed":
            continue
        lat, lon = float(r["latitude_deg"]), float(r["longitude_deg"])
        icao = (r.get("icao_code") or r.get("gps_code") or r.get("ident") or "").strip().upper()
        seen.add(iata)
        out.append({
            "iata_code": iata,
            "ident": icao,
            "name": r.get("name", "").strip(),
            "iso_country": r.get("iso_country", "").strip(),
            "latitude_deg": lat,
            "longitude_deg": lon,
            "timezone": tf.timezone_at(lng=lon, lat=lat) or "",
            "type": r.get("type", ""),
        })
    by_code = {r["iata_code"]: r for r in out}
    for old, new in LEGACY_IATA.items():
        if old not in seen and new in by_code:
            out.append({**by_code[new], "iata_code": old})
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=OUTPUT)
    args = p.parse_args(argv)

    resp = requests.get(SOURCE_URL, timeout=120)
    resp.raise_for_status()
    rows = transform(csv.DictReader(io.StringIO(resp.content.decode("utf-8"))))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    log.info("airports_written", path=str(args.output), airports=len(rows),
             without_timezone=sum(1 for r in rows if not r["timezone"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
