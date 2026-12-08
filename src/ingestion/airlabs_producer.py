"""Producteur AirLabs -> Kafka (topic flights-raw).

Utilise l'endpoint /schedules : c'est lui qui fournit dep_delayed / arr_delayed
(l'endpoint /flights ne donne que des positions). Chaque réponse brute est archivée
dans data/raw/airlabs/ pour pouvoir la rejouer sans consommer le quota (--replay).

Quota gratuit : 1 000 appels par mois. Le compteur est conservé dans
data/raw/airlabs/quota.json et le producteur s'arrête avant de le dépasser.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from src.ingestion.common import DATA_DIR, create_producer, envelope, get_logger, load_env, utc_now_iso

API_URL = "https://airlabs.co/api/v9/schedules"
TOPIC = "flights-raw"
ARCHIVE_DIR = DATA_DIR / "raw" / "airlabs"
MONTHLY_LIMIT = 900  # marge de sécurité sous les 1 000 appels du plan gratuit
PLACEHOLDER = "your_airlabs_api_key_here"

log = get_logger("airlabs_producer")


class QuotaExceeded(RuntimeError):
    pass


class Quota:
    """Compteur d'appels mensuel persistant."""

    def __init__(self, path: Path, monthly_limit: int = MONTHLY_LIMIT):
        self.path = path
        self.monthly_limit = monthly_limit

    def _read(self, month: str) -> int:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("month") == month:
                return int(data.get("calls", 0))
        return 0

    def consume(self, now: datetime | None = None) -> int:
        month = (now or datetime.now(timezone.utc)).strftime("%Y-%m")
        calls = self._read(month)
        if calls >= self.monthly_limit:
            raise QuotaExceeded(f"{calls}/{self.monthly_limit} appels AirLabs déjà utilisés en {month}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"month": month, "calls": calls + 1}), encoding="utf-8")
        return calls + 1


def to_message(rec: dict, ingested_at: str) -> dict | None:
    """Réponse AirLabs -> message flights-raw. Les heures sont prises en UTC."""
    flight = rec.get("flight_iata")
    if not flight:
        return None
    return envelope("airlabs", "flight_status", {
        "flight_iata": flight,
        "airline_iata": rec.get("airline_iata"),
        "dep_iata": rec.get("dep_iata"),
        "arr_iata": rec.get("arr_iata"),
        "dep_time": rec.get("dep_time_utc"),
        "arr_time": rec.get("arr_time_utc"),
        "dep_delayed": rec.get("dep_delayed") or 0,
        "arr_delayed": rec.get("arr_delayed") or 0,
        "status": rec.get("status"),
        "ingested_at": ingested_at,
    })


def fetch(api_key: str, dep_iata: str, quota: Quota) -> list[dict]:
    quota.consume()
    resp = requests.get(API_URL, params={"api_key": api_key, "dep_iata": dep_iata}, timeout=30)
    resp.raise_for_status()
    body = resp.json()
    if "error" in body:
        raise RuntimeError(f"AirLabs : {body['error']}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    archived = {"response": body.get("response", [])}  # sans le bloc "request", qui peut contenir la clé API
    (ARCHIVE_DIR / f"schedules_{dep_iata}_{stamp}.json").write_text(json.dumps(archived), encoding="utf-8")
    return archived["response"]


def replay_records(files: list[Path]) -> list[dict]:
    records = []
    for f in files:
        body = json.loads(f.read_text(encoding="utf-8"))
        records.extend(body.get("response", []))
    return records


def publish(producer, records: list[dict]) -> int:
    ingested_at = utc_now_iso()
    sent = 0
    for rec in records:
        msg = to_message(rec, ingested_at)
        if msg:
            producer.send(TOPIC, key=msg["flight_iata"], value=msg)
            sent += 1
    producer.flush()
    return sent


def main(argv=None) -> int:
    load_env()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--airports", default=os.environ.get("AIRLABS_AIRPORTS", "CMN,CDG,ORY"))
    # 900 appels / 30 jours / 3 aéroports ≈ un cycle toutes les 2 h 30
    p.add_argument("--interval-min", type=int, default=150)
    p.add_argument("--once", action="store_true", help="un seul cycle puis arrêt")
    p.add_argument("--replay", nargs="+", type=Path, help="rejoue des réponses archivées au lieu d'appeler l'API")
    args = p.parse_args(argv)

    producer = create_producer(log)
    if args.replay:
        n = publish(producer, replay_records(args.replay))
        log.info("replay_done", messages=n, files=len(args.replay))
        return 0

    api_key = os.environ.get("AIRLABS_API_KEY", "")
    if not api_key or api_key == PLACEHOLDER:
        log.error("missing_api_key", hint="renseigner AIRLABS_API_KEY dans .env (compte gratuit sur airlabs.co)")
        return 2

    quota = Quota(ARCHIVE_DIR / "quota.json")
    while True:
        for airport in [a.strip() for a in args.airports.split(",") if a.strip()]:
            try:
                n = publish(producer, fetch(api_key, airport, quota))
                log.info("airport_published", airport=airport, messages=n)
            except QuotaExceeded as e:
                log.error("quota_exceeded", detail=str(e))
                return 3
            except (requests.RequestException, RuntimeError) as e:
                log.error("airlabs_error", airport=airport, detail=str(e))
        if args.once:
            return 0
        time.sleep(args.interval_min * 60)


if __name__ == "__main__":
    sys.exit(main())
