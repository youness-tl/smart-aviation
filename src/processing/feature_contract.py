"""Contrat du jeu de features Gold (sans dépendance) : partagé par gold_layer, schema_validator,
l'entraînement (Phase 4) et l'API (Phase 6)."""

NUMERIC_FEATURES = [
    "dep_hour_local", "dep_dow", "dep_month", "distance_km",
    "avg_dep_delay_7d_origin", "avg_delay_7d_route", "cancellation_rate_7d_airline", "traffic_index",
    "dep_wind_speed_kmh", "dep_wind_gusts_kmh", "dep_precipitation_mm", "dep_snowfall_cm", "dep_cloud_cover_pct",
    "arr_wind_speed_kmh", "arr_wind_gusts_kmh", "arr_precipitation_mm", "arr_snowfall_cm", "arr_cloud_cover_pct",
]
CATEGORICAL_FEATURES = ["airline_iata", "dep_weather_group", "arr_weather_group"]
FEATURE_COLUMNS = NUMERIC_FEATURES + CATEGORICAL_FEATURES
TARGET_COLUMNS = ["is_delayed", "delay_minutes", "delay_cause"]
# Identifiants de traçabilité (jamais utilisés comme features)
ID_COLUMNS = ["flight_date", "flight_number", "dep_iata", "arr_iata", "sched_dep_utc"]
# Interdits en feature : identité d'aéroport et informations connues seulement après le départ
FORBIDDEN_FEATURES = {"dep_iata", "arr_iata", "dep_time", "arr_time", "taxi_out", "dep_delay", "arr_delay",
                      "carrier_delay", "weather_delay", "nas_delay", "security_delay", "late_aircraft_delay"}
