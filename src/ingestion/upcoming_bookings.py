"""Réservations À VENIR pour les passagers simulés (DONNÉES SYNTHÉTIQUES).

Le simulateur de la Phase 6 (booking_simulator) crée l'HISTORIQUE des 12 derniers mois : il sert à la segmentation et
aux recommandations, et aucun de ces voyages n'est dans le futur. Les notifications de risque de retard ont besoin de
clients qui VONT voyager : ce script réserve, pour N passagers, un vol du programme des prochains jours.

- passagers 1, 2 et 3 (comptes de démonstration) : un vol dans les 48 h, pour voir tout de suite leurs notifications
- autres : passagers simulés tirés au hasard (--seed), vol dans les --days prochains jours
- idempotent : un passager qui a déjà une réservation à venir n'en reçoit pas d'autre
- prix et sièges comme l'assistant (src/api/booking.py) ; les écritures passent par PostgreSQL (Debezium les capte)

Lancement (dans le conteneur de l'API) : python -m src.ingestion.upcoming_bookings [--passengers 150] [--days 7]
"""
import argparse
import random
import sys
from datetime import datetime, timedelta, timezone

from src.api import booking, db
from src.ingestion.common import get_logger

log = get_logger("upcoming_bookings")
DEMO_PASSENGERS = (1, 2, 3)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--passengers", type=int, default=150, help="passagers simulés à faire voyager")
    p.add_argument("--days", type=int, default=7, help="départs dans les N prochains jours")
    p.add_argument("--seed", type=int, default=7)
    args = p.parse_args(argv)

    rng = random.Random(args.seed)
    now = datetime.now(timezone.utc)
    start = (now + timedelta(hours=3)).replace(tzinfo=None)
    with db.cursor() as cur:
        cur.execute("""SELECT id, numero_vol, aeroport_arr, heure_dep FROM vols
                       WHERE aeroport_dep = %s AND statut <> 'CANCELLED' AND heure_dep BETWEEN %s AND %s
                       ORDER BY heure_dep""", (booking.HUB, start, start + timedelta(days=args.days)))
        flights = cur.fetchall()
        cur.execute("""SELECT DISTINCT r.passager_id FROM reservations r JOIN vols v ON v.id = r.vol_id
                       WHERE r.statut = 'CONFIRMED' AND v.heure_dep > %s""", (now.replace(tzinfo=None),))
        travelling = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT id FROM passagers WHERE email LIKE %s ORDER BY id", ("%@sim.example.com",))
        simulated = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT id FROM passagers WHERE id = ANY(%s)", (list(DEMO_PASSENGERS),))
        demo = [r[0] for r in cur.fetchall()]
    if not flights:
        log.error("no_flights", detail="programme vide : lancer booking_simulator (Phase 6)")
        return 1

    soon = [f for f in flights if f[3] <= start + timedelta(hours=48)] or flights
    chosen = [(pid, rng.choice(soon)) for pid in demo if pid not in travelling]
    pool = [pid for pid in simulated if pid not in travelling]
    for pid in rng.sample(pool, min(args.passengers, len(pool))):
        chosen.append((pid, rng.choice(flights)))

    created = 0
    with db.cursor() as cur:
        for pid, (vol_id, flight, dest, dep) in chosen:
            cur.execute("SELECT siege FROM reservations WHERE vol_id = %s AND statut = 'CONFIRMED' AND siege IS NOT NULL",
                        (vol_id,))
            classe = "BUSINESS" if rng.random() < 0.15 else "ECONOMY"
            seat = booking.free_seat({r[0] for r in cur.fetchall()}, classe, seed=vol_id * 1000 + pid)
            if seat is None:
                continue
            cur.execute("""INSERT INTO reservations (passager_id, vol_id, classe, siege, statut, prix)
                           VALUES (%s, %s, %s, %s, 'CONFIRMED', %s)""",
                        (pid, vol_id, classe, seat, booking.price(dest, classe, dep.replace(tzinfo=timezone.utc), now)))
            created += 1
    log.info("upcoming_bookings_created", created=created, already_travelling=len(travelling), flights=len(flights))
    print(f"{created} réservations à venir créées ({len(travelling)} passagers avaient déjà un voyage prévu).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
