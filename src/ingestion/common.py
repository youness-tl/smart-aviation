"""Outils partagés par les producteurs Kafka : configuration, logs JSON, producteur avec reprise."""
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import structlog

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"


def load_env(path: Path = PROJECT_ROOT / ".env") -> None:
    """Charge .env dans os.environ sans écraser les variables déjà définies."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def get_logger(name: str):
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    logging.getLogger("kafka").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )
    return structlog.get_logger(name)


def kafka_bootstrap() -> str:
    """kafka:29092 depuis un conteneur, localhost:9092 depuis la machine hôte."""
    if os.environ.get("SA_KAFKA_BOOTSTRAP"):
        return os.environ["SA_KAFKA_BOOTSTRAP"]
    if Path("/.dockerenv").exists():
        return os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")
    return "localhost:9092"


def create_producer(log, attempts: int = 3, delay_s: float = 5.0):
    from kafka import KafkaProducer
    from kafka.errors import NoBrokersAvailable

    servers = kafka_bootstrap()
    for attempt in range(1, attempts + 1):
        try:
            producer = KafkaProducer(
                bootstrap_servers=servers,
                key_serializer=lambda k: k.encode("utf-8") if k is not None else None,
                value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
                acks="all",
                retries=3,
                linger_ms=50,
            )
            log.info("kafka_connected", servers=servers, attempt=attempt)
            return producer
        except NoBrokersAvailable:
            log.warning("kafka_unavailable", servers=servers, attempt=attempt, max_attempts=attempts)
            if attempt == attempts:
                raise
            time.sleep(delay_s)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def envelope(source: str, event_type: str, payload: dict) -> dict:
    """Enveloppe commune à tous les messages (cahier des charges, section 7)."""
    return {"event_id": str(uuid.uuid4()), "event_type": event_type, "source": source, **payload}
