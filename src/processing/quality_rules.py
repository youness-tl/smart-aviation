"""Règles de qualité Silver, définies une seule fois (sans dépendance).

Elles sont appliquées :
- par Spark ligne à ligne dans silver_layer.py (les lignes invalides partent en quarantaine) ;
- par Pandera dans schema_validator.py (contrôle d'un DataFrame pandas, ex. avant l'entraînement).

ranges  : bornes incluses ; une valeur nulle est acceptée sauf si la colonne est dans required.
allowed : valeurs autorisées ; une valeur nulle est acceptée sauf si la colonne est dans required.
"""

BTS_FLIGHTS = {
    "required": ["flight_date", "airline_iata", "flight_number", "dep_iata", "arr_iata", "crs_dep_hhmm",
                 "cancelled", "diverted"],
    # Les retards négatifs (départ en avance) sont VALIDES
    "ranges": {"dep_delay": (-120, 1800), "distance_miles": (1, 6000)},
    "allowed": {"cancellation_code": ["A", "B", "C", "D"], "cancelled": [0, 1], "diverted": [0, 1]},
}

AIRLABS_FLIGHTS = {
    "required": ["flight_iata", "dep_iata", "ingested_at"],
    "ranges": {"dep_delayed": (0, 1800), "arr_delayed": (0, 1800)},
    "allowed": {"status": ["scheduled", "active", "landed", "cancelled", "diverted"]},
}

WEATHER_HOURLY = {
    "required": ["airport_iata", "obs_time_utc"],
    "ranges": {
        "temperature_2m": (-90, 60), "precipitation": (0, 500), "snowfall": (0, 100),
        "wind_speed_10m": (0, 400), "wind_gusts_10m": (0, 500), "wind_direction_10m": (0, 360),
        "cloud_cover": (0, 100), "pressure_msl": (850, 1100), "weather_code": (0, 99),
    },
    "allowed": {},
}

SENSOR_READINGS = {
    "required": ["event_id", "aircraft_id", "sensor_type", "value", "reading_ts"],
    "ranges": {},  # une valeur hors seuils est une anomalie à détecter, pas une donnée invalide
    "allowed": {"sensor_type": ["TEMPERATURE", "VIBRATION", "PRESSION"]},
}

RULES = {
    "flights_bts": BTS_FLIGHTS,
    "flights_live": AIRLABS_FLIGHTS,
    "weather_hourly": WEATHER_HOURLY,
    "weather_live": WEATHER_HOURLY,
    "sensor_readings": SENSOR_READINGS,
}


def violation_labels(rules: dict) -> list[str]:
    """Libellés des motifs de quarantaine possibles (utiles pour les tests et la documentation)."""
    labels = [f"{c}_missing" for c in rules["required"]]
    labels += [f"{c}_out_of_range" for c in rules["ranges"]]
    labels += [f"{c}_not_allowed" for c in rules["allowed"]]
    return labels
