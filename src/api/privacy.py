"""RGPD : droits des personnes sur le site (« Mon espace ») et registre des demandes.

- GET  /me/data-export : droit d'accès et de portabilité (art. 15 et 20) — toutes les données liées au compte,
  au format JSON, en téléchargement ;
- POST /me/delete      : droit à l'effacement (art. 17) — mot de passe + confirmation « SUPPRIMER ».
  Dans PostgreSQL, en une transaction :
    * supprimés : sessions, compte (empreinte du mot de passe, préférences), conversations avec l'assistant,
      notifications, segment et recommandations ;
    * annulées : les réservations à venir ;
    * pseudonymisée : la fiche passager (nom, prénom, e-mail, téléphone effacés). Les réservations passées restent
      rattachées à un identifiant sans identité, pour la comptabilité et les statistiques (art. 17.3, obligation
      légale de conservation des pièces comptables).
  La mise à jour part dans Kafka par Debezium : Silver reçoit la fiche effacée. Le job Spark
  src/governance/rgpd_purge.py supprime ensuite les anciens événements CDC de cette personne dans Bronze
  (Delta DELETE + VACUUM) et note la date dans le registre ;
- GET  /admin/rgpd     : registre des demandes (jeton admin).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from src.api import auth, db
from src.ingestion.common import get_logger

log = get_logger("privacy")
router = APIRouter()

ERASED = "Effacé"
DDL = """
CREATE TABLE IF NOT EXISTS rgpd_demandes (
    id              SERIAL PRIMARY KEY,
    passager_id     INTEGER NOT NULL,
    type            VARCHAR(20) NOT NULL CHECK (type IN ('acces', 'effacement')),
    demandee_at     TIMESTAMP NOT NULL DEFAULT timezone('UTC', now()),
    base_traitee_at TIMESTAMP,
    bronze_purge_at TIMESTAMP,
    detail          JSONB
);
CREATE INDEX IF NOT EXISTS idx_rgpd_attente ON rgpd_demandes (type) WHERE bronze_purge_at IS NULL;
COMMENT ON TABLE rgpd_demandes IS 'Registre des demandes RGPD (accès, effacement) et de leur traitement';
"""


def ensure_schema() -> None:
    with db.cursor() as cur:
        cur.execute(DDL)


def _iso(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).isoformat()
    return value


def _rows(cur, sql: str, params) -> list[dict]:
    cur.execute(sql, params)
    names = [c.name for c in cur.description]
    return [{k: _iso(v) for k, v in zip(names, r)} for r in cur.fetchall()]


def collect(pid: int) -> dict:
    """Toutes les données personnelles rattachées à un passager (hors empreinte du mot de passe)."""
    with db.cursor() as cur:
        profil = _rows(cur, "SELECT id, prenom, nom, email, telephone, created_at FROM passagers WHERE id = %s", (pid,))
        compte = _rows(cur, "SELECT preferences, created_at, last_login_at FROM comptes WHERE passager_id = %s", (pid,))
        data = {
            "profil": profil[0] if profil else None,
            "compte": compte[0] if compte else None,
            "reservations": _rows(
                cur, """
                SELECT r.id, 'SA-' || lpad(r.id::text, 6, '0') AS reference, r.classe, r.siege, r.statut, r.prix,
                       r.created_at, v.numero_vol, v.compagnie, v.aeroport_dep, v.aeroport_arr, v.heure_dep
                FROM reservations r JOIN vols v ON v.id = r.vol_id WHERE r.passager_id = %s ORDER BY r.created_at""",
                (pid,)),
            "notifications": _rows(cur, """SELECT created_at, type, niveau, probability, message, lu_at
                                           FROM notifications WHERE passager_id = %s ORDER BY created_at""", (pid,)),
            "conversations": _rows(cur, """SELECT created_at, role, content FROM conversations WHERE user_id = %s
                                           ORDER BY created_at, id""", (pid,)),
            "sessions_actives": _rows(cur, """SELECT created_at, expires_at, user_agent FROM sessions
                                              WHERE passager_id = %s AND expires_at > timezone('UTC', now())""", (pid,)),
            "segment": _rows(cur, "SELECT segment, profile, updated_at FROM passenger_segments WHERE passager_id = %s",
                             (pid,)),
            "recommandations": _rows(cur, """SELECT rank, destination, score FROM passenger_recommendations
                                             WHERE passager_id = %s ORDER BY rank""", (pid,)),
        }
    return data


@router.get("/me/data-export")
def data_export(user: dict = Depends(auth.require_user)):
    pid = user["id"]
    body = {
        "export": "Smart Aviation : vos données personnelles (RGPD art. 15 et 20)",
        "genere_le": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "responsable": "Projet Smart Aviation (EMSI) — démonstration pédagogique",
        "finalites": ["gestion du compte et des réservations", "alertes de risque de retard",
                      "assistant de réservation", "segmentation pour les recommandations de destinations"],
        "donnees": collect(pid),
    }
    with db.cursor() as cur:
        cur.execute("""INSERT INTO rgpd_demandes (passager_id, type, base_traitee_at, bronze_purge_at)
                       VALUES (%s, 'acces', timezone('UTC', now()), timezone('UTC', now()))""", (pid,))
    log.info("rgpd_export", passager_id=pid)
    return Response(json.dumps(body, ensure_ascii=False, indent=2, default=str), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="smart-aviation-mes-donnees-{pid}.json"'})


class DeleteRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    confirmation: str = Field(max_length=20)


def erase(pid: int) -> dict:
    """Effacement dans PostgreSQL (une transaction) ; renvoie le décompte par catégorie."""
    done = {}
    with db.cursor() as cur:
        for key, sql in [
            ("sessions", "DELETE FROM sessions WHERE passager_id = %s"),
            ("conversations", "DELETE FROM conversations WHERE user_id = %s"),
            ("notifications", "DELETE FROM notifications WHERE passager_id = %s"),
            ("recommandations", "DELETE FROM passenger_recommendations WHERE passager_id = %s"),
            ("segment", "DELETE FROM passenger_segments WHERE passager_id = %s"),
            ("compte", "DELETE FROM comptes WHERE passager_id = %s"),
            ("reservations_annulees", """UPDATE reservations r SET statut = 'CANCELLED' FROM vols v
                                          WHERE r.passager_id = %s AND r.statut = 'CONFIRMED' AND v.id = r.vol_id
                                            AND v.heure_dep > timezone('UTC', now())"""),
            ("fiche_pseudonymisee", f"""UPDATE passagers SET nom = '{ERASED}', prenom = '{ERASED}', email = NULL,
                                         telephone = NULL WHERE id = %s"""),  # nosec B608 - constante
        ]:
            cur.execute(sql, (pid,))
            done[key] = cur.rowcount
        cur.execute("""INSERT INTO rgpd_demandes (passager_id, type, base_traitee_at, detail)
                       VALUES (%s, 'effacement', timezone('UTC', now()), %s::jsonb) RETURNING id""",
                    (pid, json.dumps(done)))
        done["demande"] = cur.fetchone()[0]
    return done


@router.post("/me/delete")
def delete_account(req: DeleteRequest, request: Request, response: Response, user: dict = Depends(auth.require_user)):
    if req.confirmation.strip().upper() != "SUPPRIMER":
        raise HTTPException(422, "tapez SUPPRIMER pour confirmer")
    with db.cursor() as cur:
        cur.execute("SELECT password_hash FROM comptes WHERE passager_id = %s", (user["id"],))
        row = cur.fetchone()
    if not row or not auth.verify_password(req.password, row[0]):
        raise HTTPException(401, "mot de passe incorrect")
    done = erase(user["id"])
    response.delete_cookie(auth.COOKIE, path="/")
    log.info("rgpd_erasure", passager_id=user["id"], demande=done["demande"])
    return {"deleted": True, "detail": done,
            "message": "Compte supprimé. Vos données d'identité sont effacées de la base ; les copies techniques "
                       "(journal Bronze du lakehouse) sont purgées au prochain passage du job RGPD (quotidien)."}


def register_rows(limit: int = 200) -> list[dict]:
    with db.cursor() as cur:
        return _rows(cur, """SELECT id, passager_id, type, demandee_at, base_traitee_at, bronze_purge_at, detail
                             FROM rgpd_demandes ORDER BY id DESC LIMIT %s""", (limit,))
