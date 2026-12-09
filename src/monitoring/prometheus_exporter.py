"""Exportateur Prometheus de la qualité ML (port 8001) + récepteur des alertes d'Alertmanager.

GET  /metrics       métriques lues dans PostgreSQL à chaque collecte (table model_monitoring, écrite par le DAG
                    dag_drift_monitoring ; table predictions, écrite par l'API) :
                      sa_model_auc                      AUC du dernier rapport (vols étiquetés les plus récents)
                      sa_model_auc_daily{day}           AUC jour par jour de la période étiquetée
                      sa_data_drift_score               part des colonnes en dérive (0 à 1)
                      sa_n_drifted_features             nombre de colonnes en dérive
                      sa_feature_drift_score{feature}   score Evidently de chaque colonne
                      sa_feature_drifted{feature}       1 si la colonne est en dérive
                      sa_prediction_drift, sa_target_drift, sa_max_null_rate, sa_delay_rate
                      sa_monitoring_alert_level         0 aucune, 1 orange / qualité, 2 rouge
                      sa_monitoring_last_run_timestamp  date du dernier rapport (secondes epoch)
                      sa_predictions_logged_total{model_version}  prédictions journalisées par l'API (table predictions)
                    Les compteurs et la latence de l'API (sa_predictions_total, sa_api_request_seconds) sont exposés par
                    l'API elle-même (api:8000/metrics) : Prometheus collecte les deux.
POST /alertmanager  webhook d'Alertmanager : chaque alerte devient une ligne de la table notifications (idempotente),
                    relayée sur Slack si SLACK_WEBHOOK_URL est défini.
GET  /health

Lancement : python -m src.monitoring.prometheus_exporter (service monitoring-exporter de docker-compose).
"""
from __future__ import annotations

import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector, CollectorRegistry

from src.ingestion.common import get_logger

log = get_logger("monitoring")
MODEL = "smart-aviation-delay-classifier"

SCALARS = {   # métrique model_monitoring -> (nom Prometheus, aide)
    "auc": ("sa_model_auc", "AUC du classifieur sur les vols étiquetés les plus récents"),
    "share_drifted_columns": ("sa_data_drift_score", "Part des colonnes en dérive (Evidently)"),
    "n_drifted_columns": ("sa_n_drifted_features", "Nombre de colonnes en dérive"),
    "prediction_drift": ("sa_prediction_drift", "1 si la probabilité prédite dérive"),
    "target_drift": ("sa_target_drift", "1 si le taux de retard dérive"),
    "max_null_rate": ("sa_max_null_rate", "Plus forte part de valeurs manquantes d'une feature"),
    "delay_rate": ("sa_delay_rate", "Taux de vols en retard de la période courante"),
    "alert_level": ("sa_monitoring_alert_level", "0 aucune alerte, 1 orange ou qualité, 2 rouge"),
    "n_current_rows": ("sa_monitoring_current_rows", "Lignes du jeu courant analysé"),
}


def pg_connect():
    import psycopg2

    return psycopg2.connect(host=os.environ.get("SA_PG_HOST", "postgres"), port=int(os.environ.get("SA_PG_PORT", "5432")),
                            dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
                            password=os.environ["POSTGRES_PASSWORD"], connect_timeout=5)


def latest_rows(cur) -> list[tuple]:
    """Dernière valeur de chaque métrique du dernier rapport (hors AUC journalière)."""
    cur.execute("""SELECT metric, value, EXTRACT(EPOCH FROM created_at) FROM model_monitoring
                   WHERE model_name = %s AND metric <> 'auc_daily'
                     AND run_date = (SELECT max(run_date) FROM model_monitoring
                                     WHERE model_name = %s AND metric = 'share_drifted_columns')""", (MODEL, MODEL))
    return cur.fetchall()


def build_families(rows, daily, logged) -> list:
    """rows : (metric, value, epoch) ; daily : (day, auc) ; logged : (model_version, n). Pure, testée."""
    families = []
    values = {m: v for m, v, _ in rows if v is not None}
    for metric, (name, doc) in SCALARS.items():
        if metric in values:
            families.append(GaugeMetricFamily(name, doc, value=float(values[metric])))
    score = GaugeMetricFamily("sa_feature_drift_score", "Score de dérive Evidently par colonne", labels=["feature"])
    for metric, value in sorted(values.items()):
        if metric.startswith("feature_drift:"):
            score.add_metric([metric.split(":", 1)[1]], float(value))
    families.append(score)
    if rows:
        families.append(GaugeMetricFamily("sa_monitoring_last_run_timestamp", "Date du dernier rapport (epoch)",
                                          value=max(float(t) for _, _, t in rows)))
    auc_daily = GaugeMetricFamily("sa_model_auc_daily", "AUC par jour de vol (période étiquetée)", labels=["day"])
    for day, value in daily:
        auc_daily.add_metric([str(day)], float(value))
    families.append(auc_daily)
    total = CounterMetricFamily("sa_predictions_logged", "Prédictions journalisées par l'API", labels=["model_version"])
    for version, n in logged:
        total.add_metric([str(version)], float(n))
    families.append(total)
    return families


class DatabaseCollector(Collector):
    def collect(self):
        up = GaugeMetricFamily("sa_monitoring_db_up", "1 si PostgreSQL a répondu")
        try:
            with pg_connect() as conn, conn.cursor() as cur:
                rows = latest_rows(cur)
                cur.execute("""SELECT run_date, value FROM model_monitoring WHERE model_name = %s
                               AND metric = 'auc_daily' ORDER BY run_date DESC LIMIT 30""", (MODEL,))
                daily = cur.fetchall()
                cur.execute("SELECT to_regclass('public.predictions') IS NOT NULL")
                logged = []
                if cur.fetchone()[0]:
                    cur.execute("SELECT coalesce(model_version, '?'), count(*) FROM predictions GROUP BY 1")
                    logged = cur.fetchall()
            yield from build_families(rows, daily, logged)
            up.add_metric([], 1)
        except Exception as exc:   # noqa: BLE001 - la collecte ne doit jamais tomber : on expose db_up = 0
            log.warning("collect_failed", error=str(exc))
            up.add_metric([], 0)
        yield up


REGISTRY = CollectorRegistry()
REGISTRY.register(DatabaseCollector())


# ---------------------------------------------------------------- webhook Alertmanager
def notification_rows(payload: dict) -> list[tuple[str, str, str]]:
    """Payload Alertmanager (v4) -> (message, type, clé d'idempotence). Pure, testée."""
    out = []
    for alert in payload.get("alerts", []):
        labels, notes = alert.get("labels", {}), alert.get("annotations", {})
        status = alert.get("status", payload.get("status", "firing"))
        text = notes.get("summary") or notes.get("description") or labels.get("alertname", "alerte")
        message = (f"[{status.upper()}] {labels.get('alertname', '?')} ({labels.get('severity', '?')}) : {text}")
        key = hashlib.sha256(f"{alert.get('fingerprint')}|{status}|{alert.get('startsAt')}".encode()).hexdigest()[:40]
        out.append((message, "alerte", f"alertmanager:{key}"))
    return out


def store_notifications(rows) -> int:
    created = 0
    with pg_connect() as conn, conn.cursor() as cur:
        for message, kind, key in rows:
            cur.execute("""INSERT INTO notifications (message, type, idempotency_key) VALUES (%s, %s, %s)
                           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""", (message, kind, key))
            if cur.fetchone() is not None:
                created += 1
                relay_slack(message)
    return created


def relay_slack(message: str) -> None:
    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if webhook:
        import requests

        try:
            requests.post(webhook, json={"text": f"[Smart Aviation] {message}"}, timeout=10)
        except requests.RequestException as exc:
            log.warning("slack_failed", error=str(exc))


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - nom imposé par http.server
        if self.path.startswith("/metrics"):
            self._send(200, generate_latest(REGISTRY), CONTENT_TYPE_LATEST)
        elif self.path.startswith("/health"):
            self._send(200, b'{"status": "ok"}')
        else:
            self._send(404, b'{"detail": "not found"}')

    def do_POST(self):  # noqa: N802
        if not self.path.startswith("/alertmanager"):
            self._send(404, b'{"detail": "not found"}')
            return
        length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
            rows = notification_rows(payload)
            created = store_notifications(rows)
        except (ValueError, KeyError) as exc:
            self._send(400, json.dumps({"detail": str(exc)}).encode())
            return
        log.info("alertmanager_webhook", alerts=len(rows), created=created)
        self._send(200, json.dumps({"received": len(rows), "created": created}).encode())

    def log_message(self, *args):   # pas de journal par requête (Prometheus collecte toutes les 15 s)
        pass


def main() -> int:
    port = int(os.environ.get("EXPORTER_PORT", "8001"))
    log.info("exporter_started", port=port)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()   # nosec B104 - écoute dans le conteneur
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
