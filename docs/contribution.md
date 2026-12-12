# Fiche de contribution individuelle

> **À compléter par le trinôme.** Le cahier des charges impose trois rôles. Indiquez qui a tenu chaque rôle et ce
> que chacun a réalisé ; les fichiers listés servent de repère pour la démonstration et les questions du jury.

| Rôle | Membre | Périmètre | Fichiers principaux |
|---|---|---|---|
| **Ingestion, lakehouse et qualité** | _Nom Prénom_ | Kafka, Debezium (CDC), producteurs, Bronze, Silver, Great Expectations, quarantaine, réconciliation Lambda | `src/ingestion/`, `src/processing/bronze_layer.py`, `silver_layer.py`, `ge_checks.py`, `quality_rules.py`, `gold_reconciliation.py` |
| **Analytics et ML** | _Nom Prénom_ | Gold (features), cube Spark SQL, Spark MLlib (Random Forest, K-Means, ALS), scikit-learn / TensorFlow, comparaison des modèles, explications | `src/processing/gold_layer.py`, `gold_cube.py`, `src/ml/`, `docs/benchmark.md` |
| **Orchestration, visualisation et gouvernance** | _Nom Prénom_ | DAG Airflow, MLflow, DVC, Evidently, Grafana, Superset, site web, catalogue, RGPD, sécurité | `dags/`, `src/orchestration/`, `src/monitoring/`, `scripts/superset_dashboard.py`, `web/`, `src/governance/`, `src/api/privacy.py` |

## Détail par membre

### _Membre 1_ : ingestion, lakehouse et qualité
- Réalisations :
- Difficultés rencontrées et solutions :
- Part estimée du travail : … %

### _Membre 2_ : analytics et ML
- Réalisations :
- Difficultés rencontrées et solutions :
- Part estimée du travail : … %

### _Membre 3_ : orchestration, visualisation et gouvernance
- Réalisations :
- Difficultés rencontrées et solutions :
- Part estimée du travail : … %

## Travail commun
- Choix du sujet et de l'architecture Lambda :
- Rapport et soutenance :

Signatures :
