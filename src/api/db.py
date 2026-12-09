"""Accès PostgreSQL de l'API : pool de connexions et tables propres à l'API (predictions)."""
import threading
from contextlib import contextmanager

from src.api.config import settings
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

_pool = None
_lock = threading.Lock()

# Journal des prédictions : lu par dag_drift_monitoring (features identiques au contrat Gold)
PREDICTIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS predictions (id SERIAL PRIMARY KEY, created_at TIMESTAMP DEFAULT NOW(), "
    "flight_iata VARCHAR(10), flight_date DATE, dep_iata VARCHAR(5), arr_iata VARCHAR(5), sched_dep_utc TIMESTAMP, "
    + ", ".join(f"{c} DOUBLE PRECISION" for c in NUMERIC_FEATURES) + ", "
    + ", ".join(f"{c} VARCHAR(30)" for c in CATEGORICAL_FEATURES) + ", "
    "probability DOUBLE PRECISION, is_delayed INT, model_version VARCHAR(10), source VARCHAR(20));"
    "CREATE INDEX IF NOT EXISTS idx_predictions_created ON predictions(created_at);"
)


def pool():
    global _pool
    with _lock:
        if _pool is None:
            from psycopg2.pool import ThreadedConnectionPool

            _pool = ThreadedConnectionPool(1, 8, host=settings.pg_host, port=settings.pg_port, dbname=settings.pg_db,
                                           user=settings.pg_user, password=settings.pg_password, connect_timeout=5)
    return _pool


@contextmanager
def cursor():
    """Curseur dans une transaction ; commit à la sortie, rollback en cas d'erreur."""
    p = pool()
    conn = p.getconn()
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        p.putconn(conn)


def init_schema() -> None:
    with cursor() as cur:
        cur.execute(PREDICTIONS_DDL)


def ping() -> bool:
    try:
        with cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1
    except Exception:  # noqa: BLE001 - /health ne doit jamais lever
        return False
