"""Notifications de risque de retard envoyées par l'assistant : niveaux, nom affiché, texte du message."""
import pytest

from src.api import notifier as nt


@pytest.mark.parametrize("p,level", [(0.0, "faible"), (0.299, "faible"), (0.3, "modere"), (0.599, "modere"),
                                     (0.6, "eleve"), (1.0, "eleve")])
def test_risk_level_matches_the_gauge(p, level):
    assert nt.risk_level(p) == level


def test_display_name_keeps_simulated_passengers_anonymous():
    assert nt.display_name("Alice", "Martin") == "Alice"
    assert nt.display_name("Passager", "SIM-00001") == "cher passager"
    assert nt.display_name(None, None) == "cher passager"


def pred(p, delayed=0, minutes=0):
    return {"probability": p, "is_delayed": delayed, "delay_minutes_predicted": minutes, "delay_minutes_if_delayed": 35}


def test_compose_low_risk():
    text = nt.compose("Alice", "IB3301", "Madrid", "11/12/2026 à 09:00", pred(0.23))
    assert "Alice" in text and "IB3301" in text and "Madrid" in text and "11/12/2026 à 09:00" in text
    assert "faible (23%)" in text and "pas un statut officiel" in text


def test_compose_moderate_risk_says_what_the_model_decided():
    assert "un retard reste possible" in nt.compose("Bob", "AT700", "Paris", "x", pred(0.45, delayed=0))
    assert "retard probable" in nt.compose("Bob", "AT700", "Paris", "x", pred(0.55, delayed=1))


def test_compose_high_risk_gives_estimated_minutes():
    text = nt.compose("Bob", "AT700", "Paris", "x", pred(0.72, delayed=1, minutes=48))
    assert "élevé (72%)" in text and "48 min" in text and "correspondances" in text


def test_idempotency_key_changes_only_with_the_level():
    # même réservation, même niveau -> même clé (pas de doublon) ; niveau différent -> nouvelle notification
    keys = {f"risque:{12}:{nt.risk_level(p)}" for p in (0.31, 0.45, 0.59)}
    assert keys == {"risque:12:modere"}
    assert f"risque:12:{nt.risk_level(0.65)}" not in keys
