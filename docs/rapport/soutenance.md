# Support de soutenance : Smart Aviation (13 diapositives)

> Brouillon : contenu de chaque diapositive et notes de l'orateur. Durée visée : 15 minutes + démonstration.

---

## 1. Titre
**Smart Aviation : prédire les retards de vols et prévenir les passagers**
Plateforme décisionnelle Big Data · Lambda · Delta Lake · Spark · Airflow
_Trinôme : Nom 1 · Nom 2 · Nom 3 — Encadrant : …_

## 2. Le problème
- 1 vol sur 5 part avec plus de 15 min de retard (22,4 % dans nos données)
- Le passager l'apprend à l'aéroport ; les compagnies paient les indemnisations
- **Question** : ce vol partira-t-il en retard ? Avec quelle probabilité ? Pourquoi ?
- **Décisions** : prévenir le passager, planifier les créneaux, suivre les compagnies

_Notes : partir d'un exemple concret, un vol CMN → CDG un soir de pluie._

## 3. Les données
| Source | Volume | Mode |
|---|---|---|
| BTS (vols US) | 547 271 vols | batch (CSV) |
| Open-Meteo | 274 992 relevés | batch + flux |
| AirLabs (vols réels CMN) | toutes les heures | flux Kafka |
| Base du site | réservations | **CDC Debezium** |
| Capteurs simulés | continu | flux Kafka |

_Notes : expliquer pourquoi des vols américains (seule source publique détaillée)._

## 4. Architecture
_[Schéma de docs/architecture.md]_
- Lambda : chemin batch (historique) + chemin speed (Kafka, Structured Streaming)
- Médaillon Bronze → Silver → Gold sur Delta Lake / MinIO
- 27 conteneurs Docker Compose

## 5. Pourquoi Lambda (et pas Kappa)
- Gros historique en fichiers, révisé, recalculé chaque nuit → batch
- Statuts de vols et réservations à voir en secondes → speed
- Kappa : réinjecter l'historique CSV dans Kafka, rétention de plusieurs années → trop coûteux
- **Réconciliation dans Gold** : `meteo_consolidee` (la plus récente gagne), `compagnies_lambda`
- **Risque traité** : logique dupliquée → règles de qualité et features définies une seule fois

## 6. Ingestion et lakehouse
- Debezium lit le WAL PostgreSQL → topic `bookings-cdc` (e-mail et téléphone exclus)
- Bronze : brut + horodatage + offset Kafka ; Silver : UTC, `MERGE`, quarantaine ; Gold : métier
- Delta : ACID, versions, `MERGE` idempotent

## 7. Qualité : Great Expectations
- Suites déduites de `quality_rules.py`
- **Porte d'entrée de Silver** : ≥ 95 % de lignes conformes, sinon le job échoue
- Sortie : 100 % conforme, clé unique
- flights_bts : 24/24 puis 25/25 attentes, 18 lignes en quarantaine sur 547 271

## 8. Analytics : cube Spark SQL
- `GROUP BY CUBE` sur 5 dimensions → 32 niveaux, 215 534 cellules
- Exposé : API, page Analyse (forage), Superset
- **Par neige : 29 % de retards le matin, 45 % le soir**

_Notes : montrer le forage en démo (compagnie → aéroport)._

## 9. Machine Learning
- Features sans fuite : 7 jours précédents, météo, trafic
- Spark MLlib : Random Forest (AUC 0,638), K-Means (4 segments), ALS (hit rate@3 0,58 contre 0,29)
- Comparaison : boosting, réseau de neurones, régression logistique… tous vers 0,63
- **Message** : la limite vient des informations connues avant le vol, pas de l'algorithme

## 10. MLOps
- Airflow : pipeline quotidien (Bronze → modèle → promotion conditionnelle), dérive, réentraînement
- MLflow : runs, registre Staging → Production, empreinte du jeu de données
- Evidently + Prometheus + Grafana : AUC en production, dérive, alertes

## 11. Restitution
- Superset : dashboard métier (11 graphiques)
- Grafana : supervision temps réel
- Site : réservation avec risque, tableau de bord en direct, assistant, notifications

## 12. Gouvernance et RGPD
- Catalogue : 28 jeux, sensibilité, responsable, schéma et version Delta, **lignage**
- RGPD : export, effacement de bout en bout (PostgreSQL → Kafka → Silver → purge Bronze + VACUUM), registre
- Minimisation, conservation 90 jours, sécurité (scrypt, sessions, secrets hors Git)

## 13. Limites, perspectives, conclusion
- Modèle US appliqué à CMN → réentraîner sur les vols réels AirLabs accumulés
- AUC 0,63 → rotation des avions, congestion
- Un mois d'historique → 12 à 24 mois
- **Chaîne complète, de l'ingestion au dashboard, démontrée en direct**

---

## Démonstration (après la diapositive 13, 5 minutes)
1. Réserver un vol sur le site → l'événement apparaît dans Kafka UI (`bookings-cdc`)
2. Airflow : graphe du DAG quotidien, dernière exécution
3. Page Gouvernance : Great Expectations, lignage
4. Page Analyse : forage dans le cube
5. Superset puis Grafana
6. Mon espace : export des données, suppression du compte de test
