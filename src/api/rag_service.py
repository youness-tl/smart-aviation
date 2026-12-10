"""Chatbot RAG : recherche pgvector + données de vol + LLM local (Ollama), avec réponse de secours sans LLM.

1. Recherche : embedding de la question (fastembed) ; 10 plus proches voisins par distance cosinus
   (ORDER BY embedding <=> q, qui utilise l'index HNSW), puis reclassement par similarité + recouvrement de mots
   (racines de 5 lettres, sans accents) ; on garde les SA_RAG_TOP_K meilleurs au-dessus de SA_RAG_MIN_SIMILARITY
2. Contexte métier : prédiction de retard pour chaque numéro de vol cité (max. 2), prochaines réservations et
   recommandations du passager (user_id = id de la table passagers)
3. Génération : Ollama /api/chat (OLLAMA_MODEL, qwen3.5:4b de l'Ollama Windows par défaut), consignes : en français,
   uniquement à partir du contexte, citer les limites de la prédiction
4. Secours : si Ollama ne répond pas, réponse construite à partir des mêmes faits et extraits (model = "fallback")
5. La question et la réponse sont enregistrées dans la table conversations
"""
import re
import time
import unicodedata
from dataclasses import dataclass

import requests

from src.api import db
from src.api.config import settings

# Code compagnie (2 caractères dont au moins une lettre) collé au numéro : AT700, af1234 ; pas « en 2024 »
FLIGHT_IN_TEXT = re.compile(r"\b([A-Za-z][A-Za-z0-9]|[0-9][A-Za-z])(\d{1,4})\b")
SYSTEM_PROMPT = (
    "Tu es l'assistant de Smart Aviation, une plateforme de prédiction des retards de vols. "
    "Réponds en français, de façon concise (5 phrases maximum), uniquement à partir du CONTEXTE fourni. "
    "Si le contexte ne permet pas de répondre, dis-le et oriente vers la compagnie aérienne. "
    "Une prédiction de retard est une probabilité, pas une information officielle : dis-le quand tu en donnes une. "
    "N'invente jamais d'horaire, de montant ou de règle absents du contexte. "
    "Pour une règle chiffrée (heures de retard, distances, montants), compare la situation de l'utilisateur au seuil "
    "exact du contexte et ne cite que les droits dont le seuil est atteint ; ne te contredis pas. "
    "Ne demande jamais de mot de passe ni de coordonnées bancaires. "
    "Tu peux réserver des billets (simulés) au départ de Casablanca : si l'utilisateur veut un billet, invite-le à "
    "écrire par exemple « Je veux un billet pour Paris demain »."
)


@dataclass
class Passage:
    content: str
    source: str
    title: str
    similarity: float
    score: float


def _roots(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return {w[:5] for w in re.findall(r"[a-z]{4,}", plain)}


def rerank(question: str, rows: list[tuple]) -> list[Passage]:
    q = _roots(question)
    out = []
    for content, source, title, sim in rows:
        overlap = len(q & _roots(content)) / (len(q) or 1)
        out.append(Passage(content, source, title, float(sim), float(sim) + 0.25 * overlap))
    return sorted(out, key=lambda p: p.score, reverse=True)


def search(question: str, k: int | None = None) -> list[Passage]:
    from src.rag.embeddings import embed, to_pgvector

    v = to_pgvector(embed([question])[0])
    with db.cursor() as cur:
        cur.execute("""SELECT content, source, metadata->>'title', 1 - (embedding <=> %s::vector) AS similarity
                       FROM embeddings ORDER BY embedding <=> %s::vector LIMIT 10""", (v, v))
        rows = cur.fetchall()
    ranked = [p for p in rerank(question, rows) if p.similarity >= settings.rag_min_similarity]
    return ranked[: k or settings.rag_top_k]


def flight_codes(message: str) -> list[str]:
    codes = []
    for a, b in FLIGHT_IN_TEXT.findall(message):
        code = f"{a}{b}".upper()
        if code not in codes:
            codes.append(code)
    return codes[:2]


def passenger_context(user_id: int) -> dict:
    """Prochaines réservations et recommandations du passager (vide s'il est inconnu)."""
    ctx = {"reservations": [], "segment": None, "recommendations": []}
    with db.cursor() as cur:
        cur.execute("""SELECT v.numero_vol, v.aeroport_dep, v.aeroport_arr, v.heure_dep, r.classe
                       FROM reservations r JOIN vols v ON v.id = r.vol_id
                       WHERE r.passager_id = %s AND r.statut = 'CONFIRMED'
                         AND v.heure_dep >= (NOW() AT TIME ZONE 'UTC')
                       ORDER BY v.heure_dep LIMIT 3""", (user_id,))
        ctx["reservations"] = [{"vol": n, "de": d, "vers": a, "depart_utc": h.strftime("%Y-%m-%d %H:%M"), "classe": c}
                               for n, d, a, h, c in cur.fetchall()]
        try:
            cur.execute("SELECT segment FROM passenger_segments WHERE passager_id = %s", (user_id,))
            row = cur.fetchone()
            ctx["segment"] = row[0] if row else None
            cur.execute("SELECT destination FROM passenger_recommendations WHERE passager_id = %s ORDER BY rank",
                        (user_id,))
            ctx["recommendations"] = [r[0] for r in cur.fetchall()]
        except Exception:  # noqa: BLE001 - tables de segmentation absentes
            pass
    return ctx


def history(user_id: int, n: int = 6) -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT role, content FROM conversations WHERE user_id = %s ORDER BY created_at DESC, id DESC "
                    "LIMIT %s", (user_id, n))
        return [{"role": r, "content": c} for r, c in reversed(cur.fetchall())]


def save(user_id: int, role: str, content: str, meta: dict | None = None) -> None:
    """meta : offres, réservation, sources… pour réafficher la conversation telle quelle (page Assistant)."""
    import json

    with db.cursor() as cur:
        cur.execute("INSERT INTO conversations (user_id, role, content, meta) VALUES (%s, %s, %s, %s::jsonb)",
                    (user_id, role, content, json.dumps(meta, ensure_ascii=False, default=str) if meta else None))


def describe_prediction(p: dict) -> str:
    if "error" in p:
        return f"Vol {p['flight']} : {p['error']}"
    verdict = "retard probable (> 15 min)" if p["is_delayed"] else "pas de retard attendu"
    minutes = f", environ {p['delay_minutes_predicted']} min" if p["is_delayed"] else ""
    return (f"Vol {p['flight']} {p['dep_iata']} -> {p['arr_iata']}, départ prévu {p['sched_dep_utc']} UTC : "
            f"{verdict}{minutes} (probabilité {p['probability']:.0%}, confiance {p['confidence']}, "
            f"modèle v{p['model_version']} {p['model_stage']}).")


def build_context(passages: list[Passage], predictions: list[dict], passenger: dict) -> str:
    parts = []
    if passenger.get("client"):
        c = passenger["client"]
        prefs = c["preferences"]
        parts.append(f"CLIENT CONNECTÉ : {c['prenom']} ; préférences enregistrées : classe {prefs['classe']}, siège "
                     f"{prefs['siege']}, repas {prefs['repas']}. Appelle-le par son prénom.")
    if predictions:
        parts.append("PRÉDICTIONS SMART AVIATION :\n" + "\n".join(describe_prediction(p) for p in predictions))
    if passenger["reservations"]:
        parts.append("PROCHAINES RÉSERVATIONS DU PASSAGER :\n" + "\n".join(
            f"- {r['vol']} {r['de']} -> {r['vers']}, {r['depart_utc']} UTC, {r['classe']}" for r in passenger["reservations"]))
    if passenger["recommendations"]:
        parts.append(f"PROFIL (données simulées) : segment « {passenger['segment']} » ; destinations recommandées : "
                     + ", ".join(passenger["recommendations"]))
    for i, p in enumerate(passages, 1):
        parts.append(f"DOCUMENT {i} ({p.source}) :\n{p.content}")
    return "\n\n".join(parts) if parts else "(aucun élément de contexte trouvé)"


def call_ollama(messages: list[dict]) -> str:
    resp = requests.post(f"{settings.ollama_url}/api/chat", timeout=settings.llm_timeout_s, json={
        "model": settings.ollama_model, "messages": messages, "stream": False,
        "think": False,          # qwen3.5 : pas de raisonnement visible, réponse directe (et 5 à 10 fois plus rapide)
        "keep_alive": "30m",     # garde le modèle chargé : le premier chargement prend ~1 min
        "options": {"temperature": 0.2, "num_predict": 350, "num_ctx": 4096}})
    resp.raise_for_status()
    text = resp.json()["message"]["content"].strip()
    if not text:
        raise ValueError("réponse vide du LLM")
    return text


def fallback_answer(question: str, passages: list[Passage], predictions: list[dict], passenger: dict) -> str:
    """Réponse sans LLM : les faits structurés puis l'extrait de document le plus pertinent."""
    lines = [describe_prediction(p) for p in predictions]
    if predictions and any("error" not in p for p in predictions):
        lines.append("Cette prédiction est une probabilité, pas une information officielle de la compagnie.")
    if passenger["reservations"] and not predictions:
        lines.append("Vos prochains vols : " + "; ".join(f"{r['vol']} {r['de']} -> {r['vers']} le {r['depart_utc']} UTC"
                                                         for r in passenger["reservations"]))
    if passages:
        body = passages[0].content.split("\n", 1)[-1].strip()
        lines.append(f"D'après « {passages[0].title} » : {body[:600]}{'…' if len(body) > 600 else ''}")
    if not lines:
        lines.append("Je n'ai pas trouvé d'information sur ce sujet. Contactez votre compagnie aérienne.")
    return "\n".join(lines)


def answer(user_id: int, message: str, predict_fn, route_predict_fn=None, account: dict | None = None) -> dict:
    """account : client connecté (prénom, préférences) ; None pour un appel anonyme (tests, API)."""
    t0 = time.perf_counter()
    prefs = account["preferences"] if account else None
    if route_predict_fn is not None:   # réservation de billet : traitée sans LLM (src/api/booking.py)
        from src.api import booking

        handled = booking.handle(user_id, message, route_predict_fn, prefs=prefs)
        if handled is not None:
            save(user_id, "user", message)
            save(user_id, "assistant", handled["response"],
                 {"model": "reservation", **{k: handled[k] for k in ("offers", "booking", "suggestions") if k in handled}})
            return {"model": "reservation", "flights": [], "sources": [], **handled,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
    passages = search(message)
    predictions = []
    for code in flight_codes(message):
        try:
            predictions.append(predict_fn(code))
        except Exception as e:  # noqa: BLE001 - vol introuvable, modèle indisponible : on le dit dans la réponse
            predictions.append({"flight": code, "error": str(e)[:200]})
    passenger = passenger_context(user_id)
    if account:
        passenger["client"] = {"prenom": account["prenom"], "preferences": account["preferences"]}
    context = build_context(passages, predictions, passenger)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history(user_id),
                {"role": "user", "content": f"CONTEXTE :\n{context}\n\nQUESTION : {message}"}]
    try:
        text, model = call_ollama(messages), settings.ollama_model
    except (requests.RequestException, ValueError, KeyError):
        text, model = fallback_answer(message, passages, predictions, passenger), "fallback"
    sources = [{"source": p.source, "title": p.title, "similarity": round(p.similarity, 3)} for p in passages]
    save(user_id, "user", message)
    save(user_id, "assistant", text, {"model": model, "sources": sources})
    return {"response": text, "model": model, "flights": predictions, "sources": sources,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
