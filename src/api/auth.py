"""Comptes clients du site : inscription, connexion, session, espace personnel (« Mon espace »).

Sécurité
- mot de passe : scrypt (bibliothèque standard, n=2^14, r=8, p=1, sel aléatoire de 16 octets), comparaison à temps
  constant ; jamais stocké ni journalisé en clair ; 8 caractères minimum
- session : jeton aléatoire de 256 bits dans un cookie HttpOnly, SameSite=Lax (Secure si SA_COOKIE_SECURE=true,
  derrière HTTPS) ; la base ne garde que son empreinte SHA-256 ; expiration après SA_SESSION_DAYS jours (7)
- connexion : message identique si l'e-mail ou le mot de passe est faux ; 5 échecs -> blocage de 5 minutes par e-mail
- tables comptes et sessions séparées de passagers : Debezium ne capte que reservations, vols et passagers, les
  empreintes de mot de passe ne partent donc jamais dans Kafka
- un e-mail déjà connu (passager simulé ou compte existant) ne peut pas être « réclamé » : pas de vérification
  d'e-mail dans ce projet de démonstration, on refuse plutôt que de donner accès à l'historique d'un autre

Préférences enregistrées (utilisées par l'assistant pour réserver) : classe, siège (fenêtre / couloir), repas,
notifications de risque de retard.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.api import db
from src.ingestion.common import get_logger

log = get_logger("auth")
router = APIRouter()

COOKIE = "sa_session"
SESSION_DAYS = int(os.environ.get("SA_SESSION_DAYS", "7"))
COOKIE_SECURE = os.environ.get("SA_COOKIE_SECURE", "false").lower() == "true"
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
MAX_FAILS, LOCK_S = 5, 300
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")

DEFAULT_PREFS = {"classe": "ECONOMY", "siege": "indifferent", "repas": "standard", "notifications": True}
CHOICES = {"classe": {"ECONOMY", "BUSINESS"}, "siege": {"fenetre", "couloir", "indifferent"},
           "repas": {"standard", "vegetarien", "halal", "sans_gluten", "enfant"}}

DDL = """
CREATE TABLE IF NOT EXISTS comptes (
    passager_id   INTEGER PRIMARY KEY REFERENCES passagers(id),
    password_hash TEXT NOT NULL,
    preferences   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMP NOT NULL DEFAULT timezone('UTC', now()),
    last_login_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   CHAR(64) PRIMARY KEY,
    passager_id  INTEGER NOT NULL REFERENCES passagers(id),
    created_at   TIMESTAMP NOT NULL DEFAULT timezone('UTC', now()),
    expires_at   TIMESTAMP NOT NULL,
    user_agent   VARCHAR(200)
);
CREATE INDEX IF NOT EXISTS idx_sessions_passager ON sessions (passager_id);
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS meta JSONB;
"""


def ensure_schema() -> None:
    with db.cursor() as cur:
        cur.execute(DDL)


# ---------------------------------------------------------------- mots de passe (purs, testés)
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return "scrypt${n}${r}${p}${salt}${digest}".format(**SCRYPT, salt=base64.b64encode(salt).decode(),
                                                       digest=base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected))
        return hmac.compare_digest(got, expected)
    except (ValueError, TypeError):
        return False


def password_problem(password: str, email: str = "") -> str | None:
    """None si le mot de passe est acceptable, sinon la raison (affichée telle quelle)."""
    if len(password) < 8:
        return "le mot de passe doit contenir au moins 8 caractères"
    if len(password) > 128:
        return "le mot de passe est trop long (128 caractères maximum)"
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        return "le mot de passe doit contenir au moins une lettre et un chiffre"
    if email and password.lower() == email.lower():
        return "le mot de passe ne doit pas être votre e-mail"
    return None


def clean_preferences(raw: dict | None) -> dict:
    prefs = dict(DEFAULT_PREFS)
    for key, value in (raw or {}).items():
        if key in CHOICES and value in CHOICES[key]:
            prefs[key] = value
        elif key == "notifications" and isinstance(value, bool):
            prefs[key] = value
    return prefs


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- limitation des essais de connexion
class Throttle:
    def __init__(self):
        self.lock = threading.Lock()
        self.fails: dict[str, tuple[int, float]] = {}

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = now or time.monotonic()
        with self.lock:
            count, until = self.fails.get(key, (0, 0.0))
            return count >= MAX_FAILS and now < until

    def failure(self, key: str, now: float | None = None) -> None:
        now = now or time.monotonic()
        with self.lock:
            count, until = self.fails.get(key, (0, 0.0))
            if count >= MAX_FAILS and now >= until:
                count = 0
            self.fails[key] = (count + 1, now + LOCK_S)

    def success(self, key: str) -> None:
        with self.lock:
            self.fails.pop(key, None)


throttle = Throttle()


# ---------------------------------------------------------------- sessions
def start_session(response: Response, passager_id: int, user_agent: str | None) -> None:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    with db.cursor() as cur:
        cur.execute("DELETE FROM sessions WHERE expires_at < timezone('UTC', now())")
        cur.execute("INSERT INTO sessions (token_hash, passager_id, expires_at, user_agent) VALUES (%s, %s, %s, %s)",
                    (token_hash(token), passager_id, expires.replace(tzinfo=None), (user_agent or "")[:200]))
        cur.execute("UPDATE comptes SET last_login_at = timezone('UTC', now()) WHERE passager_id = %s", (passager_id,))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=COOKIE_SECURE, path="/")


def session_user(request: Request) -> dict | None:
    """Client connecté (ou None) d'après le cookie de session."""
    token = request.cookies.get(COOKIE)
    if not token or len(token) > 100:
        return None
    with db.cursor() as cur:
        cur.execute("""SELECT p.id, p.prenom, p.nom, p.email, p.telephone, c.preferences, c.created_at
                       FROM sessions s JOIN passagers p ON p.id = s.passager_id JOIN comptes c ON c.passager_id = p.id
                       WHERE s.token_hash = %s AND s.expires_at > timezone('UTC', now())""", (token_hash(token),))
        row = cur.fetchone()
    if row is None:
        return None
    pid, prenom, nom, email, tel, prefs, created = row
    return {"id": pid, "prenom": prenom, "nom": nom, "email": email, "telephone": tel,
            "preferences": clean_preferences(prefs), "created_at": created.replace(tzinfo=timezone.utc).isoformat()}


def optional_user(request: Request) -> dict | None:
    try:
        return session_user(request)
    except Exception:  # noqa: BLE001 - base indisponible : on traite la requête comme anonyme
        return None


def require_user(request: Request) -> dict:
    user = session_user(request)
    if user is None:
        raise HTTPException(401, "connexion requise")
    return user


# ---------------------------------------------------------------- schémas
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RegisterRequest(Strict):
    prenom: str = Field(..., min_length=1, max_length=100)
    nom: str = Field(..., min_length=1, max_length=100)
    email: str = Field(..., min_length=5, max_length=150)
    password: str = Field(..., min_length=1, max_length=128)
    telephone: str | None = Field(None, max_length=20, pattern=r"^[+0-9 ().-]{6,20}$")


class LoginRequest(Strict):
    email: str = Field(..., min_length=3, max_length=150)
    password: str = Field(..., min_length=1, max_length=128)


class ProfileUpdate(Strict):
    prenom: str | None = Field(None, min_length=1, max_length=100)
    nom: str | None = Field(None, min_length=1, max_length=100)
    telephone: str | None = Field(None, max_length=20, pattern=r"^([+0-9 ().-]{6,20})?$")
    preferences: dict | None = None


class PasswordChange(Strict):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=1, max_length=128)


# ---------------------------------------------------------------- endpoints
@router.post("/auth/register", status_code=201)
def register(req: RegisterRequest, request: Request, response: Response):
    email = req.email.lower()
    if not EMAIL.match(email):
        raise HTTPException(422, "adresse e-mail invalide")
    if problem := password_problem(req.password, email):
        raise HTTPException(422, problem)
    with db.cursor() as cur:
        cur.execute("SELECT 1 FROM passagers WHERE lower(email) = %s", (email,))
        if cur.fetchone():
            raise HTTPException(409, "un compte existe déjà avec cet e-mail : connectez-vous")
        cur.execute("INSERT INTO passagers (prenom, nom, email, telephone) VALUES (%s, %s, %s, %s) RETURNING id",
                    (req.prenom, req.nom, email, req.telephone or None))
        pid = cur.fetchone()[0]
        cur.execute("INSERT INTO comptes (passager_id, password_hash, preferences) VALUES (%s, %s, %s::jsonb)",
                    (pid, hash_password(req.password), _json(DEFAULT_PREFS)))
    start_session(response, pid, request.headers.get("user-agent"))
    log.info("account_created", passager_id=pid)
    return session_user_by_id(pid)


@router.post("/auth/login")
def login(req: LoginRequest, request: Request, response: Response):
    email = req.email.lower()
    if throttle.blocked(email):
        raise HTTPException(429, "trop d'essais : réessayez dans quelques minutes")
    with db.cursor() as cur:
        cur.execute("""SELECT p.id, c.password_hash FROM passagers p JOIN comptes c ON c.passager_id = p.id
                       WHERE lower(p.email) = %s""", (email,))
        row = cur.fetchone()
    # même calcul et même message que le compte existe ou non (pas d'indice sur les e-mails inscrits)
    ok = verify_password(req.password, row[1] if row else hash_password("compte-inexistant-0"))
    if not (row and ok):
        throttle.failure(email)
        log.info("login_failed")
        raise HTTPException(401, "e-mail ou mot de passe incorrect")
    throttle.success(email)
    start_session(response, row[0], request.headers.get("user-agent"))
    return session_user_by_id(row[0])


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        with db.cursor() as cur:
            cur.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash(token),))
    response.delete_cookie(COOKIE, path="/")
    return {"logged_out": True}


@router.get("/auth/me")
def me(user: dict = Depends(require_user)):
    return user


@router.put("/me/profile")
def update_profile(req: ProfileUpdate, user: dict = Depends(require_user)):
    with db.cursor() as cur:
        if req.prenom or req.nom or req.telephone is not None:
            cur.execute("""UPDATE passagers SET prenom = COALESCE(%s, prenom), nom = COALESCE(%s, nom),
                           telephone = CASE WHEN %s THEN %s ELSE telephone END WHERE id = %s""",
                        (req.prenom, req.nom, req.telephone is not None, req.telephone or None, user["id"]))
        if req.preferences is not None:
            prefs = clean_preferences({**user["preferences"], **req.preferences})
            cur.execute("UPDATE comptes SET preferences = %s::jsonb WHERE passager_id = %s", (_json(prefs), user["id"]))
    return session_user_by_id(user["id"])


@router.put("/me/password")
def change_password(req: PasswordChange, request: Request, response: Response, user: dict = Depends(require_user)):
    with db.cursor() as cur:
        cur.execute("SELECT password_hash FROM comptes WHERE passager_id = %s", (user["id"],))
        stored = cur.fetchone()[0]
    if not verify_password(req.current_password, stored):
        raise HTTPException(401, "mot de passe actuel incorrect")
    if problem := password_problem(req.new_password, user["email"]):
        raise HTTPException(422, problem)
    with db.cursor() as cur:
        cur.execute("UPDATE comptes SET password_hash = %s WHERE passager_id = %s", (hash_password(req.new_password), user["id"]))
        cur.execute("DELETE FROM sessions WHERE passager_id = %s", (user["id"],))   # déconnecte les autres appareils
    start_session(response, user["id"], request.headers.get("user-agent"))
    return {"password_changed": True}


@router.get("/me/reservations")
def my_reservations(user: dict = Depends(require_user)):
    from src.api.booking import CLASS_LABEL, DESTINATIONS, local

    with db.cursor() as cur:
        cur.execute("""SELECT r.id, v.numero_vol, v.compagnie, v.aeroport_dep, v.aeroport_arr, v.heure_dep, r.classe,
                              r.siege, r.prix, r.statut, r.created_at
                       FROM reservations r JOIN vols v ON v.id = r.vol_id WHERE r.passager_id = %s
                       ORDER BY v.heure_dep DESC LIMIT 100""", (user["id"],))
        rows = cur.fetchall()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return {"reservations": [
        {"id": rid, "reference": f"SA-{rid:06d}", "flight": f, "airline": a, "dep_iata": d, "arr_iata": arr,
         "destination": DESTINATIONS.get(arr, (arr,))[0], "sched_dep_utc": dep.replace(tzinfo=timezone.utc).isoformat(),
         "sched_dep_local": local(dep), "classe": c, "classe_label": CLASS_LABEL.get(c, c), "seat": s,
         "price_mad": float(p) if p is not None else None, "status": st, "upcoming": dep > now}
        for rid, f, a, d, arr, dep, c, s, p, st, _ in rows]}


@router.post("/me/reservations/{reservation_id}/cancel")
def cancel_my_reservation(reservation_id: int, user: dict = Depends(require_user)):
    with db.cursor() as cur:
        cur.execute("""UPDATE reservations r SET statut = 'CANCELLED' FROM vols v
                       WHERE r.id = %s AND r.passager_id = %s AND r.statut = 'CONFIRMED' AND v.id = r.vol_id
                         AND v.heure_dep > timezone('UTC', now())""", (reservation_id, user["id"]))
        if cur.rowcount == 0:
            raise HTTPException(404, "réservation introuvable, déjà annulée ou vol déjà parti")
    return {"reference": f"SA-{reservation_id:06d}", "cancelled": True}


@router.get("/me/notifications")
def my_notifications(user: dict = Depends(require_user)):
    from src.api import notifier

    items = notifier.for_passenger(user["id"])
    return {"unread": sum(not n["read"] for n in items), "notifications": items}


@router.post("/me/notifications/read")
def my_notifications_read(user: dict = Depends(require_user)):
    from src.api import notifier

    return {"marked_read": notifier.mark_read(user["id"])}


@router.get("/me/conversation")
def my_conversation(user: dict = Depends(require_user)):
    with db.cursor() as cur:
        cur.execute("""SELECT role, content, meta, created_at FROM conversations WHERE user_id = %s
                       ORDER BY created_at DESC, id DESC LIMIT 100""", (user["id"],))
        rows = cur.fetchall()
    return {"messages": [{"role": r, "content": c, "at": t.replace(tzinfo=timezone.utc).isoformat(), **(m or {})}
                         for r, c, m, t in reversed(rows)]}


@router.delete("/me/conversation")
def clear_my_conversation(user: dict = Depends(require_user)):
    with db.cursor() as cur:
        cur.execute("DELETE FROM conversations WHERE user_id = %s", (user["id"],))
        return {"deleted": cur.rowcount}


def session_user_by_id(pid: int) -> dict:
    with db.cursor() as cur:
        cur.execute("""SELECT p.id, p.prenom, p.nom, p.email, p.telephone, c.preferences, c.created_at
                       FROM passagers p JOIN comptes c ON c.passager_id = p.id WHERE p.id = %s""", (pid,))
        pid, prenom, nom, email, tel, prefs, created = cur.fetchone()
    return {"id": pid, "prenom": prenom, "nom": nom, "email": email, "telephone": tel,
            "preferences": clean_preferences(prefs), "created_at": created.replace(tzinfo=timezone.utc).isoformat()}


def _json(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
