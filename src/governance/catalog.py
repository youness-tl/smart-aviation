"""Catalogue de métadonnées de la plateforme (gouvernance).

Deux parties, réunies par load() (API GET /catalog, page « Gouvernance » du site) :
1. Métadonnées MÉTIER, définies ici (une entrée par jeu de données) : couche, description, responsable (rôle du
   trinôme), sensibilité, colonnes personnelles et mesure RGPD appliquée, durée de conservation, contrôle qualité,
   jeux amont (lignage) et tâche Airflow qui le produit.
2. Métadonnées TECHNIQUES, collectées automatiquement :
   - tables Delta (Bronze, Silver, Gold) par le job Spark src/governance/build_catalog.py : schéma, nombre de lignes,
     version Delta, dernière opération, partitions -> data/governance/catalog_technique.json ;
   - tables PostgreSQL par l'API (information_schema) au moment de la lecture.
Le lignage (arêtes amont -> aval) est déduit du champ `upstream`.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

# sans dépendance (le module est aussi importé par le job Spark build_catalog.py)
DATA_DIR = Path(os.environ.get("SA_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
TECH_FILE = DATA_DIR / "governance" / "catalog_technique.json"

ROLES = {
    "ingestion": "Ingestion, lakehouse et qualité",
    "ml": "Analytics et ML",
    "gouvernance": "Orchestration, visualisation et gouvernance",
}
SENSITIVITY = {
    "publique": "données ouvertes ou agrégées, sans personne identifiable",
    "interne": "données techniques de la plateforme",
    "personnelle": "données à caractère personnel (RGPD) : accès restreint, droits des personnes applicables",
    "pseudonymisee": "identifiant technique sans identité directe (nom, e-mail effacés ou absents)",
}


def ds(name, layer, location, description, owner, *, fmt="delta", sensitivity="publique", pii=None, rgpd=None,
       retention="illimitée (données ouvertes)", quality=None, upstream=(), produced_by=None, tags=()):
    return {"name": name, "layer": layer, "location": location, "format": fmt, "description": description,
            "owner": ROLES[owner], "sensitivity": sensitivity, "pii_columns": pii or [], "rgpd_measure": rgpd,
            "retention": retention, "quality": quality, "upstream": list(upstream), "produced_by": produced_by,
            "tags": list(tags)}


DATASETS = [
    # ---------------------------------------------------------------- sources
    ds("source.bts", "source", "transtats.bts.gov (fichiers CSV)",
       "Vols intérieurs américains (BTS On-Time Performance) : horaires, retards et causes.", "ingestion",
       fmt="csv", tags=["batch", "historique"]),
    ds("source.open_meteo", "source", "api.open-meteo.com", "Météo horaire des aéroports (archives et prévisions).",
       "ingestion", fmt="api", tags=["batch", "flux"]),
    ds("source.airlabs", "source", "airlabs.co /schedules", "Départs réels de Casablanca (statut, retard annoncé).",
       "ingestion", fmt="api", tags=["flux", "temps réel"]),
    ds("source.postgres_reservations", "source", "PostgreSQL : passagers, vols, reservations",
       "Base opérationnelle du site (comptes, réservations) captée en CDC par Debezium.", "ingestion",
       fmt="postgresql", sensitivity="personnelle",
       pii=["passagers.nom", "passagers.prenom", "passagers.email", "passagers.telephone"],
       rgpd="droit d'accès (export JSON) et d'effacement (pseudonymisation de la fiche) depuis « Mon espace »",
       retention="durée du compte ; réservations passées : 10 ans (pièces comptables), sans identité après effacement",
       tags=["cdc", "temps réel"]),
    # ---------------------------------------------------------------- Bronze
    ds("bronze.bts_flights", "bronze", "s3a://bronze/bts_flights", "Vols BTS bruts, tels que reçus, + ingestion_ts "
       "et fichier source.", "ingestion", upstream=["source.bts"], produced_by="bronze_batch",
       retention="5 ans (rejeu possible)", tags=["batch"]),
    ds("bronze.weather_hourly", "bronze", "s3a://bronze/weather_hourly", "Météo horaire brute (archives Open-Meteo).",
       "ingestion", upstream=["source.open_meteo"], produced_by="bronze_batch", tags=["batch"]),
    ds("bronze.ref_airports", "bronze", "s3a://bronze/ref_airports", "Référentiel des aéroports (OurAirports) : "
       "code IATA, fuseau horaire, coordonnées.", "ingestion", produced_by="bronze_batch", tags=["référentiel"]),
    ds("bronze.stream_flights_raw", "bronze", "s3a://bronze/stream_flights_raw", "Messages Kafka flights-raw "
       "(vols en temps réel) + topic, partition, offset, horodatage.", "ingestion", upstream=["source.airlabs"],
       produced_by="stream_bronze", retention="90 jours", tags=["flux"]),
    ds("bronze.stream_weather", "bronze", "s3a://bronze/stream_weather", "Messages Kafka weather (météo temps réel).",
       "ingestion", upstream=["source.open_meteo"], produced_by="stream_bronze", retention="90 jours", tags=["flux"]),
    ds("bronze.stream_sensors", "bronze", "s3a://bronze/stream_sensors", "Messages Kafka sensors (capteurs avion "
       "simulés).", "ingestion", produced_by="stream_bronze", retention="90 jours", tags=["flux", "simulation"]),
    ds("bronze.stream_bookings_cdc", "bronze", "s3a://bronze/stream_bookings_cdc", "Événements Debezium (CDC) des "
       "tables passagers, vols, reservations : ligne JSON brute + opération.", "ingestion",
       sensitivity="personnelle", pii=["payload (nom, prénom des passagers ; e-mail et téléphone exclus par Debezium)"],
       rgpd="purge des événements d'une personne effacée (src/governance/rgpd_purge.py : DELETE + VACUUM 7 j)",
       retention="événements passagers : purgés à l'effacement ; VACUUM après 7 jours", upstream=[
           "source.postgres_reservations"], produced_by="stream_bronze", tags=["cdc", "flux"]),
    # ---------------------------------------------------------------- Silver
    ds("silver.flights_bts", "silver", "s3a://silver/flights_bts", "Vols BTS typés, heures en UTC, dédupliqués "
       "(MERGE), conformes aux règles qualité.", "ingestion", upstream=["bronze.bts_flights", "bronze.ref_airports"],
       produced_by="silver_batch", quality="Great Expectations : flights_bts (entrée >= 95 %, sortie 100 %, clé unique)",
       tags=["batch"]),
    ds("silver.weather_hourly", "silver", "s3a://silver/weather_hourly", "Météo horaire typée et contrôlée.",
       "ingestion", upstream=["bronze.weather_hourly"], produced_by="silver_batch",
       quality="Great Expectations : weather_hourly", tags=["batch"]),
    ds("silver.flights_live", "silver", "s3a://silver/flights_live", "Vols temps réel, dernier état par vol.",
       "ingestion", upstream=["bronze.stream_flights_raw"], produced_by="stream_silver",
       quality="Great Expectations : flights_live (journalisé par micro-batch)", tags=["flux"]),
    ds("silver.weather_live", "silver", "s3a://silver/weather_live", "Météo temps réel, dernier relevé.",
       "ingestion", upstream=["bronze.stream_weather"], produced_by="stream_silver",
       quality="Great Expectations : weather_live", tags=["flux"]),
    ds("silver.sensor_readings", "silver", "s3a://silver/sensor_readings", "Mesures capteurs dédupliquées.",
       "ingestion", upstream=["bronze.stream_sensors"], produced_by="stream_silver",
       quality="Great Expectations : sensor_readings", tags=["flux"]),
    ds("silver.bookings_passagers", "silver", "s3a://silver/bookings_passagers", "État courant des passagers "
       "(CDC) : identifiant, date de création et nom de code des passagers simulés (sim_ref).", "ingestion",
       sensitivity="pseudonymisee",
       rgpd="minimisation : nom, prénom, e-mail et téléphone ne sont pas copiés dans Silver",
       retention="durée du compte", upstream=["bronze.stream_bookings_cdc"], produced_by="stream_silver",
       tags=["cdc"]),
    ds("silver.bookings_reservations", "silver", "s3a://silver/bookings_reservations", "État courant des "
       "réservations (CDC).", "ingestion", sensitivity="pseudonymisee", upstream=["bronze.stream_bookings_cdc"],
       produced_by="stream_silver", retention="10 ans (comptabilité)", tags=["cdc"]),
    ds("silver.bookings_vols", "silver", "s3a://silver/bookings_vols", "État courant des vols du site (CDC).",
       "ingestion", upstream=["bronze.stream_bookings_cdc"], produced_by="stream_silver", tags=["cdc"]),
    # ---------------------------------------------------------------- Gold
    ds("gold.features_ml", "gold", "s3a://gold/features_ml", "Jeu de features du classifieur de retard "
       "(agrégats 7 jours, météo, trafic) ; manifeste SHA-256 enregistré dans MLflow.", "ml",
       upstream=["silver.flights_bts", "silver.weather_hourly"], produced_by="gold",
       quality="Pandera (schéma Gold) avant l'entraînement", tags=["ml"]),
    ds("gold.cube_retards", "gold", "s3a://gold/cube_retards", "Cube analytique Spark SQL (GROUP BY CUBE) : "
       "retards et annulations sur 5 dimensions, 32 niveaux d'agrégation.", "ml",
       upstream=["silver.flights_bts", "gold.features_ml"], produced_by="cube", tags=["analytics", "cube"]),
    ds("gold.meteo_consolidee", "gold", "s3a://gold/meteo_consolidee", "Réconciliation Lambda de la météo : "
       "archives (batch) + flux Kafka (speed), une ligne par aéroport et heure, la plus récente gagne.", "ingestion",
       upstream=["silver.weather_hourly", "silver.weather_live"], produced_by="reconcile", tags=["lambda"]),
    ds("gold.compagnies_lambda", "gold", "s3a://gold/compagnies_lambda", "Réconciliation Lambda par compagnie : "
       "taux de retard historique (batch) et retards annoncés en temps réel (speed).", "ml",
       upstream=["silver.flights_bts", "silver.flights_live"], produced_by="reconcile", tags=["lambda"]),
    ds("gold.passenger_segments", "gold", "s3a://gold/passenger_segments", "Segments de passagers (K-Means) et "
       "recommandations de destinations (ALS).", "ml", sensitivity="pseudonymisee",
       rgpd="profilage limité aux recommandations ; supprimé à l'effacement du compte (PostgreSQL)",
       upstream=["silver.bookings_reservations", "silver.bookings_vols", "silver.bookings_passagers"],
       produced_by="segmentation", tags=["ml"]),
    # ---------------------------------------------------------------- service (PostgreSQL)
    ds("serving.gold_cube_retards", "serving", "PostgreSQL : gold_cube_retards", "Copie du cube pour Superset, "
       "l'API (GET /analytics/cube) et la page Analyse.", "gouvernance", fmt="postgresql",
       upstream=["gold.cube_retards"], produced_by="serving", tags=["dashboard"]),
    ds("serving.stats", "serving", "PostgreSQL : serving_*_stats, serving_traffic", "Statistiques récentes "
       "utilisées par l'API pour prédire.", "gouvernance", fmt="postgresql", upstream=["gold.features_ml"],
       produced_by="serving", tags=["api"]),
    ds("serving.predictions", "serving", "PostgreSQL : predictions", "Journal des prédictions de l'API (suivi de "
       "la dérive, Grafana).", "gouvernance", fmt="postgresql", upstream=["gold.features_ml"],
       retention="1 an", tags=["monitoring"]),
    ds("serving.rgpd_demandes", "serving", "PostgreSQL : rgpd_demandes", "Registre des demandes RGPD (accès, "
       "effacement) et date de purge Bronze.", "gouvernance", fmt="postgresql", sensitivity="pseudonymisee",
       retention="3 ans (preuve du traitement des demandes)", tags=["rgpd"]),
]

PG_TABLES = {"source.postgres_reservations": ["passagers", "vols", "reservations"],
             "serving.gold_cube_retards": ["gold_cube_retards"], "serving.predictions": ["predictions"],
             "serving.rgpd_demandes": ["rgpd_demandes"],
             "serving.stats": ["serving_origin_stats", "serving_route_stats", "serving_airline_stats"]}


def lineage(datasets=DATASETS) -> list[dict]:
    names = {d["name"] for d in datasets}
    return [{"from": up, "to": d["name"]} for d in datasets for up in d["upstream"] if up in names]


def check() -> list[str]:
    """Incohérences du catalogue (utilisé par les tests) : doublons, amont inconnu, PII sans mesure RGPD."""
    problems, seen = [], set()
    names = {d["name"] for d in DATASETS}
    for d in DATASETS:
        if d["name"] in seen:
            problems.append(f"doublon : {d['name']}")
        seen.add(d["name"])
        problems += [f"{d['name']} : amont inconnu {u}" for u in d["upstream"] if u not in names]
        if d["sensitivity"] == "personnelle" and not d["rgpd_measure"]:
            problems.append(f"{d['name']} : données personnelles sans mesure RGPD")
        if d["layer"] in ("silver", "gold") and not d["upstream"]:
            problems.append(f"{d['name']} : pas de lignage")
    return problems


def postgres_columns() -> dict[str, list[dict]]:
    try:
        from src.api import db

        with db.cursor() as cur:
            cur.execute("""SELECT c.table_name, c.column_name, c.data_type, s.n_live_tup
                           FROM information_schema.columns c
                           LEFT JOIN pg_stat_user_tables s ON s.relname = c.table_name
                           WHERE c.table_schema = 'public' ORDER BY c.table_name, c.ordinal_position""")
            rows = cur.fetchall()
    except Exception:  # noqa: BLE001 - catalogue lisible sans base
        return {}
    out: dict[str, dict] = {}
    for table, col, typ, n in rows:
        t = out.setdefault(table, {"rows": n, "columns": []})
        t["columns"].append({"name": col, "type": typ})
    return out


def load() -> dict:
    tech = {}
    if TECH_FILE.exists():
        try:
            tech = json.loads(TECH_FILE.read_text(encoding="utf-8"))
        except ValueError:
            tech = {}
    delta = tech.get("tables", {})
    pg = postgres_columns()
    items = []
    for d in DATASETS:
        item = dict(d)
        if d["format"] == "delta":
            item["technical"] = delta.get(d["location"])
        elif d["name"] in PG_TABLES:
            item["technical"] = {"tables": {t: pg[t] for t in PG_TABLES[d["name"]] if t in pg}}
        items.append(item)
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "technical_scan_at": tech.get("scanned_at"), "roles": ROLES, "sensitivity_levels": SENSITIVITY,
            "datasets": items, "lineage": lineage()}
