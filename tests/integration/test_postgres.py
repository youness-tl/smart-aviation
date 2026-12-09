"""Phase 8 : tests d'intégration PostgreSQL (service pgvector de la CI, ou conteneur jetable en local).

Prérequis : une base PostgreSQL + pgvector VIDE initialisée par scripts/init-postgres.sql, et les variables
SA_INTEGRATION=1, SA_PG_HOST, POSTGRES_DB (= smart_aviation), POSTGRES_USER, POSTGRES_PASSWORD.
Ne jamais pointer ces tests vers la base du projet : ils y écrivent.
"""
import os
import uuid

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(os.environ.get("SA_INTEGRATION") != "1",
                                reason="SA_INTEGRATION=1 requis (base PostgreSQL de test)")


@pytest.fixture
def conn():
    import psycopg2

    c = psycopg2.connect(host=os.environ.get("SA_PG_HOST", "localhost"), port=int(os.environ.get("SA_PG_PORT", 5432)),
                         dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
                         password=os.environ["POSTGRES_PASSWORD"])
    c.autocommit = True
    yield c
    c.close()


def scalar(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


def test_init_script_created_schema(conn):
    tables = {r for r in ("embeddings", "conversations", "notifications", "model_monitoring", "passagers", "vols",
                          "reservations") if scalar(conn, "SELECT to_regclass(%s) IS NOT NULL", (f"public.{r}",))}
    assert len(tables) == 7
    assert scalar(conn, "SELECT count(*) FROM pg_extension WHERE extname = 'vector'") == 1
    assert scalar(conn, "SELECT count(*) FROM vols WHERE numero_vol IN ('AT204','AT501','AF123')") == 3
    # un numéro de vol revient chaque jour : unique par (numero_vol, heure_dep) seulement
    assert scalar(conn, "SELECT count(*) FROM pg_constraint WHERE conname = 'vols_numero_vol_dep_key'") == 1


def test_pgvector_cosine_search(conn):
    from src.rag.embeddings import to_pgvector

    rng = np.random.default_rng(0)
    target = rng.normal(size=384)
    rows = [(f"ci-{uuid.uuid4()}", to_pgvector(v)) for v in (target, rng.normal(size=384), -target)]
    with conn.cursor() as cur:
        for i, (source, vec) in enumerate(rows):
            cur.execute("INSERT INTO embeddings (content, source, embedding) VALUES (%s, %s, %s::vector)",
                        (f"morceau {i}", source, vec))
        cur.execute("SELECT source FROM embeddings WHERE source LIKE 'ci-%%' ORDER BY embedding <=> %s::vector LIMIT 1",
                    (to_pgvector(target),))
        assert cur.fetchone()[0] == rows[0][0]


def test_api_predictions_table(conn):
    from src.api import db

    db.init_schema()
    db.init_schema()   # idempotent
    with db.cursor() as cur:
        cur.execute("INSERT INTO predictions (flight_iata, probability, is_delayed, model_version, source) "
                    "VALUES ('CI001', 0.42, 0, 'ci', 'request')")
    assert scalar(conn, "SELECT count(*) FROM predictions WHERE flight_iata = 'CI001'") >= 1
    assert db.ping()


def test_monitoring_metrics_to_exporter(conn):
    from src.monitoring import prometheus_exporter as ex
    from src.orchestration import tasks

    rows = [("2030-01-01", "share_drifted_columns", 0.42, {}), ("2030-01-01", "auc", 0.71, {}),
            ("2030-01-01", "feature_drift:distance_km", 0.02, {}), ("2029-12-31", "auc_daily", 0.7, {})]
    tasks.store_monitoring(rows)
    tasks.store_monitoring(rows)   # UPSERT : pas de doublon
    assert scalar(conn, "SELECT count(*) FROM model_monitoring WHERE run_date = '2030-01-01'") == 3
    families = {f.name: f for f in ex.DatabaseCollector().collect()}
    assert families["sa_monitoring_db_up"].samples[0].value == 1
    assert families["sa_model_auc"].samples[0].value == pytest.approx(0.71)
    assert families["sa_data_drift_score"].samples[0].value == pytest.approx(0.42)


def test_notifications_are_idempotent(conn):
    from src.monitoring import prometheus_exporter as ex
    from src.orchestration import tasks

    run = f"ci-{uuid.uuid4()}"
    assert tasks.insert_notification("drift", run, "test CI") is True
    assert tasks.insert_notification("drift", run, "test CI") is False
    payload = {"alerts": [{"status": "firing", "labels": {"alertname": "CITest", "severity": "slack"},
                           "annotations": {"summary": "ci"}, "fingerprint": run, "startsAt": "t0"}]}
    assert ex.store_notifications(ex.notification_rows(payload)) == 1
    assert ex.store_notifications(ex.notification_rows(payload)) == 0
