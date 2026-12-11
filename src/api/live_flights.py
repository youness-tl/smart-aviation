"""Vols RÉELS au départ de Casablanca : synchronisation AirLabs (/schedules) -> table vols.

- un appel par cycle (départs de CMN), toutes les SA_LIVE_INTERVAL_MIN minutes (60 ; 0 = jamais) :
  24 appels par jour, environ 720 par mois, sous le quota gratuit (compteur partagé avec le producteur Kafka et la
  recherche d'un vol inconnu : data/raw/airlabs/quota.json, arrêt à 900 appels)
- les vols en partage de code (cs_flight_iata renseigné : même avion vendu sous un autre numéro) sont écartés
- écriture dans vols (source = 'airlabs') : statut réel, retard annoncé, heures estimées et réelles. Debezium capte
  ces changements comme ceux du programme simulé (Kafka, topic CDC)
- la vue vols_visibles masque les vols SIMULÉS sur la période couverte par le dernier relevé réel (s'il date de moins
  de SA_LIVE_STALE_H heures) : vrais vols d'abord, programme simulé en secours au-delà (jours suivants), ou partout
  si la clé manque, si le quota est épuisé ou si AirLabs ne répond pas
La clé d'API n'est jamais journalisée ni archivée.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from src.api import db
from src.api.config import settings
from src.ingestion.common import get_logger

log = get_logger("live_flights")

API_URL = "https://airlabs.co/api/v9/schedules"
HUB = "CMN"

DDL = """
ALTER TABLE vols ADD COLUMN IF NOT EXISTS source VARCHAR(12) NOT NULL DEFAULT 'simulation';
ALTER TABLE vols ADD COLUMN IF NOT EXISTS heure_dep_estimee TIMESTAMP;
ALTER TABLE vols ADD COLUMN IF NOT EXISTS heure_dep_reelle TIMESTAMP;
ALTER TABLE vols ADD COLUMN IF NOT EXISTS heure_arr_estimee TIMESTAMP;
CREATE TABLE IF NOT EXISTS live_sync (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    last_try_at TIMESTAMP, last_ok_at TIMESTAMP, window_start TIMESTAMP, window_end TIMESTAMP,
    flights INTEGER, last_error TEXT
);
INSERT INTO live_sync (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
CREATE OR REPLACE VIEW vols_visibles AS
SELECT v.* FROM vols v CROSS JOIN live_sync s
WHERE v.source <> 'simulation'
   OR s.last_ok_at IS NULL
   OR s.last_ok_at < timezone('UTC', now()) - make_interval(hours => {stale_h})
   OR v.heure_dep < s.window_start OR v.heure_dep > s.window_end;
"""

UPSERT_SQL = """
INSERT INTO vols (numero_vol, compagnie, aeroport_dep, aeroport_arr, heure_dep, heure_arr, statut, retard_minutes,
                  source, heure_dep_estimee, heure_dep_reelle, heure_arr_estimee, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'airlabs', %s, %s, %s, timezone('UTC', now()))
ON CONFLICT (numero_vol, heure_dep) DO UPDATE SET
    compagnie = EXCLUDED.compagnie, aeroport_arr = EXCLUDED.aeroport_arr, heure_arr = EXCLUDED.heure_arr,
    statut = EXCLUDED.statut, retard_minutes = EXCLUDED.retard_minutes, source = 'airlabs',
    heure_dep_estimee = EXCLUDED.heure_dep_estimee, heure_dep_reelle = EXCLUDED.heure_dep_reelle,
    heure_arr_estimee = EXCLUDED.heure_arr_estimee, updated_at = EXCLUDED.updated_at
"""

AIRLINES = {   # compagnies qui desservent Casablanca ; à défaut, le code IATA
    "AT": "Royal Air Maroc", "3O": "Air Arabia Maroc", "AF": "Air France", "TO": "Transavia France",
    "HV": "Transavia", "IB": "Iberia", "UX": "Air Europa", "VY": "Vueling", "FR": "Ryanair", "U2": "easyJet",
    "W6": "Wizz Air", "TK": "Turkish Airlines", "PC": "Pegasus", "QR": "Qatar Airways", "EK": "Emirates",
    "EY": "Etihad Airways", "SV": "Saudia", "MS": "EgyptAir", "TU": "Tunisair", "AH": "Air Algérie",
    "LH": "Lufthansa", "LX": "Swiss", "SN": "Brussels Airlines", "KL": "KLM", "TP": "TAP Air Portugal",
    "AZ": "ITA Airways", "BA": "British Airways", "DL": "Delta", "UA": "United", "AC": "Air Canada",
    "ET": "Ethiopian Airlines", "KQ": "Kenya Airways", "HF": "Air Côte d'Ivoire", "SS": "Corsair",
    "BJ": "Nouvelair", "XY": "flynas", "J2": "Azerbaijan Airlines", "RJ": "Royal Jordanian",
}

STALE_H = settings.live_stale_h


def parse_time(value: str | None) -> datetime | None:
    """« 2026-12-11 13:55 » (UTC, AirLabs) -> datetime naïf en UTC, comme la colonne heure_dep."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def status_of(rec: dict) -> str:
    """Statut AirLabs -> statut de la table vols (mêmes valeurs que le programme simulé, plus ACTIVE et LANDED)."""
    s = (rec.get("status") or "").lower()
    if s == "cancelled":
        return "CANCELLED"
    if s == "active":
        return "ACTIVE"
    if s == "landed":
        return "LANDED"
    return "DELAYED" if (rec.get("dep_delayed") or 0) >= 15 else "ON_TIME"


def to_rows(records: list[dict], hub: str = HUB) -> list[tuple]:
    """Réponse /schedules -> lignes pour UPSERT_SQL (pure, testée). Écarte partages de code et lignes incomplètes."""
    rows, seen = [], set()
    for r in records:
        flight, dep = r.get("flight_iata"), parse_time(r.get("dep_time_utc"))
        if r.get("cs_flight_iata") or not flight or not r.get("arr_iata") or dep is None:
            continue
        if (r.get("dep_iata") or hub) != hub or (flight, dep) in seen:
            continue
        seen.add((flight, dep))
        arr = parse_time(r.get("arr_time_utc")) or dep + timedelta(minutes=int(r.get("duration") or 120))
        airline = r.get("airline_iata") or flight[:2]
        rows.append((flight, AIRLINES.get(airline, airline), hub, r["arr_iata"], dep, arr, status_of(r),
                     int(r.get("dep_delayed") or 0), parse_time(r.get("dep_estimated_utc")),
                     parse_time(r.get("dep_actual_utc")), parse_time(r.get("arr_estimated_utc"))))
    return rows


def ensure_schema() -> None:
    with db.cursor() as cur:
        cur.execute(DDL.format(stale_h=int(STALE_H)))


def key_configured(key: str | None = None) -> bool:
    key = (settings.airlabs_key if key is None else key or "").strip()
    return bool(key) and not key.startswith("your_")


def status() -> dict:
    """État de la synchronisation, pour le site (aucune donnée sensible)."""
    from src.ingestion.airlabs_producer import ARCHIVE_DIR, MONTHLY_LIMIT, Quota

    with db.cursor() as cur:
        cur.execute("""SELECT last_try_at, last_ok_at, window_start, window_end, flights, last_error,
                              last_ok_at >= timezone('UTC', now()) - make_interval(hours => %s)
                       FROM live_sync WHERE id = 1""", (int(STALE_H),))
        row = cur.fetchone() or (None,) * 7
    iso = (lambda d: d.replace(tzinfo=timezone.utc).isoformat() if d else None)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    return {"configured": key_configured(), "active": bool(row[6]), "source": "airlabs" if row[6] else "simulation",
            "last_try_at": iso(row[0]), "last_ok_at": iso(row[1]), "window_start": iso(row[2]),
            "window_end": iso(row[3]), "flights": row[4], "last_error": row[5],
            "interval_min": settings.live_interval_min,
            "quota": {"used": Quota(ARCHIVE_DIR / "quota.json")._read(month), "limit": MONTHLY_LIMIT, "month": month}}


def sync_once() -> dict:
    """Un relevé AirLabs : appel, écriture des vols, fenêtre couverte. Lève une exception en cas d'échec."""
    from src.ingestion.airlabs_producer import ARCHIVE_DIR, Quota

    if not key_configured():
        raise RuntimeError("clé AirLabs absente (AIRLABS_API_KEY dans .env)")
    with db.cursor() as cur:
        cur.execute("UPDATE live_sync SET last_try_at = timezone('UTC', now()) WHERE id = 1")
    try:
        Quota(ARCHIVE_DIR / "quota.json").consume()
        resp = requests.get(API_URL, params={"api_key": settings.airlabs_key.strip(), "dep_iata": HUB}, timeout=30)
        if resp.status_code != 200:   # jamais l'URL complète dans le message : elle contient la clé
            raise RuntimeError(f"AirLabs a répondu HTTP {resp.status_code}")
        body = resp.json()
        if "error" in body:
            raise RuntimeError(f"AirLabs : {body['error'].get('message') or body['error'].get('code')}")
        rows = to_rows(body.get("response") or [])
        if not rows:
            raise RuntimeError("AirLabs n'a renvoyé aucun départ de Casablanca")
    except requests.RequestException as e:
        error = f"AirLabs injoignable ({type(e).__name__})"
        _record_error(error)
        raise RuntimeError(error) from None
    except Exception as e:
        _record_error(str(e)[:200])
        raise
    with db.cursor() as cur:
        cur.executemany(UPSERT_SQL, rows)
        start, end = min(r[4] for r in rows), max(r[4] for r in rows)
        cur.execute("""UPDATE live_sync SET last_ok_at = timezone('UTC', now()), window_start = %s, window_end = %s,
                              flights = %s, last_error = NULL WHERE id = 1""", (start, end, len(rows)))
    summary = {"flights": len(rows), "window_start": start.isoformat(), "window_end": end.isoformat(),
               "delayed": sum(r[6] == "DELAYED" or r[7] >= 15 for r in rows),
               "cancelled": sum(r[6] == "CANCELLED" for r in rows)}
    log.info("live_flights_synced", **summary)
    return summary


def _record_error(message: str) -> None:
    try:
        with db.cursor() as cur:
            cur.execute("UPDATE live_sync SET last_error = %s WHERE id = 1", (message,))
    except Exception:  # noqa: BLE001 - l'erreur d'origine reste celle qui compte
        pass
    log.warning("live_flights_failed", detail=message)


class LiveSync:
    """Relevé périodique en arrière-plan. Au démarrage, ne rappelle pas AirLabs si le dernier relevé est récent
    (un redémarrage de l'API ne consomme pas de quota)."""

    def __init__(self):
        self.lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def run(self) -> dict:
        with self.lock:
            return sync_once()

    def due(self, every_s: int) -> float:
        """Secondes avant le prochain relevé (0 = tout de suite)."""
        with db.cursor() as cur:
            cur.execute("SELECT last_try_at FROM live_sync WHERE id = 1")
            row = cur.fetchone()
        if not row or row[0] is None:
            return 0
        elapsed = (datetime.now(timezone.utc).replace(tzinfo=None) - row[0]).total_seconds()
        return max(0.0, every_s - elapsed)

    def start(self, every_min: int, on_success=None) -> None:
        if every_min <= 0 or self._thread is not None or not key_configured():
            return
        every_s = every_min * 60

        def loop():
            time.sleep(20)   # laisse l'API démarrer
            while True:
                try:
                    wait = self.due(every_s)
                    if wait > 0:
                        time.sleep(min(wait, every_s))
                        continue
                    self.run()
                    if on_success:
                        on_success()   # tableau de bord recalculé avec les vrais vols
                except Exception as e:  # noqa: BLE001 - le programme simulé reste affiché ; nouvel essai plus tard
                    log.warning("live_flights_cycle_failed", detail=str(e)[:200])
                time.sleep(every_s)

        self._thread = threading.Thread(target=loop, name="live-flights", daemon=True)
        self._thread.start()


live = LiveSync()
