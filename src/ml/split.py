"""Découpage TEMPOREL train / test (sans dépendance, partagé par scikit-learn et Spark MLlib).

Le test est toujours la période la plus récente : un découpage aléatoire mélangerait des vols du même jour
dans les deux jeux, et les moyennes glissantes feraient fuir l'information du test vers l'entraînement.
- au moins 6 mois de données : test = les 2 derniers mois (61 jours) ;
- moins (ex. un seul mois de test) : test = les 7 derniers jours.
"""
from datetime import date, timedelta


def test_days(min_date: date, max_date: date) -> int:
    return 61 if (max_date - min_date).days >= 180 else 7


def split_date(min_date: date, max_date: date) -> date:
    """Premier jour du jeu de test : les vols avant cette date servent à l'entraînement."""
    return max_date - timedelta(days=test_days(min_date, max_date) - 1)


def validation_date(min_date: date, first_test_day: date) -> date:
    """Dans l'entraînement, les derniers ~15 % des jours servent de validation (choix du seuil de décision)."""
    span = (first_test_day - min_date).days
    return first_test_day - timedelta(days=max(2, round(span * 0.15)))
