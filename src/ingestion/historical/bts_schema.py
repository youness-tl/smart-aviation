"""Schéma standard BTS (dictionnaire des données, section 17.1) et correspondance des noms de colonnes.

Sans dépendance (utilisable par pandas sur l'hôte et par Spark dans le conteneur).
"""

STANDARD_COLUMNS = [
    "FL_DATE", "OP_CARRIER", "OP_CARRIER_FL_NUM", "ORIGIN", "DEST",
    "CRS_DEP_TIME", "CRS_ARR_TIME", "DEP_TIME", "ARR_TIME", "DEP_DELAY", "ARR_DELAY",
    "CANCELLED", "CANCELLATION_CODE", "DIVERTED", "DISTANCE",
    "CARRIER_DELAY", "WEATHER_DELAY", "NAS_DELAY", "SECURITY_DELAY", "LATE_AIRCRAFT_DELAY",
]

NUMERIC_COLUMNS = {
    "OP_CARRIER_FL_NUM": "int", "DEP_DELAY": "double", "ARR_DELAY": "double",
    "CANCELLED": "int", "DIVERTED": "int", "DISTANCE": "double",
    "CARRIER_DELAY": "double", "WEATHER_DELAY": "double", "NAS_DELAY": "double",
    "SECURITY_DELAY": "double", "LATE_AIRCRAFT_DELAY": "double",
}

# Synonymes connus -> nom standard
# TranStats "Reporting Carrier On-Time Performance" (CamelCase) et Kaggle "Flight Delay and Cancellation 2019-2023"
ALIASES = {
    "FL_DATE": ["FL_DATE", "FlightDate"],
    "OP_CARRIER": ["OP_CARRIER", "OP_UNIQUE_CARRIER", "Reporting_Airline", "IATA_CODE_Reporting_Airline", "AIRLINE_CODE"],
    "OP_CARRIER_FL_NUM": ["OP_CARRIER_FL_NUM", "Flight_Number_Reporting_Airline", "FL_NUMBER"],
    "ORIGIN": ["ORIGIN", "Origin"],
    "DEST": ["DEST", "Dest"],
    "CRS_DEP_TIME": ["CRS_DEP_TIME", "CRSDepTime"],
    "CRS_ARR_TIME": ["CRS_ARR_TIME", "CRSArrTime"],
    "DEP_TIME": ["DEP_TIME", "DepTime"],
    "ARR_TIME": ["ARR_TIME", "ArrTime"],
    "DEP_DELAY": ["DEP_DELAY", "DepDelay"],
    "ARR_DELAY": ["ARR_DELAY", "ArrDelay"],
    "CANCELLED": ["CANCELLED", "Cancelled"],
    "CANCELLATION_CODE": ["CANCELLATION_CODE", "CancellationCode"],
    "DIVERTED": ["DIVERTED", "Diverted"],
    "DISTANCE": ["DISTANCE", "Distance"],
    "CARRIER_DELAY": ["CARRIER_DELAY", "CarrierDelay", "DELAY_DUE_CARRIER"],
    "WEATHER_DELAY": ["WEATHER_DELAY", "WeatherDelay", "DELAY_DUE_WEATHER"],
    "NAS_DELAY": ["NAS_DELAY", "NASDelay", "DELAY_DUE_NAS"],
    "SECURITY_DELAY": ["SECURITY_DELAY", "SecurityDelay", "DELAY_DUE_SECURITY"],
    "LATE_AIRCRAFT_DELAY": ["LATE_AIRCRAFT_DELAY", "LateAircraftDelay", "DELAY_DUE_LATE_AIRCRAFT"],
}


def resolve_columns(source_columns: list[str]) -> dict[str, str]:
    """Retourne {nom_standard: nom_dans_le_fichier}. Lève ValueError si une colonne manque."""
    available = {c.strip().strip('"') for c in source_columns}
    mapping, missing = {}, []
    for std, candidates in ALIASES.items():
        found = next((c for c in candidates if c in available), None)
        if found is None:
            missing.append(std)
        else:
            mapping[std] = found
    if missing:
        raise ValueError(f"colonnes BTS introuvables : {missing}")
    return mapping
