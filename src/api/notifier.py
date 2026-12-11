"""Notifications de risque de retard envoyées par l'assistant à chaque client (données SIMULÉES, dans l'application).

Toutes les SA_NOTIFY_INTERVAL_S secondes (900 ; 0 = jamais), et à la demande (POST /admin/notify-delays) :
  1. réservations confirmées dont le départ a lieu dans les SA_NOTIFY_HORIZON_H prochaines heures (72)
  2. une prédiction par VOL (et non par réservation) : 150 clients sur 40 vols = 40 appels au modèle
  3. un message par réservation, rédigé selon le niveau de risque (mêmes seuils que la jauge du site) :
     faible < 30 %, modéré < 60 %, élevé >= 60 %
  4. stockage dans la table notifications (type risque_retard), idempotent : clé risque:<réservation>:<niveau>.
     Un client n'est donc prévenu à nouveau que si le niveau de risque de son vol change.
Les messages sont construits sans LLM (jamais d'horaire inventé, envoi de centaines de messages en quelques secondes).
Aucun e-mail ni SMS n'est envoyé : les passagers sont fictifs ; le site affiche les notifications dans l'assistant.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from prometheus_client import Counter

from src.api import db
from src.ingestion.common import get_logger

log = get_logger("notifier")
SENT = Counter("sa_passenger_notifications_total", "Notifications de risque de retard envoyées aux clients", ["niveau"])

DDL = """
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS reservation_id INTEGER;
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS probability DOUBLE PRECISION;
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS niveau VARCHAR(10);
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS lu_at TIMESTAMP;
CREATE INDEX IF NOT EXISTS idx_notifications_passager ON notifications (passager_id, created_at DESC);
"""

PENDING_SQL = """
SELECT r.id, r.passager_id, p.prenom, p.nom, v.id, v.numero_vol, v.aeroport_dep, v.aeroport_arr, v.heure_dep
FROM reservations r JOIN vols v ON v.id = r.vol_id JOIN passagers p ON p.id = r.passager_id
LEFT JOIN comptes c ON c.passager_id = p.id   -- un client inscrit peut refuser ces notifications (Mon espace)
WHERE r.statut = 'CONFIRMED' AND v.statut <> 'CANCELLED' AND v.heure_dep > %s AND v.heure_dep <= %s
  AND COALESCE((c.preferences->>'notifications')::boolean, TRUE)
"""
PENDING_ORDER = " ORDER BY v.heure_dep"

INSERT_SQL = """
INSERT INTO notifications (vol_id, passager_id, reservation_id, message, type, probability, niveau, envoye, envoye_at,
                           idempotency_key)
VALUES (%s, %s, %s, %s, 'risque_retard', %s, %s, TRUE, %s, %s)
ON CONFLICT (idempotency_key) DO NOTHING
"""

LEVEL_LABEL = {"faible": "faible", "modere": "modéré", "eleve": "élevé"}


def ensure_schema() -> None:
    with db.cursor() as cur:
        cur.execute(DDL)


def risk_level(probability: float) -> str:
    """Mêmes seuils que la jauge de la fiche vol."""
    if probability < 0.3:
        return "faible"
    if probability < 0.6:
        return "modere"
    return "eleve"


def display_name(prenom: str | None, nom: str | None) -> str:
    """« Alice » ; les passagers simulés (nom SIM-…) restent anonymes."""
    if prenom and nom and not nom.startswith("SIM-") and prenom != "Passager":
        return prenom
    return "cher passager"


def compose(name: str, flight: str, destination: str, departure_local: str, prediction: dict) -> str:
    """Texte de la notification (pur, testé)."""
    p = prediction["probability"]
    level = risk_level(p)
    head = f"Bonjour {name}, voici le point sur votre vol **{flight}** Casablanca → {destination} du {departure_local} : "
    if level == "eleve":
        minutes = prediction.get("delay_minutes_predicted") or prediction.get("delay_minutes_if_delayed")
        body = (f"⚠️ **risque de retard élevé ({p:.0%})**"
                + (f", retard estimé d'environ {minutes} min" if minutes else "")
                + ". Prévoyez de la marge pour vos correspondances et vos rendez-vous à l'arrivée.")
    elif level == "modere":
        verdict = "le modèle prévoit un retard probable" if prediction.get("is_delayed") else "un retard reste possible"
        body = f"🟠 **risque de retard modéré ({p:.0%})** : {verdict}. Nous vous préviendrons si la situation évolue."
    else:
        body = f"✅ **risque de retard faible ({p:.0%})** : votre vol devrait partir à l'heure. Bon voyage !"
    return (head + body + " Estimation statistique, pas un statut officiel : vérifiez auprès de la compagnie le jour "
            "du départ.")


def run_once(predict_fn, horizon_h: int, now_utc: datetime | None = None, reservation_id: int | None = None) -> dict:
    """Envoie les notifications dues ; retourne un bilan (réservations, vols, notifications créées par niveau).

    reservation_id : ne traite que cette réservation (notification envoyée dès la confirmation d'un billet).
    """
    from src.api.booking import DESTINATIONS, local

    now_utc = now_utc or datetime.now(timezone.utc)
    start = now_utc.replace(tzinfo=None)
    with db.cursor() as cur:
        if reservation_id is None:
            cur.execute(PENDING_SQL + PENDING_ORDER, (start, start + timedelta(hours=horizon_h)))
        else:
            cur.execute(PENDING_SQL + " AND r.id = %s" + PENDING_ORDER,
                        (start, start + timedelta(hours=horizon_h), reservation_id))
        rows = cur.fetchall()
    predictions: dict[int, dict | None] = {}
    for _, _, _, _, vol_id, flight, dep, arr, dep_time in rows:
        if vol_id not in predictions:
            try:
                predictions[vol_id] = predict_fn(flight, dep, arr, dep_time.replace(tzinfo=timezone.utc))
            except Exception as e:  # noqa: BLE001 - un vol sans prédiction ne bloque pas les autres
                log.warning("notify_predict_failed", flight=flight, detail=str(e)[:150])
                predictions[vol_id] = None
    created = {"faible": 0, "modere": 0, "eleve": 0}
    with db.cursor() as cur:
        for rid, pid, prenom, nom, vol_id, flight, _, arr, dep_time in rows:
            pred = predictions[vol_id]
            if pred is None:
                continue
            level = risk_level(pred["probability"])
            text = compose(display_name(prenom, nom), flight, DESTINATIONS.get(arr, (arr,))[0], local(dep_time), pred)
            cur.execute(INSERT_SQL, (flight, pid, rid, text, round(pred["probability"], 4), level, start,
                                     f"risque:{rid}:{level}"))
            if cur.rowcount:
                created[level] += 1
                SENT.labels(level).inc()
    summary = {"reservations": len(rows), "flights": len(predictions),
               "flights_without_prediction": sum(v is None for v in predictions.values()),
               "created": sum(created.values()), "created_by_level": created, "horizon_h": horizon_h,
               "ran_at": now_utc.isoformat()}
    log.info("notifications_sent", **{k: v for k, v in summary.items() if k != "created_by_level"})
    return summary


def for_passenger(passager_id: int, limit: int = 20) -> list[dict]:
    with db.cursor() as cur:
        cur.execute("""SELECT id, vol_id, message, probability, niveau, created_at, lu_at FROM notifications
                       WHERE passager_id = %s AND type = 'risque_retard' ORDER BY created_at DESC, id DESC LIMIT %s""",
                    (passager_id, limit))
        return [{"id": i, "flight": f, "message": m, "probability": p, "niveau": n,
                 "created_at": c.replace(tzinfo=timezone.utc).isoformat(), "read": lu is not None}
                for i, f, m, p, n, c, lu in cur.fetchall()]


def mark_read(passager_id: int) -> int:
    with db.cursor() as cur:
        cur.execute("""UPDATE notifications SET lu_at = timezone('UTC', now())
                       WHERE passager_id = %s AND type = 'risque_retard' AND lu_at IS NULL""", (passager_id,))
        return cur.rowcount


def notify_booking(reservation_id: int, predict_fn, horizon_h: int) -> dict | None:
    """Notification immédiate d'une nouvelle réservation (si le départ est dans l'horizon) ; jamais bloquant."""
    try:
        return run_once(predict_fn, horizon_h, reservation_id=reservation_id)
    except Exception as e:  # noqa: BLE001 - la réservation reste confirmée ; le cycle périodique rattrapera
        log.warning("notify_booking_failed", reservation_id=reservation_id, detail=str(e)[:150])
        return None


class Notifier:
    """Envoi périodique en arrière-plan (fil démon), comme les prédictions du tableau de bord."""

    def __init__(self):
        self.lock = threading.Lock()
        self.last: dict | None = None
        self._thread: threading.Thread | None = None

    def run(self, predict_fn, horizon_h: int) -> dict:
        with self.lock:   # jamais deux envois en même temps (fil + bouton de la page Supervision)
            self.last = run_once(predict_fn, horizon_h)
            return self.last

    def start(self, predict_fn, every_s: int, horizon_h: int) -> None:
        if every_s <= 0 or self._thread is not None:
            return

        def loop():
            time.sleep(30)   # laisse d'abord le tableau de bord calculer ses prédictions
            while True:
                try:
                    self.run(predict_fn, horizon_h)
                except Exception as e:  # noqa: BLE001 - on réessaie au prochain cycle
                    log.warning("notify_failed", detail=str(e)[:200])
                time.sleep(every_s)

        self._thread = threading.Thread(target=loop, name="notifier", daemon=True)
        self._thread.start()


notifier = Notifier()
