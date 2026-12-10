"""Simulateur de réservations (DONNÉES SYNTHÉTIQUES) -> PostgreSQL -> Debezium -> Kafka (bookings-cdc).

Il n'existe pas de jeu public de réservations nominatives : pour la segmentation (K-Means) et les recommandations
(ALS), ce script génère des passagers fictifs selon 5 profils types, leurs réservations sur 12 mois, et le programme
des vols des 14 prochains jours (utilisé par l'API quand AirLabs n'est pas configuré).

- Tout est marqué comme simulé : e-mails @sim.example.com, nom « SIM-… », vols simulés au départ de CMN
- Les écritures passent par PostgreSQL : Debezium les capte comme de vraies réservations (insert, update, delete)
- Le profil réel de chaque passager est écrit dans data/processed/simulation/ground_truth.csv
  (jamais dans la base ; clé = nom SIM-…, car Debezium exclut l'e-mail) :
  il sert seulement à mesurer si la segmentation retrouve les profils (indice de Rand ajusté)
- Reproductible (--seed) et idempotent : --reset supprime d'abord les données simulées précédentes

Heures en UTC (colonnes TIMESTAMP sans fuseau). Lancement : python -m src.ingestion.booking_simulator [--reset]
"""
import argparse
import csv
import math
import os
import random
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from src.ingestion.common import DATA_DIR, get_logger, load_env

log = get_logger("booking_simulator")

SIM_DOMAIN = "sim.example.com"
HUB = "CMN"
# destination -> (compagnie IATA, nom, heure de départ UTC, numéro de vol)
ROUTES = {
    "CDG": ("AT", "Royal Air Maroc", 7, "AT700"), "ORY": ("AT", "Royal Air Maroc", 13, "AT760"),
    "MAD": ("IB", "Iberia", 9, "IB3301"), "BCN": ("VY", "Vueling", 16, "VY7741"),
    "LHR": ("AT", "Royal Air Maroc", 8, "AT800"), "FRA": ("AT", "Royal Air Maroc", 10, "AT820"),
    "BRU": ("AT", "Royal Air Maroc", 11, "AT830"), "AMS": ("AT", "Royal Air Maroc", 12, "AT850"),
    "FCO": ("AT", "Royal Air Maroc", 14, "AT950"), "LIS": ("AT", "Royal Air Maroc", 15, "AT980"),
    "IST": ("TK", "Turkish Airlines", 18, "TK618"), "DXB": ("EK", "Emirates", 19, "EK752"),
    "JFK": ("AT", "Royal Air Maroc", 12, "AT200"), "YUL": ("AT", "Royal Air Maroc", 13, "AT208"),
    "DSS": ("AT", "Royal Air Maroc", 20, "AT505"), "ABJ": ("AT", "Royal Air Maroc", 21, "AT525"),
    "RAK": ("AT", "Royal Air Maroc", 6, "AT401"), "AGA": ("AT", "Royal Air Maroc", 17, "AT411"),
    "TNG": ("AT", "Royal Air Maroc", 9, "AT421"), "GVA": ("AT", "Royal Air Maroc", 10, "AT960"),
    # destinations ajoutées (programme élargi ; pas dans l'historique des passagers simulés)
    "LYS": ("AT", "Royal Air Maroc", 9, "AT740"), "MRS": ("AT", "Royal Air Maroc", 11, "AT750"),
    "NCE": ("AT", "Royal Air Maroc", 13, "AT770"), "TLS": ("AT", "Royal Air Maroc", 8, "AT780"),
    "BOD": ("AT", "Royal Air Maroc", 15, "AT790"), "NTE": ("AT", "Royal Air Maroc", 16, "AT796"),
    "BER": ("AT", "Royal Air Maroc", 10, "AT840"), "MUC": ("LH", "Lufthansa", 12, "LH1331"),
    "MXP": ("AT", "Royal Air Maroc", 14, "AT940"), "ZRH": ("LX", "Swiss", 11, "LX2241"),
    "CAI": ("MS", "EgyptAir", 13, "MS848"), "DOH": ("QR", "Qatar Airways", 20, "QR1396"),
    "JED": ("SV", "Saudia", 17, "SV336"), "TUN": ("TU", "Tunisair", 12, "TU852"),
    "NKC": ("AT", "Royal Air Maroc", 18, "AT515"), "BKO": ("AT", "Royal Air Maroc", 19, "AT575"),
    "LOS": ("AT", "Royal Air Maroc", 22, "AT555"), "FEZ": ("AT", "Royal Air Maroc", 7, "AT431"),
    "OUD": ("AT", "Royal Air Maroc", 16, "AT441"),
}
# Fréquences supplémentaires sur les routes les plus demandées (plusieurs vols par jour, heures UTC)
EXTRA_FLIGHTS = [
    ("CDG", "AF", "Air France", 16, "AF1197"), ("CDG", "AT", "Royal Air Maroc", 19, "AT702"),
    ("ORY", "TO", "Transavia", 8, "TO3041"), ("ORY", "AT", "Royal Air Maroc", 20, "AT762"),
    ("MAD", "AT", "Royal Air Maroc", 18, "AT970"), ("BCN", "AT", "Royal Air Maroc", 8, "AT972"),
    ("LHR", "BA", "British Airways", 15, "BA1351"), ("FRA", "LH", "Lufthansa", 15, "LH1321"),
    ("BRU", "AT", "Royal Air Maroc", 19, "AT832"), ("AMS", "AT", "Royal Air Maroc", 18, "AT852"),
    ("IST", "AT", "Royal Air Maroc", 9, "AT610"), ("DXB", "AT", "Royal Air Maroc", 8, "AT278"),
    ("JFK", "AT", "Royal Air Maroc", 22, "AT202"), ("DSS", "AT", "Royal Air Maroc", 9, "AT507"),
    ("RAK", "AT", "Royal Air Maroc", 12, "AT403"), ("RAK", "AT", "Royal Air Maroc", 18, "AT405"),
    ("AGA", "AT", "Royal Air Maroc", 9, "AT413"), ("TNG", "AT", "Royal Air Maroc", 19, "AT423"),
    ("LYS", "AT", "Royal Air Maroc", 18, "AT742"), ("MRS", "AT", "Royal Air Maroc", 19, "AT752"),
]
# Programme quotidien complet : (destination, compagnie IATA, nom, heure UTC, numéro de vol)
SCHEDULE = [(dest, *values) for dest, values in ROUTES.items()] + EXTRA_FLIGHTS
FLIGHT_NUMBERS = [s[4] for s in SCHEDULE]


@dataclass(frozen=True)
class Profile:
    name: str
    weight: float                 # part des passagers
    trips: tuple[int, int]        # nombre de réservations sur 12 mois
    destinations: dict            # destination -> poids
    business_share: float
    lead_days: tuple[int, int]    # délai réservation -> départ
    months: dict | None           # mois -> poids (None = toute l'année)
    weekdays_only: bool = False


PROFILES = [
    Profile("affaires_frequent", 0.18, (8, 20), {"CDG": 4, "LHR": 3, "FRA": 3, "MAD": 2, "BRU": 2, "GVA": 2},
            0.65, (1, 10), None, weekdays_only=True),
    Profile("loisirs_famille", 0.27, (1, 3), {"RAK": 3, "AGA": 3, "IST": 2, "BCN": 2, "LIS": 2, "FCO": 1},
            0.0, (30, 150), {7: 4, 8: 4, 12: 2, 4: 2}),
    Profile("diaspora", 0.25, (2, 4), {"CDG": 3, "ORY": 3, "BRU": 3, "AMS": 2, "MAD": 1, "FCO": 1, "YUL": 1},
            0.05, (20, 90), {6: 2, 7: 4, 8: 4, 12: 2, 3: 1}),
    Profile("premium_long_courrier", 0.10, (2, 6), {"JFK": 3, "DXB": 3, "YUL": 2, "DSS": 1, "ABJ": 1},
            0.55, (10, 60), None),
    Profile("etudiant_petit_budget", 0.20, (1, 4), {"BCN": 3, "MAD": 3, "LIS": 2, "IST": 2, "TNG": 2},
            0.0, (1, 21), {9: 2, 1: 2, 6: 2, 12: 1}),
]


def load_coords() -> dict[str, tuple[float, float]]:
    wanted = {HUB, *ROUTES}
    coords = {}
    path = os.environ.get("SA_AIRPORTS_CSV") or DATA_DIR / "reference" / "airports.csv"
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["iata_code"] in wanted:
                coords[row["iata_code"]] = (float(row["latitude_deg"]), float(row["longitude_deg"]))
    return coords


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def price(distance_km: float, classe: str, lead_days: int, rng: random.Random) -> float:
    """Prix en MAD : distance, classe, et réservation tardive plus chère."""
    base = 600 + 1.1 * distance_km
    if classe == "BUSINESS":
        base *= 3.2
    base *= 1.35 if lead_days < 7 else (1.0 if lead_days < 45 else 0.85)
    return round(base * rng.uniform(0.9, 1.15), 2)


def weighted(rng: random.Random, weights: dict):
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def flight_date(profile: Profile, now: datetime, rng: random.Random) -> datetime:
    for _ in range(50):
        day = now - timedelta(days=rng.randint(1, 365))
        if profile.months and day.month not in profile.months:
            if rng.random() > 0.08:          # quelques voyages hors saison
                continue
        if profile.weekdays_only and day.weekday() >= 5:
            continue
        return day
    return now - timedelta(days=rng.randint(1, 365))


def generate(n_passengers: int, seed: int, now: datetime):
    """Retourne (passagers, vols, réservations, vérité terrain) sans rien écrire."""
    rng = random.Random(seed)
    coords = load_coords()
    distances = {d: haversine_km(coords[HUB], coords[d]) for d in ROUTES}
    passengers, truth, flights, bookings = [], [], {}, []

    def flight_key(dest: str, day: datetime) -> tuple:
        airline, company, hour, number = ROUTES[dest]
        return add_flight(flights, distances, dest, company, hour, number, day)

    profiles = rng.choices(PROFILES, weights=[p.weight for p in PROFILES], k=n_passengers)
    for i, profile in enumerate(profiles, start=1):
        email = f"passager{i:05d}@{SIM_DOMAIN}"
        passengers.append({"nom": f"SIM-{i:05d}", "prenom": "Passager", "email": email,
                           "telephone": f"+2126{i:08d}"[:13]})
        truth.append({"nom": f"SIM-{i:05d}", "profile": profile.name})
        for _ in range(rng.randint(*profile.trips)):
            dest = weighted(rng, profile.destinations)
            day = flight_date(profile, now, rng)
            lead = rng.randint(*profile.lead_days)
            classe = "BUSINESS" if rng.random() < profile.business_share else "ECONOMY"
            key = flight_key(dest, day)
            booked_at = flights[key]["heure_dep"] - timedelta(days=lead, hours=rng.randint(0, 23))
            bookings.append({"email": email, "flight": key, "classe": classe,
                             "siege": f"{rng.randint(1, 38)}{rng.choice('ABCDEF')}",
                             "prix": price(distances[dest], classe, lead, rng),
                             "statut": "CANCELLED" if rng.random() < 0.04 else "CONFIRMED", "created_at": booked_at})
    # Programme des 14 prochains jours (SCHEDULE : un ou plusieurs vols par route et par jour) : source de l'API
    add_schedule(flights, distances, now, 15)
    return passengers, list(flights.values()), bookings, truth


def add_flight(flights: dict, distances: dict, dest: str, company: str, hour: int, number: str, day: datetime) -> tuple:
    dep = day.replace(hour=hour, minute=0, second=0, microsecond=0, tzinfo=None)
    if (number, dep) not in flights:
        duration = timedelta(minutes=int(distances[dest] / 13.5) + 35)   # ~810 km/h + roulage
        flights[(number, dep)] = {"numero_vol": number, "compagnie": company, "aeroport_dep": HUB,
                                  "aeroport_arr": dest, "heure_dep": dep, "heure_arr": dep + duration}
    return (number, dep)


def add_schedule(flights: dict, distances: dict, now: datetime, days: int) -> None:
    for offset in range(days):
        for dest, _, company, hour, number in SCHEDULE:
            add_flight(flights, distances, dest, company, hour, number, now + timedelta(days=offset))


def schedule_only(now: datetime, days: int) -> list[dict]:
    """Programme seul (sans passagers ni réservations) : pour l'élargir ou le prolonger sans toucher l'historique."""
    coords = load_coords()
    distances = {d: haversine_km(coords[HUB], coords[d]) for d in ROUTES}
    flights: dict = {}
    add_schedule(flights, distances, now, days)
    return list(flights.values())


def write_schedule(flights: list[dict]) -> int:
    from psycopg2.extras import execute_values

    with connect() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA_UPGRADE)
        rows = execute_values(cur, "INSERT INTO vols (numero_vol, compagnie, aeroport_dep, aeroport_arr, heure_dep, "
                                   "heure_arr) VALUES %s ON CONFLICT (numero_vol, heure_dep) DO NOTHING RETURNING id",
                              [(f["numero_vol"], f["compagnie"], f["aeroport_dep"], f["aeroport_arr"], f["heure_dep"],
                                f["heure_arr"]) for f in flights], page_size=1000, fetch=True)
    return len(rows)


SCHEMA_UPGRADE = """
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'vols_numero_vol_key') THEN
    ALTER TABLE vols DROP CONSTRAINT vols_numero_vol_key;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'vols_numero_vol_dep_key') THEN
    ALTER TABLE vols ADD CONSTRAINT vols_numero_vol_dep_key UNIQUE (numero_vol, heure_dep);
  END IF;
END $$;
"""


def connect():
    import psycopg2

    load_env()
    host = "postgres" if os.path.exists("/.dockerenv") else "localhost"
    return psycopg2.connect(host=host, port=5432, dbname=os.environ["POSTGRES_DB"],
                            user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"])


def reset(cur) -> None:
    """Supprime les données simulées (Debezium émet des DELETE : Silver les retire aussi)."""
    cur.execute("DELETE FROM reservations WHERE passager_id IN (SELECT id FROM passagers WHERE email LIKE %s)",
                (f"%@{SIM_DOMAIN}",))
    cur.execute("DELETE FROM reservations WHERE vol_id IN (SELECT id FROM vols WHERE numero_vol = ANY(%s) "
                "AND aeroport_dep = %s)", (FLIGHT_NUMBERS, HUB))
    cur.execute("DELETE FROM passagers WHERE email LIKE %s", (f"%@{SIM_DOMAIN}",))
    cur.execute("DELETE FROM vols WHERE numero_vol = ANY(%s) AND aeroport_dep = %s",
                (FLIGHT_NUMBERS, HUB))


def write(passengers, flights, bookings) -> dict:
    from psycopg2.extras import execute_values

    with connect() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA_UPGRADE)
        execute_values(cur, "INSERT INTO passagers (nom, prenom, email, telephone) VALUES %s "
                            "ON CONFLICT (email) DO NOTHING",
                       [(p["nom"], p["prenom"], p["email"], p["telephone"]) for p in passengers])
        execute_values(cur, "INSERT INTO vols (numero_vol, compagnie, aeroport_dep, aeroport_arr, heure_dep, heure_arr) "
                            "VALUES %s ON CONFLICT (numero_vol, heure_dep) DO NOTHING",
                       [(f["numero_vol"], f["compagnie"], f["aeroport_dep"], f["aeroport_arr"], f["heure_dep"],
                         f["heure_arr"]) for f in flights])
        cur.execute("SELECT email, id FROM passagers WHERE email LIKE %s", (f"%@{SIM_DOMAIN}",))
        pid = dict(cur.fetchall())
        cur.execute("SELECT numero_vol, heure_dep, id FROM vols WHERE aeroport_dep = %s", (HUB,))
        vid = {(n, d): i for n, d, i in cur.fetchall()}
        rows = [(pid[b["email"]], vid[b["flight"]], b["classe"], b["siege"], "CONFIRMED", b["prix"], b["created_at"])
                for b in bookings]
        execute_values(cur, "INSERT INTO reservations (passager_id, vol_id, classe, siege, statut, prix, created_at) "
                            "VALUES %s RETURNING id", rows, page_size=1000, fetch=True)
    # Les annulations sont des UPDATE séparés : Debezium les transmet comme des modifications (op = u)
    with connect() as conn, conn.cursor() as cur:
        cancelled = [(pid[b["email"]], vid[b["flight"]]) for b in bookings if b["statut"] == "CANCELLED"]
        for p, v in cancelled:
            cur.execute("UPDATE reservations SET statut = 'CANCELLED' WHERE passager_id = %s AND vol_id = %s", (p, v))
    return {"passagers": len(pid), "vols": len(flights), "reservations": len(rows), "annulations": len(cancelled)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--passengers", type=int, default=600)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--reset", action="store_true", help="supprime d'abord les données simulées")
    p.add_argument("--dry-run", action="store_true", help="génère sans écrire dans PostgreSQL")
    p.add_argument("--schedule-only", action="store_true",
                   help="ajoute seulement les vols du programme (idempotent, historique et passagers inchangés)")
    p.add_argument("--days", type=int, default=15, help="jours de programme avec --schedule-only")
    args = p.parse_args(argv)
    now = datetime.now(timezone.utc)
    if args.schedule_only:
        flights = schedule_only(now, args.days)
        created = 0 if args.dry_run else write_schedule(flights)
        log.info("schedule_written", synthetic=True, routes=len(ROUTES), vols_par_jour=len(SCHEDULE), nouveaux=created)
        print(f"Programme : {len(ROUTES)} routes, {len(SCHEDULE)} vols par jour, {created} vols ajoutés.")
        return 0
    passengers, flights, bookings, truth = generate(args.passengers, args.seed, now)
    if args.dry_run:
        log.info("dry_run", passagers=len(passengers), vols=len(flights), reservations=len(bookings))
        return 0
    if args.reset:
        with connect() as conn, conn.cursor() as cur:
            reset(cur)
    counts = write(passengers, flights, bookings)
    out = DATA_DIR / "processed" / "simulation"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "ground_truth.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["nom", "profile"])
        writer.writeheader()
        writer.writerows(truth)
    log.info("simulation_written", synthetic=True, **counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
