"""API d'inférence Smart Aviation (FastAPI).

  POST /predict/delay      risque de retard d'un vol (features construites par l'API, voir features.py)
  POST /predict/anomaly    détection d'anomalie capteurs (autoencodeur LSTM)
  POST /chat               chatbot RAG (pgvector + Ollama, secours sans LLM)
  GET  /passengers/{id}    segment et destinations recommandées (données simulées)
  GET  /health             état de l'API, de PostgreSQL et des modèles
  GET  /metrics            métriques Prometheus
  + endpoints du site web (tableau de bord, WebSocket /ws, administration) : voir web.py

Lancement : uvicorn src.api.main:app --host 0.0.0.0 --port 8000   (conteneur sa-api, port 8000)
"""
import threading
import time
from contextlib import asynccontextmanager

import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from src.api import (analytics, auth, db, explain, features, live_flights, model_loader, notifier, privacy,
                     rag_service, web)
from src.api.config import settings
from src.api.schemas import (FEATURES_SCHEMA, AnomalyRequest, AnomalyResponse, ChatRequest, ChatResponse,
                             DelayRequest, DelayResponse, PassengerProfile)
from src.ingestion.common import get_logger
from src.processing.feature_contract import FEATURE_COLUMNS

log = get_logger("api")

REQUESTS = Counter("sa_api_requests_total", "Requêtes HTTP", ["path", "method", "status"])
LATENCY = Histogram("sa_api_request_seconds", "Durée des requêtes", ["path"],
                    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60))
PREDICTIONS = Counter("sa_predictions_total", "Prédictions", ["model", "outcome"])
DELAY_PROBA = Histogram("sa_delay_probability", "Probabilité de retard prédite", buckets=[i / 10 for i in range(11)])
MODEL_VERSION = Gauge("sa_model_version", "Version du modèle chargé", ["model", "stage"])
CHAT_MODEL = Counter("sa_chat_responses_total", "Réponses du chatbot", ["model"])


def index_knowledge() -> None:
    try:
        from src.rag.indexer import main as index_main

        index_main([])
    except Exception as e:  # noqa: BLE001 - le chatbot fonctionne avec l'index existant
        log.warning("rag_index_failed", detail=str(e)[:200])


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        db.init_schema()
        notifier.ensure_schema()
        auth.ensure_schema()
        live_flights.ensure_schema()
        privacy.ensure_schema()
    except Exception as e:  # noqa: BLE001 - l'API démarre même si PostgreSQL est momentanément indisponible
        log.warning("db_init_failed", detail=str(e)[:200])
    if settings.index_on_startup:   # base de connaissances de l'image -> pgvector (idempotent, en arrière-plan)
        threading.Thread(target=index_knowledge, daemon=True).start()
    web.board.start(predict_route, settings.dashboard_refresh_s)   # prédictions des routes du tableau de bord
    notifier.notifier.start(predict_route, settings.notify_interval_s, settings.notify_horizon_h)   # risque -> clients
    live_flights.live.start(settings.live_interval_min, on_success=lambda: web.board.refresh(predict_route))
    yield


app = FastAPI(title="Smart Aviation API", version="1.0.0", lifespan=lifespan,
              description="Prédiction de retards, détection d'anomalies et assistant RAG.")
app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET", "POST", "PUT", "DELETE"],
                   allow_headers=["*"])
app.include_router(web.router)
app.include_router(auth.router)
app.include_router(analytics.router)
app.include_router(privacy.router)


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    path = route.path if route else "unmatched"
    LATENCY.labels(path).observe(time.perf_counter() - t0)
    REQUESTS.labels(path, request.method, str(response.status_code)).inc()
    return response


def get_model(registry: model_loader.RegistryModel) -> model_loader.Loaded:
    try:
        m = registry.get()
    except model_loader.ModelUnavailable as e:
        raise HTTPException(503, f"modèle indisponible : {e}") from e
    MODEL_VERSION.labels(m.name, m.stage).set(float(m.version))
    return m


# ---------------------------------------------------------------- retard
def confidence(probability: float, threshold: float) -> str:
    gap = abs(probability - threshold)
    return "high" if gap >= 0.25 else ("medium" if gap >= 0.10 else "low")


def log_prediction(ff: features.FlightFeatures, proba: float, is_delayed: int, version: str) -> None:
    cols = ["flight_iata", "flight_date", "dep_iata", "arr_iata", "sched_dep_utc", *FEATURE_COLUMNS,
            "probability", "is_delayed", "model_version", "source"]
    s = ff.schedule
    values = [s.flight_iata, s.sched_dep_utc.date(), s.dep_iata, s.arr_iata, s.sched_dep_utc.replace(tzinfo=None),
              *[ff.row.get(c) for c in FEATURE_COLUMNS], proba, is_delayed, version, s.source]
    try:
        with db.cursor() as cur:
            cur.execute(f"INSERT INTO predictions ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",  # nosec B608
                        values)
    except Exception as e:  # noqa: BLE001 - la prédiction est rendue même si le journal échoue
        log.warning("prediction_log_failed", detail=str(e)[:200])


def predict_delay(req: DelayRequest, with_explanation: bool = False) -> dict:
    t0 = time.perf_counter()
    clf = get_model(model_loader.classifier)
    try:
        ff = features.build(req, db.cursor)
    except features.FlightNotFound as e:
        raise HTTPException(404, str(e)) from e
    X = FEATURES_SCHEMA.validate(ff.frame())
    proba = float(clf.model.predict_proba(X)[:, 1][0])
    threshold = float(clf.tags.get("decision_threshold", 0.5))
    is_delayed = int(proba >= threshold)
    try:
        minutes = max(0, round(float(get_model(model_loader.regressor).model.predict(X)[0])))
    except HTTPException:
        minutes = 0
    log_prediction(ff, proba, is_delayed, clf.version)
    PREDICTIONS.labels("delay", "delayed" if is_delayed else "on_time").inc()
    DELAY_PROBA.observe(proba)
    s = ff.schedule
    explanation = None
    if with_explanation:
        try:
            explanation = explain.explain(clf.model, X)
        except Exception as e:  # noqa: BLE001 - la prédiction reste valable sans explication
            log.warning("explain_failed", detail=str(e)[:200])
    return {"flight": s.flight_iata, "dep_iata": s.dep_iata, "arr_iata": s.arr_iata, "sched_dep_utc": s.sched_dep_utc,
            "is_delayed": is_delayed, "probability": round(proba, 4), "decision_threshold": round(threshold, 4),
            "delay_minutes_predicted": minutes if is_delayed else 0, "delay_minutes_if_delayed": minutes,
            "confidence": confidence(proba, threshold), "model_version": clf.version, "model_stage": clf.stage,
            "schedule_source": s.source, "weather_available": ff.weather_available, "missing_features": ff.missing,
            "inference_ms": round((time.perf_counter() - t0) * 1000, 1), "explanation": explanation}


@app.post("/predict/delay", response_model=DelayResponse)
def predict_delay_endpoint(req: DelayRequest,
                           explain_prediction: bool = Query(False, alias="explain",
                                                            description="ajouter l'effet de chaque variable")):
    return predict_delay(req, with_explanation=explain_prediction)


def predict_route(flight: str, dep: str, arr: str, sched_dep_utc) -> dict:
    """Prédiction d'une liaison du programme (carte du tableau de bord)."""
    return predict_delay(DelayRequest(flight_iata=flight, dep_iata=dep, arr_iata=arr, sched_dep_utc=sched_dep_utc))


# ---------------------------------------------------------------- notifications de risque de retard
@app.get("/passengers/{passager_id}/notifications")
def passenger_notifications(passager_id: int, limit: int = Query(20, ge=1, le=100),
                            user: dict | None = Depends(auth.optional_user)):
    owner_or_anonymous(passager_id, user)
    try:
        items = notifier.for_passenger(passager_id, limit)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"notifications indisponibles : {str(e)[:150]}") from e
    return {"passager_id": passager_id, "unread": sum(not n["read"] for n in items), "notifications": items}


@app.post("/passengers/{passager_id}/notifications/read")
def passenger_notifications_read(passager_id: int, user: dict | None = Depends(auth.optional_user)):
    owner_or_anonymous(passager_id, user)
    return {"passager_id": passager_id, "marked_read": notifier.mark_read(passager_id)}


@app.post("/admin/notify-delays", dependencies=[Depends(web.require_admin)])
def admin_notify_delays():
    """Envoie tout de suite les notifications dues (sinon toutes les SA_NOTIFY_INTERVAL_S secondes)."""
    try:
        return notifier.notifier.run(predict_route, settings.notify_horizon_h)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"envoi impossible : {str(e)[:150]}") from e


@app.get("/admin/notify-delays", dependencies=[Depends(web.require_admin)])
def admin_notify_status():
    with db.cursor() as cur:
        cur.execute("""SELECT niveau, count(*), count(DISTINCT passager_id) FROM notifications
                       WHERE type = 'risque_retard' GROUP BY niveau""")
        rows = cur.fetchall()
    return {"last_run": notifier.notifier.last, "interval_s": settings.notify_interval_s,
            "horizon_h": settings.notify_horizon_h,
            "totals": {n: {"notifications": c, "clients": p} for n, c, p in rows}}


# ---------------------------------------------------------------- vols réels (AirLabs)
@app.get("/live/status")
def live_status():
    """Source des vols affichés (réels AirLabs ou programme simulé), dernier relevé, quota. Sans donnée sensible."""
    try:
        return live_flights.status()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"état indisponible : {str(e)[:150]}") from e


@app.post("/admin/live-sync", dependencies=[Depends(web.require_admin)])
def admin_live_sync():
    """Relevé AirLabs immédiat (sinon toutes les SA_LIVE_INTERVAL_MIN minutes) ; consomme 1 appel du quota."""
    try:
        result = live_flights.live.run()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"relevé impossible : {str(e)[:200]}") from e
    web.board.refresh(predict_route)
    return {**result, "status": live_flights.status()}


@app.get("/admin/rgpd", dependencies=[Depends(web.require_admin)])
def admin_rgpd():
    """Registre des demandes RGPD (accès, effacement) et état de la purge Bronze."""
    return {"demandes": privacy.register_rows()}


# ---------------------------------------------------------------- recherche de vols (page d'accueil)
@app.get("/booking/destinations")
def booking_destinations():
    from src.api import booking

    return {"hub": booking.HUB, "destinations": [{"iata": code, "name": name}
                                                 for code, (name, _) in booking.DESTINATIONS.items()]}


@app.get("/booking/offers")
def booking_offers(dest: str = Query(..., pattern=r"^[A-Z]{3}$"), date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                   classe: str = Query("ECONOMY", pattern="^(ECONOMY|BUSINESS)$")):
    """Prochains vols CMN -> dest (3 max) avec prix estimé et risque de retard ; ne réserve rien."""
    from datetime import date as date_cls, datetime, timezone

    from src.api import booking

    if dest not in booking.DESTINATIONS:
        raise HTTPException(404, f"destination non desservie : {dest}")
    day = date_cls.fromisoformat(date) if date else None
    intent = booking.Intent("search", [dest], day, classe)
    try:
        result = booking.search(intent, predict_route, datetime.now(timezone.utc))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"programme des vols indisponible : {str(e)[:150]}") from e
    return {"destination": booking.DESTINATIONS[dest][0], "offers": result.get("offers", []), "synthetic_schedule": True}


# ---------------------------------------------------------------- anomalies
def anomaly_sequence(readings, config: dict) -> tuple[np.ndarray, int, int, list[str]]:
    """Lectures -> séquence (seq_len x capteurs) normalisée ; pas de temps = horodatage ; capteur absent d'un pas =
    valeur précédente ; séquence trop courte complétée au début par la valeur nominale du simulateur (milieu de plage)."""
    order, norm, seq_len = config["sensor_order"], config["normalization"], int(config["seq_len"])
    out_of_range = sorted({f"{r.type}={r.value:g}" for r in readings
                           if not norm[r.type]["min"] <= r.value <= norm[r.type]["max"]})
    steps: dict = {}
    for r in sorted(readings, key=lambda r: r.timestamp):
        steps.setdefault(r.timestamp, {})[r.type] = (r.value - norm[r.type]["min"]) / (
            norm[r.type]["max"] - norm[r.type]["min"])
    rows, last = [], {s: 0.5 for s in order}
    for ts in sorted(steps):
        last = {s: steps[ts].get(s, last[s]) for s in order}
        rows.append([last[s] for s in order])
    rows = rows[-seq_len:]
    padded = seq_len - len(rows)
    seq = np.array([[0.5] * len(order)] * padded + rows, dtype=np.float32)
    return seq, len(rows), padded, out_of_range


@app.post("/predict/anomaly", response_model=AnomalyResponse)
def predict_anomaly(req: AnomalyRequest):
    m = get_model(model_loader.anomaly)
    seq, n_steps, padded, out_of_range = anomaly_sequence(req.sensor_readings, m.extra)
    recon = m.model.predict(seq[None, ...], verbose=0)
    error = float(np.max(np.mean((recon[0] - seq) ** 2, axis=1)))   # max sur les pas de la MSE entre capteurs
    threshold = float(m.extra["threshold"])
    is_anomaly = error > threshold or bool(out_of_range)
    level = "HIGH" if (error > 2 * threshold or out_of_range) else ("MEDIUM" if error > threshold else "NONE")
    PREDICTIONS.labels("anomaly", "anomaly" if is_anomaly else "normal").inc()
    return {"aircraft_id": req.aircraft_id, "is_anomaly": is_anomaly, "reconstruction_error": round(error, 6),
            "threshold": round(threshold, 6), "alert_level": level, "out_of_range": out_of_range,
            "n_steps": n_steps, "padded_steps": padded, "model_version": m.version}


# ---------------------------------------------------------------- chatbot
def has_account(passager_id: int) -> bool:
    with db.cursor() as cur:
        cur.execute("SELECT 1 FROM comptes WHERE passager_id = %s", (passager_id,))
        return cur.fetchone() is not None


def owner_or_anonymous(passager_id: int, user: dict | None) -> None:
    """Les données d'un client inscrit ne sont visibles que par lui (connecté) ; passagers simulés : libre accès."""
    if (user is None or user["id"] != passager_id) and has_account(passager_id):
        raise HTTPException(401 if user is None else 403, "connectez-vous à ce compte client")


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest, user: dict | None = Depends(auth.optional_user)):
    if user is None and req.user_id is None:
        raise HTTPException(401, "connectez-vous pour discuter avec l'assistant")
    if user is None:
        owner_or_anonymous(req.user_id, None)
    user_id = user["id"] if user else req.user_id

    def predict_code(code: str) -> dict:
        p = predict_delay(DelayRequest(flight_iata=code))
        return {**p, "sched_dep_utc": p["sched_dep_utc"].strftime("%Y-%m-%d %H:%M")}

    result = rag_service.answer(user_id, req.message, predict_code, route_predict_fn=predict_route, account=user)
    CHAT_MODEL.labels(result["model"]).inc()
    return result


# ---------------------------------------------------------------- passagers
@app.get("/passengers/{passager_id}", response_model=PassengerProfile)
def passenger(passager_id: int):
    try:
        with db.cursor() as cur:
            cur.execute("SELECT segment, profile FROM passenger_segments WHERE passager_id = %s", (passager_id,))
            seg = cur.fetchone()
            cur.execute("SELECT rank, destination, score FROM passenger_recommendations WHERE passager_id = %s "
                        "ORDER BY rank", (passager_id,))
            recs = [{"rank": r, "destination": d, "score": round(s, 4)} for r, d, s in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "segmentation indisponible (lancer passenger_segmentation puis build_serving)") from e
    if seg is None and not recs:
        raise HTTPException(404, f"passager {passager_id} sans segment")
    return {"passager_id": passager_id, "segment": seg[0] if seg else None, "profile": seg[1] if seg else {},
            "recommendations": recs, "synthetic_data": True}


# ---------------------------------------------------------------- supervision
@app.get("/health")
def health():
    models = {}
    for name, registry in (("delay_classifier", model_loader.classifier), ("delay_regressor", model_loader.regressor),
                           ("sensor_anomaly", model_loader.anomaly)):
        try:
            m = registry.get()
            models[name] = {"version": m.version, "stage": m.stage}
        except model_loader.ModelUnavailable as e:
            models[name] = {"error": str(e)[:200]}
    db_ok = db.ping()
    ok = db_ok and all("version" in m for m in models.values())
    clf = models["delay_classifier"]
    return {"status": "ok" if ok else "degraded", "model_version": clf.get("version"),
            "model_stage": clf.get("stage"), "database": db_ok, "models": models, "llm_model": settings.ollama_model}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
