# Smart Aviation

Plateforme décisionnelle Big Data et MLOps de bout en bout : **prédire et expliquer les retards de vols au départ de
Casablanca**, et prévenir les passagers concernés avant leur vol.

- **Question prédictive** : ce vol partira-t-il avec plus de 15 minutes de retard ? Avec quelle probabilité et
  pourquoi (météo, trafic, compagnie, historique de la route) ?
- **Indicateurs de décision** : taux de retard et d'annulation par compagnie, aéroport, tranche horaire, jour et
  météo ; vols à risque des prochaines 72 h ; passagers à prévenir ; qualité du modèle (AUC, dérive).
- **Architecture** : **Lambda** organisée en médaillon Bronze / Silver / Gold sur Delta Lake ; justification et
  limites dans [docs/architecture.md](docs/architecture.md).

## Démarrage rapide

Prérequis : Docker Desktop avec au moins 12 Go de RAM (16 Go conseillés), 20 Go de disque, un fichier `.env`
(variables listées plus bas ; non versionné).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
```

Le script démarre les 27 conteneurs, attend qu'ils soient prêts, réchauffe les prédictions et l'assistant, vérifie
Great Expectations et le cube, crée le dashboard Superset et affiche les liens. Pour remplir le lakehouse la première
fois : Airflow → DAG `dag_daily_pipeline` → Trigger (environ 30 minutes sur un portable).

## Couverture du cahier des charges

| Volet | Réalisation | Où |
|---|---|---|
| **Ingestion en flux** | Debezium (Kafka Connect) capte les tables `passagers`, `vols`, `reservations` ; producteurs Kafka pour les vols réels AirLabs, la météo Open-Meteo et les capteurs | `src/ingestion/`, `scripts/register-debezium.ps1` |
| **Lakehouse Delta** | Bronze (brut + horodatage + source), Silver (typé, UTC, `MERGE`), Gold (métier) sur MinIO | `src/processing/bronze_layer.py`, `silver_layer.py`, `gold_layer.py` |
| **Qualité** | **Great Expectations** à l'entrée de Silver (porte à 95 %, sortie 100 % + clé unique), quarantaine ; Pandera avant l'entraînement | `src/processing/ge_checks.py`, `quality_rules.py` |
| **Analytics** | **Cube Spark SQL** `GROUP BY CUBE` sur 5 dimensions (32 niveaux, 215 534 cellules), exposé par l'API et la page Analyse | `src/processing/gold_cube.py`, `GET /analytics/cube` |
| **Machine Learning** | **Spark MLlib** : Random Forest (retard), K-Means (segments), ALS (recommandations) ; scikit-learn / TensorFlow comparés ; feature engineering (agrégats 7 jours sans fuite, météo, trafic) | `src/ml/`, [docs/benchmark.md](docs/benchmark.md) |
| **MLOps** | 3 DAG Airflow, suivi et registre MLflow, versions des données (DVC + empreinte SHA-256), dérive Evidently, réentraînement conditionnel | `dags/`, `src/orchestration/`, `src/monitoring/` |
| **Restitution** | Dashboard métier **Superset** (11 graphiques, créé automatiquement), site React (tableau de bord, Analyse, Gouvernance), **Grafana** temps réel | `scripts/superset_dashboard.py`, `web/`, `src/monitoring/grafana_dashboards/` |
| **Gouvernance** | Catalogue de métadonnées (métier + technique + lignage), RGPD (export, effacement, purge Bronze, minimisation, conservation), sécurité | `src/governance/`, `src/api/privacy.py`, [docs/rgpd.md](docs/rgpd.md) |
| **Lambda** | Chemins batch et speed, **réconciliés dans Gold** (`meteo_consolidee`, `compagnies_lambda`) | `src/processing/gold_reconciliation.py` |

## Données

| Source | Nature | Volume | Accès |
|---|---|---|---|
| BTS On-Time Performance | Vols intérieurs américains (janvier 2024) | 547 271 vols | Fichiers CSV (`src/ingestion/historical/download_bts.py`) |
| Open-Meteo | Météo horaire des aéroports | 274 992 relevés + flux | API (`load_weather_history.py`, `weather_producer.py`) |
| AirLabs | Départs réels de Casablanca (statut, retard annoncé) | ~40 vols par relevé, toutes les heures | API (clé dans `.env`) |
| OurAirports | Référentiel des aéroports (fuseaux) | 9 055 aéroports | CSV |
| Base du site (PostgreSQL) | Passagers, vols, réservations | ~600 passagers, ~3 500 réservations | **CDC Debezium** |
| Simulateurs | Réservations et capteurs avion | à la demande | `booking_simulator.py`, `simulator_producer.py` |

Les données brutes sont versionnées avec **DVC** (`data/*.dvc`) ; les scripts ci-dessus les régénèrent.

## Interfaces

Les identifiants sont dans le fichier `.env` (non versionné).

| Service | URL | Identifiants (variables de `.env`) |
|---|---|---|
| **Site web** | http://localhost:8085 | comptes créés sur le site |
| API (Swagger) | http://localhost:8000/docs | `ADMIN_TOKEN` pour les routes `/admin` |
| **Superset** (dashboard métier) | http://localhost:8088/superset/dashboard/smart-aviation/ | `SUPERSET_ADMIN_USER` / `SUPERSET_ADMIN_PASSWORD` |
| **Grafana** (temps réel) | http://localhost:3000 | `GF_ADMIN_USER` / `GF_ADMIN_PASSWORD` |
| Airflow | http://localhost:8082 | `AIRFLOW_ADMIN_USER` / `AIRFLOW_ADMIN_PASSWORD` |
| MLflow | http://localhost:5000 | — |
| Kafka UI | http://localhost:8080 | — |
| Spark Master | http://localhost:8090 | — |
| Jupyter Lab | http://localhost:8888 | token : `smartaviation` |
| MinIO Console | http://localhost:9001 | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` |
| Prometheus | http://localhost:9090 | — |

## Commandes utiles

```powershell
# Un job Spark du projet (dans le conteneur sa-jupyter)
powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/processing/silver_layer.py batch
powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/processing/gold_cube.py

# Tests
python -m pytest -q tests                                              # unitaires (hôte)
powershell -ExecutionPolicy Bypass -File scripts\spark-tests.ps1       # transformations Spark
powershell -ExecutionPolicy Bypass -File scripts\test-phase9.ps1       # bout en bout (site, API, gouvernance)

# Arrêter
docker compose down        # garde les données
docker compose down -v     # supprime aussi les volumes
```

## Documentation

- [docs/architecture.md](docs/architecture.md) : schéma, médaillon, choix Lambda, réconciliation, limites
- [docs/rgpd.md](docs/rgpd.md) : registre des traitements, droits, effacement, catalogue, sécurité
- [docs/benchmark.md](docs/benchmark.md) : comparaison des modèles
- [docs/rapport/](docs/rapport/) : rapport technique et support de soutenance
- [docs/contribution.md](docs/contribution.md) : fiche de contribution individuelle (à compléter par le trinôme)
