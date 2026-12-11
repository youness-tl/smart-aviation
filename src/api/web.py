"""Endpoints du site web (Phase 9) : tableau de bord temps réel, WebSocket, administration MLOps.

  GET  /web/config                configuration publique du site (URL Grafana, admin activé ?)
  GET  /dashboard/summary         compteurs des vols (programme PostgreSQL) + retards prévus par le modèle
  GET  /dashboard/routes          prochaine liaison de chaque route avec la prédiction du modèle (carte)
  GET  /dashboard/airlines        taux de retard 7 j par compagnie (données BTS, couche de service)
  WS   /ws                        instantané (compteurs + routes) poussé toutes les SA_WS_INTERVAL_S secondes
  GET  /admin/check               vérifie le jeton d'administration (en-tête X-Admin-Token)
  GET  /admin/monitoring          AUC, dérive, alertes (table model_monitoring)
  POST /admin/trigger-retrain     déclenche dag_retrain_trigger (API REST d'Airflow)
  GET  /admin/retrain/{run_id}    état du réentraînement

Les vols du programme sont SIMULÉS (Phase 6) et tous « ON_TIME » : le statut « retard prévu » de la carte et des
compteurs vient du modèle, pas d'une source officielle ; le site l'affiche comme tel.
Les prédictions des routes sont calculées en arrière-plan toutes les SA_DASHBOARD_REFRESH_S secondes (0 = jamais) :
une page ou un client WebSocket ne déclenche jamais d'appel au modèle ni à la météo.
"""
from __future__ import annotations

import asyncio
import hmac
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from prometheus_client import Gauge

from src.api import db, features
from src.api.config import settings
from src.ingestion.common import get_logger

log = get_logger("web")
router = APIRouter()
WS_CLIENTS = Gauge("sa_ws_clients", "Clients WebSocket connectés au tableau de bord")

AIRLINE_NAMES = {   # compagnies du jeu BTS (janvier 2024) et du programme simulé
    "9E": "Endeavor Air", "AA": "American Airlines", "AS": "Alaska Airlines", "B6": "JetBlue", "DL": "Delta",
    "F9": "Frontier", "G4": "Allegiant", "HA": "Hawaiian", "MQ": "Envoy Air", "NK": "Spirit", "OH": "PSA Airlines",
    "OO": "SkyWest", "UA": "United", "WN": "Southwest", "YX": "Republic", "AT": "Royal Air Maroc",
    "AF": "Air France", "EK": "Emirates",
}

COUNTS_SQL = """
SELECT count(*) FILTER (WHERE heure_dep::date = d.today)                                   AS vols_du_jour,
       count(*) FILTER (WHERE statut = 'ACTIVE' OR (source = 'simulation' AND heure_dep <= d.now
                          AND heure_arr > d.now AND statut <> 'CANCELLED'))              AS en_vol,
       count(*) FILTER (WHERE heure_dep::date = d.today AND statut = 'CANCELLED')         AS annules,
       count(*) FILTER (WHERE heure_dep::date = d.today
                          AND (statut = 'DELAYED' OR retard_minutes > 15))                AS retards_signales,
       count(*) FILTER (WHERE heure_dep > d.now AND heure_dep <= d.now + interval '24 hours') AS departs_24h
FROM vols_visibles, (SELECT timezone('UTC', now()) AS now, timezone('UTC', now())::date AS today) d
"""

NEXT_DEPARTURES_SQL = """
SELECT DISTINCT ON (aeroport_dep, aeroport_arr) numero_vol, aeroport_dep, aeroport_arr, heure_dep, compagnie,
       source, statut, retard_minutes
FROM vols_visibles
WHERE heure_dep > timezone('UTC', now()) AND heure_dep <= timezone('UTC', now()) + interval '48 hours'
  AND statut <> 'CANCELLED'
ORDER BY aeroport_dep, aeroport_arr, heure_dep
"""


# ---------------------------------------------------------------- prédictions des routes (arrière-plan)
class RouteBoard:
    """Cache des prédictions de la prochaine liaison de chaque route, rafraîchi par un fil d'arrière-plan."""

    def __init__(self):
        self.lock = threading.Lock()
        self.routes: list[dict] = []
        self.updated_at: datetime | None = None
        self.error: str | None = None
        self._thread: threading.Thread | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {"routes": list(self.routes), "updated_at": self.updated_at, "error": self.error}

    def refresh(self, predict_fn) -> None:
        with db.cursor() as cur:
            cur.execute(NEXT_DEPARTURES_SQL)
            rows = cur.fetchall()
        routes = []
        for flight, dep, arr, sched, airline, source, real_status, delay in rows:
            entry = {"flight": flight, "dep_iata": dep, "arr_iata": arr, "airline": airline,
                     "sched_dep_utc": sched.replace(tzinfo=timezone.utc), "status": "inconnu",
                     "source": source, "real_status": real_status, "announced_delay_min": delay or 0}
            try:
                a, b = features.airport(dep), features.airport(arr)
                entry.update(dep_lat=a.lat, dep_lon=a.lon, arr_lat=b.lat, arr_lon=b.lon)
                p = predict_fn(flight, dep, arr, entry["sched_dep_utc"])
                entry.update(probability=p["probability"], is_delayed=p["is_delayed"],
                             decision_threshold=p["decision_threshold"],
                             status="retard_prevu" if p["is_delayed"] else "a_l_heure_prevu")
            except Exception as e:  # noqa: BLE001 - une route en erreur n'empêche pas les autres
                entry["detail"] = str(e)[:120]
            routes.append(entry)
        with self.lock:
            self.routes, self.updated_at, self.error = routes, datetime.now(timezone.utc), None
        log.info("routes_refreshed", n=len(routes), delayed=sum(r.get("is_delayed", 0) for r in routes))

    def start(self, predict_fn, every_s: int) -> None:
        if every_s <= 0 or self._thread is not None:
            return

        def loop():
            while True:
                try:
                    self.refresh(predict_fn)
                except Exception as e:  # noqa: BLE001 - on réessaie au prochain cycle
                    with self.lock:
                        self.error = str(e)[:200]
                    log.warning("routes_refresh_failed", detail=str(e)[:200])
                time.sleep(every_s)

        self._thread = threading.Thread(target=loop, name="route-board", daemon=True)
        self._thread.start()


board = RouteBoard()


def summarize(counts: dict, routes: list[dict]) -> dict:
    """Compteurs du tableau de bord (pure, testée)."""
    evaluated = [r for r in routes if "is_delayed" in r]
    return {**counts, "routes_surveillees": len(routes), "routes_evaluees": len(evaluated),
            "retards_prevus": sum(r["is_delayed"] for r in evaluated)}


def counts_from_db() -> dict:
    with db.cursor() as cur:
        cur.execute(COUNTS_SQL)
        row = cur.fetchone()
        names = [d[0] for d in cur.description]
    return dict(zip(names, (int(v or 0) for v in row)))


def dashboard_snapshot() -> dict:
    from src.api import live_flights

    snap = board.snapshot()
    try:
        live = live_flights.status()
    except Exception:  # noqa: BLE001 - le tableau de bord reste disponible sans l'état AirLabs
        live = {"active": False, "source": "simulation"}
    return {"type": "snapshot", "server_time": datetime.now(timezone.utc),
            "counts": summarize(counts_from_db(), snap["routes"]), "routes": snap["routes"],
            "routes_updated_at": snap["updated_at"], "routes_error": snap["error"],
            "synthetic_schedule": not live.get("active"), "live": live}


@router.get("/web/config")
def web_config():
    return {"grafana_url": settings.grafana_url, "grafana_dashboard": "/d/smart-aviation-ml",
            "admin_enabled": bool(settings.admin_token), "ws_interval_s": settings.ws_interval_s}


@router.get("/dashboard/summary")
def dashboard_summary():
    try:
        return jsonable_encoder(dashboard_snapshot())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"base indisponible : {str(e)[:120]}") from e


@router.get("/dashboard/routes")
def dashboard_routes():
    return jsonable_encoder(board.snapshot())


@router.get("/dashboard/airlines")
def dashboard_airlines():
    try:
        with db.cursor() as cur:
            cur.execute("""SELECT airline_iata, delay_rate_7d, n_flights_7d, cancellation_rate_7d, as_of
                           FROM serving_airline_stats WHERE delay_rate_7d IS NOT NULL ORDER BY delay_rate_7d DESC""")
            rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "statistiques indisponibles (lancer src.serving.build_serving)") from e
    return {"source": "BTS (vols américains), 7 derniers jours connus",
            "airlines": [{"airline_iata": a, "name": AIRLINE_NAMES.get(a, a), "delay_rate": round(d, 4),
                          "n_flights": n, "cancellation_rate": round(c or 0, 4), "as_of": str(day)}
                         for a, d, n, c, day in rows]}


@router.websocket("/ws")
async def websocket_dashboard(ws: WebSocket):
    await ws.accept()
    WS_CLIENTS.inc()
    try:
        while True:
            try:
                payload = jsonable_encoder(await run_in_threadpool(dashboard_snapshot))
            except Exception as e:  # noqa: BLE001 - le client reste connecté, l'erreur est affichée
                payload = {"type": "error", "detail": str(e)[:120]}
            await ws.send_json(payload)
            await asyncio.sleep(settings.ws_interval_s)
    except WebSocketDisconnect:
        pass
    finally:
        WS_CLIENTS.dec()


# ---------------------------------------------------------------- administration
def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        raise HTTPException(503, "administration désactivée : définir ADMIN_TOKEN dans .env")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise HTTPException(401, "jeton d'administration invalide")


class RetrainRequest(BaseModel):
    force: bool = False


def latest_monitoring(rows: list[tuple]) -> dict:
    """rows : (run_date, metric, value) du dernier rapport + auc_daily -> résumé (pure, testée)."""
    out = {"run_date": None, "auc": None, "drift_score": None, "n_drifted_features": None, "alert_level": None,
           "max_null_rate": None, "top_drift": [], "daily_auc": []}
    names = {"auc": "auc", "share_drifted_columns": "drift_score", "n_drifted_columns": "n_drifted_features",
             "alert_level": "alert_level", "max_null_rate": "max_null_rate"}
    drift = []
    for day, metric, value in rows:
        if metric == "auc_daily":
            out["daily_auc"].append({"day": str(day), "auc": value})
        elif metric.startswith("feature_drift:"):
            drift.append({"feature": metric.split(":", 1)[1], "score": value})
        elif metric in names:
            out[names[metric]] = value
            out["run_date"] = str(day)
    out["top_drift"] = sorted(drift, key=lambda d: -(d["score"] or 0))[:8]
    out["daily_auc"].sort(key=lambda d: d["day"])
    return out


@router.get("/admin/check", dependencies=[Depends(require_admin)])
def admin_check():
    return {"ok": True}


@router.get("/admin/monitoring", dependencies=[Depends(require_admin)])
def admin_monitoring():
    try:
        with db.cursor() as cur:
            cur.execute("""SELECT run_date, metric, value FROM model_monitoring
                           WHERE (metric <> 'auc_daily' AND run_date = (SELECT max(run_date) FROM model_monitoring
                                                                       WHERE metric = 'share_drifted_columns'))
                              OR metric = 'auc_daily' ORDER BY run_date""")
            rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "surveillance indisponible (lancer dag_drift_monitoring)") from e
    return latest_monitoring(rows)


def airflow():
    from src.orchestration.airflow_client import AirflowClient

    return AirflowClient(url=settings.airflow_url)


@router.post("/admin/trigger-retrain", dependencies=[Depends(require_admin)])
def trigger_retrain(req: RetrainRequest):
    try:
        run = airflow().trigger(conf={"force": req.force}, prefix="web")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Airflow injoignable : {str(e)[:150]}") from e
    log.info("retrain_triggered", run_id=run["dag_run_id"], force=req.force)
    return {"dag_run_id": run["dag_run_id"], "state": run["state"], "force": req.force}


@router.get("/admin/retrain/{run_id}", dependencies=[Depends(require_admin)])
def retrain_status(run_id: str):
    from src.orchestration.airflow_client import verdict

    try:
        client = airflow()
        run, tasks = client.run(run_id), client.task_states(run_id)
    except Exception as e:  # noqa: BLE001
        if getattr(getattr(e, "response", None), "status_code", None) == 404:
            raise HTTPException(404, f"réentraînement inconnu : {run_id}") from e
        raise HTTPException(502, f"Airflow injoignable : {str(e)[:150]}") from e
    return {"dag_run_id": run_id, "state": run["state"], "tasks": tasks, "verdict": verdict(run["state"], tasks)}
