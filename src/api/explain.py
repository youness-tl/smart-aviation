"""Explication locale d'une prédiction de retard (fiche vol du site web).

Le classifieur (HistGradientBoosting) n'expose pas d'importance des variables. On mesure donc, pour CE vol, l'effet de
chaque variable par occlusion : on remplace sa valeur par une valeur de référence et on regarde de combien la
probabilité change.
  - variables numériques : médiane d'entraînement (statistics_ du SimpleImputer, stockée dans le pipeline)
  - groupes météo : « clair » ; compagnie : catégorie inconnue (le one-hot la code « autre »)
effet > 0 : la variable AUGMENTE le risque de ce vol par rapport à un vol « typique ».
C'est une explication approchée (les variables sont traitées une à une, sans interactions), affichée comme telle.
"""
from __future__ import annotations

import pandas as pd

from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

LABELS = {
    "dep_hour_local": "Heure de départ (locale)", "dep_dow": "Jour de la semaine", "dep_month": "Mois",
    "distance_km": "Distance", "avg_dep_delay_7d_origin": "Retards récents à l'aéroport de départ (7 j)",
    "avg_delay_7d_route": "Retards récents sur la route (7 j)",
    "cancellation_rate_7d_airline": "Annulations récentes de la compagnie (7 j)",
    "traffic_index": "Trafic à l'aéroport à cette heure",
    "dep_wind_speed_kmh": "Vent au départ", "dep_wind_gusts_kmh": "Rafales au départ",
    "dep_precipitation_mm": "Pluie au départ", "dep_snowfall_cm": "Neige au départ",
    "dep_cloud_cover_pct": "Nuages au départ", "arr_wind_speed_kmh": "Vent à l'arrivée",
    "arr_wind_gusts_kmh": "Rafales à l'arrivée", "arr_precipitation_mm": "Pluie à l'arrivée",
    "arr_snowfall_cm": "Neige à l'arrivée", "arr_cloud_cover_pct": "Nuages à l'arrivée",
    "airline_iata": "Compagnie", "dep_weather_group": "Météo au départ", "arr_weather_group": "Météo à l'arrivée",
}
CATEGORICAL_BASELINE = {"dep_weather_group": "clair", "arr_weather_group": "clair", "airline_iata": "__autre__"}


def reference_values(model) -> dict:
    """Valeurs de référence lues dans le pipeline (ColumnTransformer en première étape)."""
    preprocess = model[0]
    medians = preprocess.named_transformers_["num"].statistics_
    ref = {c: float(v) for c, v in zip(NUMERIC_FEATURES, medians)}
    ref.update(CATEGORICAL_BASELINE)
    return ref


def explain(model, X: pd.DataFrame, top: int = 6, min_effect: float = 0.005) -> list[dict]:
    """X : une ligne validée. Retourne les variables à l'effet le plus fort (en points de probabilité)."""
    ref = reference_values(model)
    base = float(model.predict_proba(X)[:, 1][0])
    variants, names = [], []
    for col in NUMERIC_FEATURES + CATEGORICAL_FEATURES:
        value = X[col].iloc[0]
        if col not in ref or (pd.notna(value) and value == ref[col]):
            continue
        variant = X.copy()
        variant[col] = ref[col]
        variants.append(variant)
        names.append(col)
    if not variants:
        return []
    probas = model.predict_proba(pd.concat(variants, ignore_index=True))[:, 1]   # un seul appel au modèle
    out = []
    for col, p in zip(names, probas):
        effect = base - float(p)
        if abs(effect) >= min_effect:
            value = X[col].iloc[0]
            out.append({"feature": col, "label": LABELS.get(col, col),
                        "value": None if pd.isna(value) else (value if isinstance(value, str) else round(float(value), 2)),
                        "reference": ref[col] if isinstance(ref[col], str) else round(ref[col], 2),
                        "effect": round(effect, 4)})
    return sorted(out, key=lambda e: -abs(e["effect"]))[:top]
