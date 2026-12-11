"""Réservation de billets par l'assistant (données SIMULÉES : aucun paiement, aucune compagnie réelle contactée).

Le chatbot reconnaît trois demandes, traitées sans LLM (réponses exactes et rapides, jamais d'horaire inventé) :
  - chercher un vol  : « je veux un billet pour Paris demain », « réserver un vol vers Dakar en business »
                       -> les 3 prochains départs depuis Casablanca (CMN), avec prix estimé et risque de retard
  - réserver un vol  : « Réserver le vol AT700 du 2026-12-10 » (bouton du site) -> ligne dans reservations
  - annuler          : « annuler ma réservation SA-000123 » ou « annuler mon billet AT700 »
Le programme des vols est celui de la Phase 6 (table vols, départs de CMN). Les prix suivent la formule du simulateur
de réservations (distance, classe, délai avant le départ), sans tirage aléatoire.
"""
from __future__ import annotations

import random
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.api import db, features

HUB = "CMN"
HUB_TZ = ZoneInfo("Africa/Casablanca")
MIN_LEAD = timedelta(hours=2)          # on ne vend plus de billet moins de 2 h avant le départ
CLASS_LABEL = {"ECONOMY": "Économie", "BUSINESS": "Affaires"}

# destination -> (nom affiché, mots qui la désignent, sans accents)
DESTINATIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "CDG": ("Paris-Charles de Gaulle", ("paris", "cdg", "roissy", "charles de gaulle")),
    "ORY": ("Paris-Orly", ("paris", "orly")),
    "BRU": ("Bruxelles", ("bruxelles", "brussels", "belgique")),
    "GVA": ("Genève", ("geneve", "geneva", "suisse")),
    "AMS": ("Amsterdam", ("amsterdam", "pays-bas", "hollande")),
    "FRA": ("Francfort", ("francfort", "frankfurt", "allemagne")),
    "LHR": ("Londres-Heathrow", ("londres", "london", "heathrow", "angleterre")),
    "MAD": ("Madrid", ("madrid",)),
    "BCN": ("Barcelone", ("barcelone", "barcelona")),
    "LIS": ("Lisbonne", ("lisbonne", "lisbon", "portugal")),
    "FCO": ("Rome", ("rome", "roma", "italie")),
    "IST": ("Istanbul", ("istanbul", "turquie")),
    "DXB": ("Dubaï", ("dubai", "emirats")),
    "JFK": ("New York-JFK", ("new york", "newyork", "jfk", "etats-unis", "usa")),
    "YUL": ("Montréal", ("montreal", "canada")),
    "DSS": ("Dakar", ("dakar", "senegal")),
    "ABJ": ("Abidjan", ("abidjan", "cote d'ivoire", "cote divoire")),
    "RAK": ("Marrakech", ("marrakech", "marrakesh")),
    "AGA": ("Agadir", ("agadir",)),
    "TNG": ("Tanger", ("tanger", "tangier")),
    "LYS": ("Lyon", ("lyon",)),
    "MRS": ("Marseille", ("marseille",)),
    "NCE": ("Nice", ("nice", "cote d azur")),
    "TLS": ("Toulouse", ("toulouse",)),
    "BOD": ("Bordeaux", ("bordeaux",)),
    "NTE": ("Nantes", ("nantes",)),
    "BER": ("Berlin", ("berlin",)),
    "MUC": ("Munich", ("munich", "munchen")),
    "MXP": ("Milan", ("milan", "milano")),
    "ZRH": ("Zurich", ("zurich",)),
    "CAI": ("Le Caire", ("le caire", "caire", "cairo", "egypte")),
    "DOH": ("Doha", ("doha", "qatar")),
    "JED": ("Djeddah", ("djeddah", "jeddah", "jedda", "arabie saoudite", "omra")),
    "TUN": ("Tunis", ("tunis", "tunisie")),
    "NKC": ("Nouakchott", ("nouakchott", "mauritanie")),
    "BKO": ("Bamako", ("bamako",)),
    "LOS": ("Lagos", ("lagos", "nigeria")),
    "FEZ": ("Fès", ("fes", "fez")),
    "OUD": ("Oujda", ("oujda",)),
}

FLIGHT_CODE = re.compile(r"\b((?:[A-Z][A-Z0-9]|[0-9][A-Z])\d{1,4})\b")   # au moins une lettre : jamais « 2026 »
BOOKING_REF = re.compile(r"\bSA-?(\d{1,9})\b", re.IGNORECASE)
WANT = re.compile(r"\b(billets?|tickets?|reserv\w*|achet\w*|book\w*|place pour|places pour)\b")
TRAVEL = re.compile(r"\b(pr[eo]ndre|partir|aller|voyager|vol|vols|avion)\b")
MINE = re.compile(r"\b(mon|ma|mes|notre)\s+(vol|vols|billet|billets|reservation|reservations)\b")
PAST = re.compile(r"\b(j ai|ai|avais|deja|a ete|etait)\s+(deja\s+)?(reserve|achete|pris)")
CONFIRM = re.compile(r"\b(reserver|reserve|reservez|je prends|je confirme|confirmer|book)\b")
TRIPS = re.compile(r"\b(mes|mon|ma)\s+(prochains?\s+)?(reservations|billets|voyages|vols|reservation|billet|voyage)\b"
                   r"(?!\s+(pour|vers|a|au|en)\b)|\b(liste|historique) de mes (vols|reservations|voyages)\b")
CANCEL = re.compile(r"\bannul(er|e|ez)\s+(ma|mon|la|le|cette|ce)\s+(reservation|billet|ticket|vol)\b")
DELAY_TOPIC = re.compile(r"\b(retard\w*|indemn\w*|droits?|bagages?|valise)\b")
DATE_ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
DATE_FR = re.compile(r"\b(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?\b")
DAY_ONLY = re.compile(r"\ble (\d{1,2})(?:er)?\b")
WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


class BookingError(Exception):
    """Demande de réservation impossible (vol complet, passé, passager inconnu…) : message affiché tel quel."""


@dataclass
class Intent:
    kind: str                       # "search" | "book" | "cancel"
    destinations: list[str]
    day: date | None
    classe: str
    flight: str | None = None
    booking_id: int | None = None
    classe_explicit: bool = False   # classe écrite dans le message (sinon : préférence du compte)


def plain(text: str) -> str:
    """Minuscules sans accents, apostrophes remplacées par des espaces."""
    t = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"['’`]", " ", t)


def find_destinations(text: str) -> list[str]:
    t = plain(text)
    found = [code for code, (_, words) in DESTINATIONS.items()
             if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words)]
    found += [c for c in re.findall(r"\b([A-Z]{3})\b", text) if c in DESTINATIONS and c not in found]
    return found


def parse_day(text: str, today: date) -> date | None:
    t = plain(text)
    if m := DATE_ISO.search(t):
        return date(int(m[1]), int(m[2]), int(m[3]))
    if "apres-demain" in t or "apres demain" in t:
        return today + timedelta(days=2)
    if "demain" in t:
        return today + timedelta(days=1)
    if "aujourd hui" in t or "ce soir" in t:
        return today
    if m := DATE_FR.search(t):
        day, month = int(m[1]), int(m[2])
        year = int(m[3]) if m[3] else today.year
        year += 2000 if year < 100 else 0
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        return d if m[3] or d >= today else date(year + 1, month, day)
    for i, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", t):
            return today + timedelta(days=(i - today.weekday()) % 7 or 7)
    if m := DAY_ONLY.search(t):
        n = int(m[1])
        if 1 <= n <= 31:
            month, year = today.month, today.year
            if n < today.day:
                month, year = (1, year + 1) if month == 12 else (month + 1, year)
            try:
                return date(year, month, n)
            except ValueError:
                return None
    return None


def detect(message: str, now_local: datetime) -> Intent | None:
    """Reconnaît une demande de réservation ; None si le message parle d'autre chose (retard, droits, bagages…)."""
    t = plain(message)
    today = now_local.date()
    business = re.search(r"\b(business|affaires|premiere)\b", t)
    explicit = bool(business or re.search(r"\b(economie|economique|eco)\b", t))
    classe = "BUSINESS" if business else "ECONOMY"
    day = parse_day(message, today)
    if CANCEL.search(t):
        ref = BOOKING_REF.search(message)
        code = FLIGHT_CODE.search(message.upper())
        return Intent("cancel", [], day, classe, flight=code[1] if code else None,
                      booking_id=int(ref[1]) if ref else None)
    if TRIPS.search(t) and not DELAY_TOPIC.search(t) and not FLIGHT_CODE.search(message.upper()):
        return Intent("trips", [], day, classe)
    if PAST.search(t) or DELAY_TOPIC.search(t) or (MINE.search(t) and not WANT.search(t)):
        return None                                   # « j'ai réservé… », « mon vol a du retard » : pas une vente
    destinations = find_destinations(message)
    code = FLIGHT_CODE.search(message.upper())
    if code and CONFIRM.search(t):
        return Intent("book", destinations, day, classe, flight=code[1], classe_explicit=explicit)
    if WANT.search(t) or (TRAVEL.search(t) and destinations):
        return Intent("search", destinations, day, classe, classe_explicit=explicit)
    if TRIPS.search(t) and not code:
        return Intent("trips", [], day, classe)
    return None


# ---------------------------------------------------------------- prix et sièges
def price(dest: str, classe: str, departure_utc: datetime, now_utc: datetime) -> float:
    """Formule du simulateur de réservations (Phase 6), sans le tirage aléatoire."""
    km = features.haversine_km(features.airport(HUB), features.airport(dest))
    base = 600 + 1.1 * km
    if classe == "BUSINESS":
        base *= 3.2
    lead_days = (departure_utc - now_utc).days
    base *= 1.35 if lead_days < 7 else (1.0 if lead_days < 45 else 0.85)
    return round(base, 2)


SEAT_SIDE = {"fenetre": "AF", "couloir": "CD"}
SEAT_LABEL = {"fenetre": "côté hublot", "couloir": "côté couloir"}
MEAL_LABEL = {"vegetarien": "végétarien", "halal": "halal", "sans_gluten": "sans gluten", "enfant": "enfant"}


def free_seat(taken: set[str], classe: str, seed: int, side: str = "indifferent") -> str | None:
    """Siège libre de la cabine ; côté hublot (A, F) ou couloir (C, D) si possible selon la préférence du client."""
    rows = range(1, 5) if classe == "BUSINESS" else range(5, 39)
    seats = [f"{r}{c}" for r in rows for c in "ABCDEF" if f"{r}{c}" not in taken]
    preferred = [s for s in seats if s[-1] in SEAT_SIDE.get(side, "")]
    pool = preferred or seats
    return random.Random(seed).choice(pool) if pool else None


def local(dt_utc: datetime) -> str:
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(HUB_TZ).strftime("%d/%m/%Y à %H:%M")


def local_day(dt_utc: datetime) -> str:
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(HUB_TZ).strftime("%Y-%m-%d")


def mad(amount: float) -> str:
    return f"{amount:,.0f} MAD".replace(",", " ")


# ---------------------------------------------------------------- base de données
def day_window(day: date) -> tuple[datetime, datetime]:
    """Journée à Casablanca -> bornes UTC naïves (heure_dep est stockée en UTC)."""
    start = datetime.combine(day, datetime.min.time(), HUB_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    return start, start + timedelta(days=1)


def departures(dest: str, day: date | None, now_utc: datetime, limit: int = 3) -> list[tuple]:
    sql = """SELECT id, numero_vol, compagnie, aeroport_arr, heure_dep, heure_arr, source FROM vols_visibles
             WHERE aeroport_dep = %s AND aeroport_arr = %s AND statut <> 'CANCELLED' AND heure_dep >= %s"""
    args: list = [HUB, dest, (now_utc + MIN_LEAD).replace(tzinfo=None)]
    if day is not None:   # jour du départ à Casablanca
        sql += " AND heure_dep >= %s AND heure_dep < %s"
        args += list(day_window(day))
    with db.cursor() as cur:
        cur.execute(sql + " ORDER BY heure_dep LIMIT %s", (*args, limit))
        return cur.fetchall()


def passenger_name(user_id: int) -> str | None:
    with db.cursor() as cur:
        cur.execute("SELECT prenom, nom FROM passagers WHERE id = %s", (user_id,))
        row = cur.fetchone()
    return f"{row[0]} {row[1]}" if row else None


# ---------------------------------------------------------------- actions
def search(intent: Intent, predict_fn, now_utc: datetime) -> dict:
    if not intent.destinations:
        return {"response": (
            "Je peux vous réserver un billet (réservation **simulée**, sans paiement) au départ de "
            "**Casablanca (CMN)**. Pour quelle destination ?\n\nDestinations desservies : "
            + ", ".join(f"{name} ({code})" for code, (name, _) in DESTINATIONS.items())
            + ".\n\nExemple : « Je veux un billet pour Paris demain » ou « un vol pour Dakar en classe affaires »."),
            "suggestions": ["Je veux un billet pour Paris demain", "Un billet pour Dubaï en classe affaires",
                            "Un vol pour Montréal le 20/12"]}
    offers = []
    for dest in intent.destinations[:2]:
        for vol_id, flight, airline, arr, dep, arr_time, source in departures(dest, intent.day, now_utc):
            dep_utc = dep.replace(tzinfo=timezone.utc)
            offer = {"vol_id": vol_id, "flight": flight, "airline": airline, "dep_iata": HUB, "arr_iata": arr,
                     "destination": DESTINATIONS[arr][0], "sched_dep_utc": dep_utc.isoformat(),
                     "sched_dep_local": local(dep),
                     "book_message": f"Réserver le vol {flight} du {local_day(dep)}"
                     + (" en classe affaires" if intent.classe == "BUSINESS" else ""),
                     "sched_arr_utc": arr_time.replace(tzinfo=timezone.utc).isoformat()
                     if arr_time else None, "classe": intent.classe,
                     "price_mad": price(arr, intent.classe, dep_utc, now_utc), "source": source}
            try:
                p = predict_fn(flight, HUB, arr, dep_utc)
                offer.update(delay_probability=p["probability"], delay_predicted=bool(p["is_delayed"]))
            except Exception:  # noqa: BLE001 - l'offre reste valable sans prédiction
                pass
            offers.append(offer)
    names = " / ".join(DESTINATIONS[d][0] for d in intent.destinations[:2])
    when = f" le {intent.day:%d/%m/%Y}" if intent.day else ""
    if not offers:
        return {"response": f"Aucun vol disponible vers **{names}**{when} (le programme couvre les 14 prochains "
                            "jours, et la vente ferme 2 h avant le départ). Essayez une autre date.",
                "offers": [], "suggestions": [f"Un billet pour {DESTINATIONS[intent.destinations[0]][0]}"]}
    lines = [f"Voici les prochains vols Casablanca → **{names}**{when} en classe "
             f"{CLASS_LABEL[intent.classe]} (heures de Casablanca) :", ""]
    for o in offers:
        risk = f", risque de retard {o['delay_probability']:.0%}" if "delay_probability" in o else ""
        lines.append(f"- **{o['flight']}** → {o['arr_iata']} : {o['sched_dep_local']}, {mad(o['price_mad'])}{risk}")
    lines += ["", f"Cliquez sur **Réserver** sous le vol choisi, ou écrivez « {offers[0]['book_message']} ».",
              "_Réservation simulée (projet de démonstration) : aucun paiement ; le risque de retard est une "
              "estimation du modèle._"]
    return {"response": "\n".join(lines), "offers": offers}


def book(user_id: int, intent: Intent, now_utc: datetime, prefs: dict | None = None) -> dict:
    prefs = prefs or {}
    name = passenger_name(user_id)
    if name is None:
        raise BookingError(f"Passager n°{user_id} inconnu : choisissez un numéro de passager existant (1 à 603).")
    sql = """SELECT id, numero_vol, aeroport_arr, heure_dep FROM vols_visibles
             WHERE numero_vol = %s AND aeroport_dep = %s AND statut <> 'CANCELLED' AND heure_dep >= %s
               AND aeroport_arr = ANY(%s)"""   # destinations desservies (tarifs) ; un vol réel ailleurs : non vendu
    args: list = [intent.flight, HUB, (now_utc + MIN_LEAD).replace(tzinfo=None), list(DESTINATIONS)]
    if intent.day is not None:   # même journée (heure de Casablanca) que l'offre affichée
        sql += " AND heure_dep >= %s AND heure_dep < %s"
        args += list(day_window(intent.day))
    with db.cursor() as cur:
        cur.execute(sql + " ORDER BY heure_dep LIMIT 1", args)
        vol = cur.fetchone()
        if vol is None:
            raise BookingError(f"Le vol {intent.flight} n'est pas disponible à la vente"
                               f"{' à cette date' if intent.day else ''} (vente fermée 2 h avant le départ).")
        vol_id, flight, dest, dep = vol
        cur.execute("""SELECT id, siege, prix, classe FROM reservations
                       WHERE passager_id = %s AND vol_id = %s AND statut = 'CONFIRMED'""", (user_id, vol_id))
        existing = cur.fetchone()
        if existing:
            rid, seat, amount, classe = existing
            created = False
        else:
            cur.execute("SELECT siege FROM reservations WHERE vol_id = %s AND statut = 'CONFIRMED' AND siege IS NOT NULL",
                        (vol_id,))
            classe = intent.classe
            seat = free_seat({r[0] for r in cur.fetchall()}, classe, seed=vol_id * 1000 + user_id,
                             side=prefs.get("siege", "indifferent"))
            if seat is None:
                raise BookingError(f"Le vol {flight} est complet en classe {CLASS_LABEL[classe]}.")
            amount = price(dest, classe, dep.replace(tzinfo=timezone.utc), now_utc)
            cur.execute("""INSERT INTO reservations (passager_id, vol_id, classe, siege, statut, prix)
                           VALUES (%s, %s, %s, %s, 'CONFIRMED', %s) RETURNING id""",
                        (user_id, vol_id, classe, seat, amount))
            rid = cur.fetchone()[0]
            created = True
    ref = f"SA-{rid:06d}"
    head = "✅ Réservation confirmée" if created else "ℹ️ Vous avez déjà une réservation sur ce vol"
    text = (f"{head} pour **{name}** :\n\n"
            f"- Référence : **{ref}**\n- Vol : **{flight}** Casablanca (CMN) → {DESTINATIONS[dest][0]} ({dest})\n"
            f"- Départ : {local(dep)} (heure de Casablanca)\n- Classe : {CLASS_LABEL[classe]}, siège **{seat}**\n"
            f"- Prix : {mad(float(amount))}\n"
            + (f"- Siège {SEAT_LABEL[prefs['siege']]} (préférence de votre compte)\n"
               if created and prefs.get("siege") in SEAT_LABEL and seat[-1] in SEAT_SIDE[prefs["siege"]] else "")
            + (f"- Repas demandé : {MEAL_LABEL[prefs['repas']]}\n" if prefs.get("repas") in MEAL_LABEL else "")
            + "\n"
            f"Vous pouvez suivre le risque de retard de ce vol sur sa fiche, ou annuler avec « annuler ma réservation "
            f"{ref} ».\n\n_Réservation simulée (projet de démonstration) : aucun paiement n'est demandé ni effectué._")
    return {"response": text, "booking": {"reservation_id": rid, "reference": ref, "flight": flight,
                                          "dep_iata": HUB, "arr_iata": dest,
                                          "sched_dep_utc": dep.replace(tzinfo=timezone.utc).isoformat(),
                                          "classe": classe, "seat": seat, "price_mad": float(amount),
                                          "created": created}}


def cancel(user_id: int, intent: Intent, now_utc: datetime) -> dict:
    sql = """SELECT r.id, v.numero_vol, v.aeroport_arr, v.heure_dep FROM reservations r JOIN vols v ON v.id = r.vol_id
             WHERE r.passager_id = %s AND r.statut = 'CONFIRMED' AND v.heure_dep >= %s"""
    args: list = [user_id, now_utc.replace(tzinfo=None)]
    if intent.booking_id is not None:
        sql += " AND r.id = %s"
        args.append(intent.booking_id)
    elif intent.flight:
        sql += " AND v.numero_vol = %s"
        args.append(intent.flight)
    with db.cursor() as cur:
        cur.execute(sql + " ORDER BY v.heure_dep", args)
        rows = cur.fetchall()
        if not rows:
            raise BookingError("Je ne trouve aucune réservation à venir correspondante pour ce passager.")
        if len(rows) > 1 and intent.booking_id is None and not intent.flight:
            listing = "\n".join(f"- **SA-{r[0]:06d}** : {r[1]} → {r[2]}, {local(r[3])}" for r in rows[:5])
            return {"response": f"Vous avez plusieurs réservations à venir ; laquelle annuler ?\n\n{listing}\n\n"
                                "Écrivez par exemple « annuler ma réservation " + f"SA-{rows[0][0]:06d} ».",
                    "suggestions": [f"Annuler ma réservation SA-{r[0]:06d}" for r in rows[:3]]}
        rid, flight, dest, dep = rows[0]
        cur.execute("UPDATE reservations SET statut = 'CANCELLED' WHERE id = %s", (rid,))
    return {"response": f"Réservation **SA-{rid:06d}** annulée : vol {flight} Casablanca → {DESTINATIONS.get(dest, (dest,))[0]}"
                        f" du {local(dep)}.\n\n_Réservation simulée : aucun remboursement réel._",
            "booking": {"reference": f"SA-{rid:06d}", "flight": flight, "cancelled": True}}


def trips(user_id: int, now_utc: datetime) -> dict:
    """« Mes réservations » : voyages à venir du client (et les 3 derniers passés)."""
    with db.cursor() as cur:
        cur.execute("""SELECT r.id, v.numero_vol, v.aeroport_arr, v.heure_dep, r.classe, r.siege, r.prix
                       FROM reservations r JOIN vols v ON v.id = r.vol_id
                       WHERE r.passager_id = %s AND r.statut = 'CONFIRMED' AND v.heure_dep >= %s
                       ORDER BY v.heure_dep LIMIT 10""", (user_id, now_utc.replace(tzinfo=None)))
        upcoming = cur.fetchall()
        cur.execute("""SELECT count(*) FROM reservations r JOIN vols v ON v.id = r.vol_id
                       WHERE r.passager_id = %s AND r.statut = 'CONFIRMED' AND v.heure_dep < %s""",
                    (user_id, now_utc.replace(tzinfo=None)))
        past = cur.fetchone()[0]
    if not upcoming:
        history = f" ({past} voyages passés dans votre historique)." if past else "."
        return {"response": "Vous n'avez aucun voyage à venir" + history + " Voulez-vous réserver un billet ?",
                "suggestions": ["Je veux un billet pour Paris demain", "Quelles destinations me recommandez-vous ?"]}
    lines = [f"Vous avez **{len(upcoming)} voyage{'s' if len(upcoming) > 1 else ''} à venir** :", ""]
    for rid, flight, dest, dep, classe, seat, amount in upcoming:
        lines.append(f"- **SA-{rid:06d}** : vol **{flight}** → {DESTINATIONS.get(dest, (dest,))[0]}, {local(dep)}, "
                     f"{CLASS_LABEL.get(classe, classe)}, siège {seat or '—'}"
                     + (f", {mad(float(amount))}" if amount is not None else ""))
    if past:
        lines += ["", f"_{past} voyages passés dans votre historique (page « Mon espace »)._"]
    first = upcoming[0]
    return {"response": "\n".join(lines),
            "suggestions": [f"Mon vol {first[1]} est-il retardé ?", f"Annuler ma réservation SA-{first[0]:06d}"]}


def handle(user_id: int, message: str, predict_fn, now_utc: datetime | None = None,
           prefs: dict | None = None) -> dict | None:
    """Point d'entrée du chatbot : None si le message n'est pas une demande de réservation.

    prefs : préférences du compte connecté (classe, siège, repas) ; la classe écrite dans le message reste prioritaire.
    """
    now_utc = now_utc or datetime.now(timezone.utc)
    intent = detect(message, now_utc.astimezone(HUB_TZ))
    if intent is None:
        return None
    if prefs and not intent.classe_explicit and prefs.get("classe") in CLASS_LABEL:
        intent.classe = prefs["classe"]
    try:
        if intent.kind == "trips":
            return trips(user_id, now_utc)
        if intent.kind == "book":
            result = book(user_id, intent, now_utc, prefs)
            if result["booking"]["created"] and predict_fn is not None:   # prévenu tout de suite, pas au cycle suivant
                from src.api import notifier
                from src.api.config import settings

                notifier.notify_booking(result["booking"]["reservation_id"], predict_fn, settings.notify_horizon_h)
            return result
        if intent.kind == "cancel":
            return cancel(user_id, intent, now_utc)
        return search(intent, predict_fn, now_utc)
    except BookingError as e:
        return {"response": str(e)}
