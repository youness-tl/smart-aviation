"""Comptes clients : mots de passe, préférences, limitation des essais ; préférences appliquées à la réservation."""
from datetime import datetime

import pytest

from src.api import auth, booking


def test_password_hash_roundtrip_and_salt():
    h1, h2 = auth.hash_password("Secret123"), auth.hash_password("Secret123")
    assert h1 != h2 and h1.startswith("scrypt$")          # sel aléatoire : deux empreintes différentes
    assert auth.verify_password("Secret123", h1) and auth.verify_password("Secret123", h2)
    assert not auth.verify_password("secret123", h1)
    assert "Secret123" not in h1


@pytest.mark.parametrize("stored", ["", "md5$x", "scrypt$1$2", "scrypt$a$b$c$d$e"])
def test_verify_rejects_malformed_hashes(stored):
    assert auth.verify_password("x", stored) is False


@pytest.mark.parametrize("pw,ok", [("court1", False), ("seulementdeslettres", False), ("12345678", False),
                                   ("Voyage2026", True), ("x" * 129 + "1", False)])
def test_password_rules(pw, ok):
    assert (auth.password_problem(pw) is None) is ok


def test_password_cannot_be_the_email():
    assert auth.password_problem("ali1@x.ma", "ALI1@x.ma")


def test_clean_preferences_keeps_only_known_values():
    prefs = auth.clean_preferences({"classe": "BUSINESS", "siege": "plafond", "repas": "halal", "notifications": "oui",
                                    "admin": True})
    assert prefs == {"classe": "BUSINESS", "siege": "indifferent", "repas": "halal", "notifications": True}


def test_throttle_blocks_after_five_failures_then_expires():
    t = auth.Throttle()
    for _ in range(auth.MAX_FAILS):
        assert not t.blocked("a@b.c", now=100.0)
        t.failure("a@b.c", now=100.0)
    assert t.blocked("a@b.c", now=101.0)
    assert not t.blocked("a@b.c", now=100.0 + auth.LOCK_S + 1)
    t.success("a@b.c")
    assert not t.blocked("a@b.c", now=101.0)


def test_token_hash_is_sha256_hex():
    assert len(auth.token_hash("abc")) == 64 and auth.token_hash("abc") != auth.token_hash("abd")


# ---------------------------------------------------------------- préférences et assistant
NOW = datetime(2026, 12, 10, 12, 0)


@pytest.mark.parametrize("side,cols", [("fenetre", "AF"), ("couloir", "CD")])
def test_free_seat_follows_preference(side, cols):
    for seed in range(20):
        assert booking.free_seat(set(), "ECONOMY", seed, side)[-1] in cols


def test_free_seat_falls_back_when_side_is_full():
    taken = {f"{r}{c}" for r in range(1, 5) for c in "AF"}
    assert booking.free_seat(taken, "BUSINESS", 1, "fenetre")[-1] in "BCDE"


def test_class_written_in_message_is_explicit():
    assert booking.detect("un billet pour Paris en classe affaires", NOW).classe_explicit
    assert booking.detect("un billet pour Paris en économie", NOW).classe_explicit
    assert not booking.detect("un billet pour Paris", NOW).classe_explicit


@pytest.mark.parametrize("msg", ["Mes réservations", "mes prochains voyages", "Quels sont mes billets ?", "mon voyage"])
def test_my_trips_intent(msg):
    assert booking.detect(msg, NOW).kind == "trips"


@pytest.mark.parametrize("msg", ["Mon vol AT700 est-il retardé ?", "mon vol a du retard", "annuler ma réservation SA-12",
                                 "je veux réserver mon billet pour Paris"])
def test_not_my_trips(msg):
    intent = booking.detect(msg, NOW)
    assert intent is None or intent.kind != "trips"
