"""Réservation de billets par l'assistant : détection des demandes, dates, prix, sièges (sans base de données)."""
from datetime import date, datetime, timezone

import pytest

from src.api import booking as bk

NOW = datetime(2026, 12, 9, 20, 0, tzinfo=bk.HUB_TZ)   # mercredi soir à Casablanca


@pytest.mark.parametrize("message,kind,dests,day,classe,flight", [
    ("je veux prondre une ticket", "search", [], None, "ECONOMY", None),       # faute de frappe de l'utilisateur
    ("Je veux un billet pour Paris demain", "search", ["CDG", "ORY"], date(2026, 12, 10), "ECONOMY", None),
    ("Un billet pour Dubaï en classe affaires", "search", ["DXB"], None, "BUSINESS", None),
    ("Un vol pour Montréal le 20/12", "search", ["YUL"], date(2026, 12, 20), "ECONOMY", None),
    ("je veux aller à Dakar vendredi", "search", ["DSS"], date(2026, 12, 11), "ECONOMY", None),
    ("acheter un billet pour Londres le 15", "search", ["LHR"], date(2026, 12, 15), "ECONOMY", None),
    ("Réserver le vol AT700 du 2026-12-10", "book", [], date(2026, 12, 10), "ECONOMY", "AT700"),
    ("Réserver le vol EK752 du 2026-12-11 en classe affaires", "book", [], date(2026, 12, 11), "BUSINESS", "EK752"),
])
def test_detect_booking_requests(message, kind, dests, day, classe, flight):
    i = bk.detect(message, NOW)
    assert (i.kind, i.destinations, i.day, i.classe, i.flight) == (kind, dests, day, classe, flight)


def test_detect_cancellation():
    assert bk.detect("annuler ma réservation SA-000123", NOW).booking_id == 123
    assert bk.detect("annuler mon billet AT700", NOW).flight == "AT700"


@pytest.mark.parametrize("message", [
    "Mon vol AT700 est-il retardé ?",
    "Mon vol a 4 heures de retard, ai-je droit à une indemnisation ?",
    "Ma valise est arrivée abîmée, que faire ?",
    "Quelles destinations me recommandez-vous ?",
    "J'ai réservé le vol AT700, il part à quelle heure ?",
    "mon vol a été annulé, quels sont mes droits ?",
    "mon vol pour Paris part quand ?",
    "Bonjour",
])
def test_other_questions_stay_with_the_rag_assistant(message):
    assert bk.detect(message, NOW) is None


def test_flight_code_never_matches_a_year():
    assert bk.detect("Réserver le vol du 2026-12-10", NOW).kind == "search"


@pytest.mark.parametrize("text,expected", [
    ("aujourd'hui", date(2026, 12, 9)), ("après-demain", date(2026, 12, 11)), ("le 3", date(2027, 1, 3)),
    ("le 05/01", date(2027, 1, 5)), ("31/02", None), ("sans date", None), ("2027-01-02", date(2027, 1, 2)),
])
def test_parse_day(text, expected):
    assert bk.parse_day(text, NOW.date()) == expected


def test_price_follows_simulator_formula():
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    soon, later = datetime(2026, 12, 10, tzinfo=timezone.utc), datetime(2027, 1, 20, tzinfo=timezone.utc)
    eco = bk.price("CDG", "ECONOMY", soon, now)
    assert bk.price("CDG", "BUSINESS", soon, now) == pytest.approx(eco * 3.2, rel=1e-3)
    assert bk.price("CDG", "ECONOMY", later, now) < eco                     # réserver tôt coûte moins cher
    assert bk.price("JFK", "ECONOMY", soon, now) > eco                      # plus loin, plus cher


def test_free_seat_respects_class_and_taken_seats():
    seat = bk.free_seat(set(), "BUSINESS", seed=1)
    assert int(seat[:-1]) <= 4
    taken = {f"{r}{c}" for r in range(5, 39) for c in "ABCDEF"} - {"12C"}
    assert bk.free_seat(taken, "ECONOMY", seed=1) == "12C"
    assert bk.free_seat(taken | {"12C"}, "ECONOMY", seed=1) is None         # vol complet


def test_handle_ignores_non_booking_messages():
    assert bk.handle(1, "Ma valise est arrivée abîmée", predict_fn=None) is None


def test_schedule_has_several_flights_per_day_and_unique_numbers():
    from src.ingestion import booking_simulator as sim

    assert len(set(sim.FLIGHT_NUMBERS)) == len(sim.FLIGHT_NUMBERS)
    assert set(sim.ROUTES) == set(bk.DESTINATIONS)          # chaque route est réservable dans l'assistant
    per_route = {}
    for dest, *_ in sim.SCHEDULE:
        per_route[dest] = per_route.get(dest, 0) + 1
    assert per_route["CDG"] >= 3 and per_route["RAK"] >= 3 and len(sim.ROUTES) >= 39


def test_new_destinations_are_understood():
    assert bk.detect("Je veux un billet pour Lyon", datetime(2026, 12, 10, 12)).destinations == ["LYS"]
    assert bk.find_destinations("un vol pour Le Caire puis Doha") == ["CAI", "DOH"]
