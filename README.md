# Smart Aviation

Plateforme Big Data + MLOps de prédiction des perturbations de vols.

## Phase 1 — Infrastructure

### Prérequis
- Docker Desktop démarré, avec au moins 12 Go de RAM alloués (16 Go conseillés)
- 20 Go d'espace disque libre

### Démarrer
```powershell
docker compose up -d
```
Attendre 2 à 3 minutes que tout soit prêt (`docker compose ps`).

### Tester
```powershell
powershell -ExecutionPolicy Bypass -File scripts\test-phase1.ps1
```
Le script vérifie : 16 conteneurs actifs, 3 conteneurs d'init terminés, bases PostgreSQL + pgvector + wal_level, 5 topics Kafka + aller-retour d'un message, 5 buckets MinIO, Redis, 2 workers Spark, 9 interfaces web.

### Interfaces

Les identifiants sont dans le fichier `.env` (non versionné).

| Service         | URL                         | Identifiants (variables de `.env`)              |
|-----------------|-----------------------------|-------------------------------------------------|
| Kafka UI        | http://localhost:8080       | —                                               |
| Schema Registry | http://localhost:8081       | —                                               |
| Spark Master    | http://localhost:8090       | —                                               |
| Jupyter Lab     | http://localhost:8888       | token : `smartaviation`                         |
| MLflow          | http://localhost:5000       | —                                               |
| Airflow         | http://localhost:8082       | `AIRFLOW_ADMIN_USER` / `AIRFLOW_ADMIN_PASSWORD` |
| Grafana         | http://localhost:3000       | `GF_ADMIN_USER` / `GF_ADMIN_PASSWORD`           |
| Superset        | http://localhost:8088       | `SUPERSET_ADMIN_USER` / `SUPERSET_ADMIN_PASSWORD` |
| MinIO Console   | http://localhost:9001       | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`       |
| PostgreSQL      | localhost:5432              | `POSTGRES_USER` / `POSTGRES_PASSWORD`           |

### Arrêter
```powershell
docker compose down        # garde les données
docker compose down -v     # supprime aussi les volumes
```
