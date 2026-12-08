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

| Service         | URL                         | Identifiants                  |
|-----------------|-----------------------------|-------------------------------|
| Kafka UI        | http://localhost:8080       | —                             |
| Schema Registry | http://localhost:8081       | —                             |
| Spark Master    | http://localhost:8090       | —                             |
| Jupyter Lab     | http://localhost:8888       | token : `smartaviation`       |
| MLflow          | http://localhost:5000       | —                             |
| Airflow         | http://localhost:8082       | admin / admin123              |
| Grafana         | http://localhost:3000       | admin / grafana123            |
| Superset        | http://localhost:8088       | admin / superset123           |
| MinIO Console   | http://localhost:9001       | minioadmin / minioadmin123    |
| PostgreSQL      | localhost:5432              | aviation_user / aviation_pass |

### Arrêter
```powershell
docker compose down        # garde les données
docker compose down -v     # supprime aussi les volumes
```
