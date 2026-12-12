# Architecture de Smart Aviation

Plateforme décisionnelle de bout en bout : prédire et expliquer les retards de vols au départ de Casablanca, et
prévenir les passagers concernés. Tout tourne en local avec Docker Compose (27 conteneurs).

## 1. Schéma d'ensemble

```mermaid
flowchart LR
  subgraph SRC["Sources"]
    BTS["BTS On-Time<br/>(CSV, 547 000 vols)"]
    OM["Open-Meteo<br/>(API météo)"]
    AL["AirLabs<br/>(vols réels CMN)"]
    PG[("PostgreSQL<br/>site : passagers,<br/>vols, réservations")]
    SIM["Simulateurs<br/>(capteurs, réservations)"]
  end

  subgraph ING["Ingestion"]
    DBZ["Debezium<br/>(Kafka Connect, CDC)"]
    PROD["Producteurs Kafka"]
    K[["Kafka<br/>flights-raw · weather<br/>sensors · bookings-cdc · alerts"]]
  end

  subgraph LH["Lakehouse Delta Lake (MinIO S3)"]
    B["BRONZE<br/>brut, sans perte<br/>+ ingestion_ts, source,<br/>offset Kafka"]
    S["SILVER<br/>typé, UTC, dédupliqué (MERGE)<br/>Great Expectations à l'entrée<br/>quarantaine"]
    G["GOLD<br/>features ML · cube (GROUP BY CUBE)<br/>réconciliation Lambda · segments"]
  end

  subgraph USE["Consommation"]
    ML["Spark MLlib + scikit-learn<br/>MLflow (suivi, registre)"]
    API["FastAPI<br/>prédiction, RAG, réservation,<br/>RGPD, catalogue"]
    WEB["Site React<br/>(tableau de bord, Analyse,<br/>Gouvernance)"]
    SS["Superset<br/>(dashboard métier)"]
    GR["Prometheus + Grafana<br/>(temps réel, dérive)"]
  end

  AF{{"Airflow<br/>dag_daily_pipeline<br/>dag_drift_monitoring<br/>dag_retrain_trigger"}}

  BTS -- batch --> B
  OM -- batch --> B
  OM --> PROD
  AL --> PROD
  SIM --> PROD
  SIM --> PG
  PG -- WAL --> DBZ --> K
  PROD --> K
  K -- "Structured Streaming<br/>(speed)" --> B
  B --> S --> G
  G --> ML --> API
  G -- "serving (PostgreSQL)" --> API
  API --> WEB
  G --> SS
  API --> GR
  AF -. orchestre .-> B & S & G & ML
```

| Couche | Composants | Rôle |
|---|---|---|
| Ingestion | Kafka (5 topics), Kafka Connect + Debezium, producteurs Python | Flux temps réel et CDC de la base du site |
| Stockage | MinIO (S3), Delta Lake 3.1 | Lakehouse Bronze / Silver / Gold, transactions ACID, voyage dans le temps |
| Traitement | Spark 3.5 (Structured Streaming + batch), Spark SQL | Couches du médaillon, cube, réconciliation |
| Qualité | Great Expectations 0.18 (entrée de Silver), Pandera (Gold avant entraînement) | Porte de qualité, quarantaine |
| ML | Spark MLlib (Random Forest, K-Means, ALS), scikit-learn, TensorFlow | Retard, segmentation, recommandations, anomalies |
| MLOps | Airflow 2.9, MLflow 2.14 (suivi + registre), DVC, Evidently | Orchestration, versions des données et modèles, dérive |
| Restitution | Superset 4.0, site React + FastAPI, Grafana + Prometheus + Alertmanager | Dashboard métier, application, supervision temps réel |
| Gouvernance | Catalogue (`src/governance`), registre RGPD, sécurité | Métadonnées, lignage, droits des personnes |

## 2. Le médaillon

| Couche | Tables | Contenu |
|---|---|---|
| **Bronze** | `bts_flights`, `weather_hourly`, `ref_airports` (batch) ; `stream_flights_raw`, `stream_weather`, `stream_sensors`, `stream_bookings_cdc`, `stream_rejected` (flux) | Données telles que reçues, sans perte : horodatage d'ingestion, fichier ou topic/partition/offset Kafka. Les messages illisibles vont dans `stream_rejected` avec leur motif. |
| **Silver** | `flights_bts`, `weather_hourly`, `flights_live`, `weather_live`, `sensor_readings`, `bookings_*`, `quarantine_*` | Typage, conversion en UTC (fuseau de chaque aéroport), déduplication par `MERGE INTO`, état courant des tables CDC. **Great Expectations** valide chaque table à l'entrée (≥ 95 % de lignes conformes par attente, sinon le job échoue) et en sortie (100 %, clé unique). |
| **Gold** | `features_ml`, `cube_retards`, `meteo_consolidee`, `compagnies_lambda`, `passenger_segments`, `passenger_recommendations` | Tables métier : features du modèle (sans fuite d'information), cube analytique, vues réconciliées, segments. Consommées par le ML, le SQL (Superset, API) et le site. |

## 3. Choix de l'architecture : Lambda

### Pourquoi Lambda

Le cas métier réunit les deux situations pour lesquelles Lambda est conçue :

1. **Un gros historique** : 547 000 vols BTS et 275 000 relevés météo horaires servent à entraîner le modèle et à
   calculer les statistiques de référence (taux de retard par compagnie, route, tranche horaire). Ces données
   arrivent par fichiers mensuels, se corrigent après coup (le BTS publie des révisions) et doivent être
   **recalculées entièrement** chaque nuit : les agrégats glissants sur 7 jours et le cube changent quand une
   journée passée est corrigée.
2. **Un besoin de faible latence** : le statut réel des vols au départ de Casablanca (AirLabs), la météo du moment,
   les nouvelles réservations (CDC) et les capteurs doivent être visibles en quelques secondes pour prévenir un
   passager avant son vol.

Une architecture Kappa (tout en flux, retraitement par rejeu du journal Kafka) serait moins adaptée :
l'historique BTS **n'est pas événementiel** (fichiers CSV), il faudrait le réinjecter dans Kafka pour le rejouer, et
garder dans Kafka des années de données (rétention et coût de stockage élevés sur un poste local).

### Les deux chemins

| | Chemin batch | Chemin speed |
|---|---|---|
| Sources | Fichiers BTS, archives Open-Meteo, référentiel des aéroports | Topics Kafka : `flights-raw`, `weather`, `sensors`, `bookings-cdc` |
| Traitement | Spark batch : `bronze_batch.py`, `silver_layer.py batch`, `gold_layer.py`, `gold_cube.py` | Spark Structured Streaming : `bronze_layer.py`, `silver_layer.py stream` (micro-batchs, `foreachBatch` + `MERGE`) |
| Fréquence | Chaque nuit (DAG `dag_daily_pipeline`, 02:00 UTC) | Continu (déclencheur 30 s / 1 min) ou `--once` depuis Airflow |
| Résultat | Vue complète et exacte | Vue partielle mais fraîche |

### La réconciliation dans Gold

Le job `src/processing/gold_reconciliation.py` (tâche Airflow `reconcile`) fusionne les deux chemins :

- **`gold/meteo_consolidee`** : union des archives (batch) et du flux (speed) sur la clé (aéroport, heure UTC). Pour
  une même heure, la ligne **la plus récemment ingérée** gagne : le flux corrige l'heure en cours, puis l'archive
  consolidée la remplace la nuit suivante. La colonne `couche_source` indique d'où vient chaque ligne
  (aujourd'hui : 274 992 lignes batch, 30 lignes speed).
- **`gold/compagnies_lambda`** : par compagnie, le taux de retard historique (batch) à côté des retards annoncés en
  temps réel (speed). Une compagnie peut n'exister que dans un chemin : Royal Air Maroc (AT) n'est pas dans le BTS
  américain mais apparaît en temps réel (colonne `chemins` = `batch`, `speed` ou `batch+speed`).

La couche de service ajoute une seconde réconciliation, côté application : l'API combine les statistiques Gold
calculées en batch (`serving_*` dans PostgreSQL) avec les données du moment (vols AirLabs, météo) pour chaque
prédiction.

### Limites de ce choix, et parades

| Limite | Parade dans le projet |
|---|---|
| **Logique métier dupliquée** dans deux codes (risque principal de Lambda) | Les règles de qualité sont définies **une seule fois** (`quality_rules.py`) et appliquées aux deux chemins par Spark, Great Expectations et Pandera ; les conversions (UTC, déduplication par `MERGE`) sont des fonctions communes de `silver_layer.py` ; les features sont décrites par un contrat unique (`feature_contract.py`) partagé par Spark et l'API. |
| Deux chemins à opérer et à superviser | Un seul DAG Airflow lance les deux chemins et la réconciliation ; alertes de l'échec de toute tâche (`notify_failure`). |
| Vue speed approximative entre deux recalculs batch | Assumé : la vue batch fait foi chaque nuit ; la vue speed ne sert qu'aux heures qui ne sont pas encore archivées. |
| Latence du speed : micro-batchs Spark (30 s à 1 min), pas de traitement événement par événement | Suffisant pour prévenir un passager plusieurs heures avant son vol. |
| Ressources d'un poste local (27 conteneurs) | Spark en mode local dans Airflow, une tâche Spark à la fois (`max_active_tasks=1`). |
| Le modèle est entraîné sur des vols américains (BTS) et appliqué à Casablanca | Pas d'identité d'aéroport dans les features ; compagnie inconnue gérée (`handleInvalid="keep"`) ; limite expliquée dans le rapport. |

## 4. Orchestration (DAG `dag_daily_pipeline`)

```
stream_bronze -> stream_silver ─┬─> segmentation ─────────────┐
                                └─> rgpd_purge ───────────────┤
bronze_batch  -> silver_batch  ──> gold ─┬─> cube ──> serving ┼─> catalog -> notify
                                         ├─> reconcile ───────┤
                                         ├─> register_dataset ┐
                                         └─> export_features -> validate -> train -> evaluate -> promote -> notify
notify_failure : si une tâche échoue
```

Deux autres DAG : `dag_drift_monitoring` (Evidently chaque matin, alerte de dérive) et `dag_retrain_trigger`
(réentraînement à la demande ; le candidat n'est promu que s'il gagne au moins 0,01 d'AUC).
