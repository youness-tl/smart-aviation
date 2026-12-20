# Smart Aviation : plateforme décisionnelle de prédiction des retards de vols

**Rapport technique — Projet Processus Décisionnel Big Data (EMSI)**

Trinôme : _Nom 1_ (ingestion, lakehouse et qualité) · _Nom 2_ (analytics et ML) · _Nom 3_ (orchestration,
visualisation et gouvernance)

Encadrant : _Nom du professeur_ — Année universitaire _2026-2027_

> Brouillon généré à partir du dépôt. Les chiffres viennent des exécutions réelles du projet (décembre 2026). À
> relire, compléter (noms, répartition, captures d'écran) et mettre en page.

---

## Sommaire

1. Problématique et objectifs
2. Sources de données
3. Architecture : Lambda en médaillon
4. Ingestion
5. Lakehouse et qualité des données
6. Analytics : le cube Spark SQL
7. Machine Learning
8. MLOps : orchestration et suivi
9. Restitution
10. Gouvernance, sécurité et RGPD
11. Résultats et démonstration
12. Limites et perspectives
13. Conclusion
Annexes : commandes, structure du dépôt, tests

---

## 1. Problématique et objectifs

Un retard de vol coûte cher à tout le monde : correspondances manquées, indemnisations (règlement européen 261/2004),
équipages et créneaux à réorganiser, passagers mécontents. Le plus souvent, le passager apprend le retard à
l'aéroport.

**Problème métier** : anticiper le risque de retard d'un vol au départ de Casablanca (CMN), l'expliquer, et prévenir
le passager à l'avance.

**Question prédictive** : un vol donné partira-t-il avec plus de 15 minutes de retard (définition de la ponctualité
utilisée par les autorités de l'aviation) ? Avec quelle probabilité, et pour quelles raisons ?

**Indicateurs de décision**

| Indicateur | Utilisateur | Décision |
|---|---|---|
| Probabilité de retard d'un vol et facteurs explicatifs | Passager, agent | Prévenir, proposer un autre vol |
| Vols à risque dans les 72 h, passagers concernés | Service client | Envoyer une alerte |
| Taux de retard / annulation par compagnie, aéroport, tranche horaire, jour, météo | Direction des opérations | Planification, choix des créneaux |
| Qualité du modèle (AUC, dérive des données) | Équipe data | Réentraîner, alerter |

## 2. Sources de données

Le sujet exige des données réelles ou réalistes, une dimension batch et une dimension temps réel, dont au moins une
source en flux ou en CDC.

| Source | Nature | Volume | Mode d'accès | Dimension |
|---|---|---|---|---|
| BTS On-Time Performance (US DOT) | Vols intérieurs américains, retards et causes | 547 271 vols (janvier 2024) | Fichiers CSV | Batch |
| Open-Meteo | Météo horaire (vent, rafales, pluie, neige, nébulosité) | 274 992 relevés | API REST | Batch + flux |
| AirLabs | Départs réels de Casablanca : statut, retard annoncé | ~40 vols par relevé, toutes les heures | API REST → Kafka | Temps réel |
| Base du site (PostgreSQL) | Passagers, vols, réservations | ~600 passagers, ~3 500 réservations | **CDC Debezium** | Temps réel |
| Capteurs avion (simulés) | Température, vibration, pression | flux continu | Kafka | Temps réel |
| OurAirports | Aéroports, fuseaux horaires | 9 055 | CSV | Référentiel |

**Pourquoi des vols américains ?** Il n'existe pas de jeu de données public, détaillé et gratuit des retards au
départ de Casablanca. Le BTS publie chaque vol américain avec son retard et sa cause : c'est la meilleure source pour
apprendre la relation entre météo, trafic, horaire et retard. Le modèle n'utilise donc **pas l'identité de
l'aéroport** comme variable, pour pouvoir être appliqué à CMN (voir section 12).

**Volumétrie et traitement distribué** : un mois de BTS fait déjà plus d'un demi-million de lignes ; les agrégats
glissants (fenêtres de 7 jours par aéroport, route et compagnie), les jointures météo à l'heure près et le cube sur
5 dimensions justifient Spark. L'architecture passe à l'échelle d'une année (6,5 millions de vols) sans changement
de code.

**Données personnelles** : uniquement dans la base du site (comptes clients). Les passagers de démonstration sont
simulés (noms de code `SIM-…`). Mesures RGPD : section 10.

## 3. Architecture : Lambda en médaillon

_[Insérer ici le schéma de docs/architecture.md, section 1 (diagramme Mermaid exporté en image).]_

### 3.1 Composants

27 conteneurs Docker Compose, répartis en trois réseaux (`net-kafka`, `net-spark`, `net-app`) :

- **Ingestion** : Zookeeper, Kafka, Schema Registry, Kafka Connect + Debezium, Kafka UI ;
- **Stockage** : MinIO (S3) pour le lakehouse Delta, PostgreSQL 16 + pgvector (base du site, MLflow, Airflow,
  Superset), Redis ;
- **Traitement** : Spark 3.5 (master + 2 workers, Jupyter) ;
- **MLOps** : Airflow 2.9 (webserver, scheduler), MLflow 2.14 ;
- **Service** : FastAPI, site React (Nginx), Ollama (assistant) ;
- **Restitution et supervision** : Superset 4.0, Prometheus, Alertmanager, Grafana.

### 3.2 Les trois couches

- **Bronze** : données brutes telles que reçues, sans perte, avec horodatage d'ingestion et source (fichier, ou
  topic / partition / offset Kafka). Les messages illisibles sont gardés à part (`stream_rejected`) avec leur motif.
- **Silver** : données nettoyées, typées, converties en UTC (avec le fuseau de chaque aéroport), dédupliquées par
  `MERGE INTO` ; contrôle **Great Expectations** à l'entrée ; lignes non conformes en quarantaine.
- **Gold** : tables orientées métier : features du modèle, cube analytique, vues réconciliées, segments de
  passagers ; consommées par le ML, le SQL et les dashboards.

### 3.3 Justification du choix Lambda

Le cas métier combine les deux conditions de Lambda : **un gros historique** et **un besoin de faible latence**.

- L'historique BTS arrive par fichiers mensuels, révisés après coup ; les agrégats glissants et le cube doivent être
  **recalculés entièrement** chaque nuit. Ces données ne sont pas nativement événementielles.
- Les statuts réels des vols, la météo du moment et les réservations doivent être visibles en quelques secondes pour
  prévenir un passager.

Une architecture **Kappa** obligerait à réinjecter l'historique CSV dans Kafka et à garder des années de données
dans le journal pour pouvoir les rejouer : rétention et coût du rejeu élevés sur un poste local.

### 3.4 Réconciliation dans Gold

Le job `gold_reconciliation.py` fusionne les deux chemins :

- `gold/meteo_consolidee` : union archives (batch) + flux (speed) par (aéroport, heure) ; pour une même heure, la
  ligne la plus récemment ingérée gagne ; colonne `couche_source`. Résultat : 274 992 lignes batch, 30 speed.
- `gold/compagnies_lambda` : taux de retard historique (batch) à côté des retards annoncés en temps réel (speed),
  par compagnie, en jointure complète : Royal Air Maroc n'existe que côté speed.

### 3.5 Limites de Lambda et parades

| Limite | Parade |
|---|---|
| Logique métier dupliquée (risque principal) | Règles de qualité définies une seule fois (`quality_rules.py`), appliquées aux deux chemins par Spark, Great Expectations et Pandera ; contrat de features unique (`feature_contract.py`) partagé par Spark et l'API |
| Deux chemins à opérer | Un seul DAG Airflow pour les deux chemins et la réconciliation |
| Vue speed approximative | La vue batch fait foi chaque nuit |
| Latence en micro-batchs (30 s – 1 min) | Suffisant pour prévenir un passager des heures avant |

## 4. Ingestion

- **CDC avec Debezium** : le connecteur PostgreSQL lit le journal (WAL, `wal_level=logical`, publication
  `pfa_publication`) des tables `passagers`, `vols`, `reservations` et publie chaque insertion, mise à jour ou
  suppression dans le topic `bookings-cdc`. Les colonnes `email` et `telephone` sont exclues dès la source
  (`column.exclude.list`).
- **Producteurs Kafka** : vols réels AirLabs (`flights-raw`), météo (`weather`), capteurs simulés (`sensors`).
- **Vols réels dans l'application** : l'API relève chaque heure les départs de CMN chez AirLabs (quota de 900 appels
  par mois respecté) et les écrit dans la table `vols` : ils repartent eux aussi dans Kafka par Debezium.
- **Spark Structured Streaming** (`bronze_layer.py`) : lecture des 4 topics, validation du JSON, écriture Delta en
  append avec les métadonnées Kafka ; mode continu ou `availableNow` (déclenché par Airflow).

## 5. Lakehouse et qualité des données

### 5.1 Delta Lake

Toutes les couches sont des tables Delta sur MinIO : transactions ACID, `MERGE` idempotent (rejouer un job ne crée
pas de doublon), historique des versions (`DESCRIBE HISTORY`), partitionnement par année et mois.

### 5.2 Great Expectations à l'entrée de Silver

`src/processing/ge_checks.py` construit les suites d'attentes **à partir des règles de `quality_rules.py`** :
colonnes obligatoires (non nulles), bornes (retard entre −120 et 1 800 min, température entre −90 et 60 °C…),
valeurs autorisées (codes d'annulation, statuts), présence des colonnes, et unicité de la clé en sortie.

Deux contrôles par table :

| Étape | Seuil | Effet en cas d'échec |
|---|---|---|
| **Entrée** (données typées venant de Bronze) | ≥ 95 % de lignes conformes par attente | Le job échoue : Silver n'est pas écrit, Airflow alerte (porte de qualité) |
| **Sortie** (lignes retenues) | 100 % conformes, clé unique | Le job échoue |

Les lignes non conformes partent en quarantaine (`silver/quarantine_<table>`) avec leurs motifs. En flux, le contrôle
d'entrée est journalisé sans arrêter le flux.

**Résultats sur les données réelles** :

| Table | Étape | Lignes | Attentes réussies |
|---|---|---|---|
| flights_bts | entrée | 547 271 | 24 / 24 |
| flights_bts | sortie | 547 253 | 25 / 25 (18 lignes en quarantaine) |
| weather_hourly | entrée / sortie | 274 992 | 22 / 22, 23 / 23 |
| flights_live, weather_live, sensor_readings | entrée (flux) | micro-batchs | 100 % |

Les résultats sont publiés par l'API (`GET /quality`) et affichés dans la page Gouvernance du site.

## 6. Analytics : le cube Spark SQL

`src/processing/gold_cube.py` calcule en **Spark SQL** un cube `GROUP BY CUBE` sur 5 dimensions :

- compagnie, aéroport de départ, jour de la semaine, tranche horaire locale, météo au départ ;
- mesures : vols, annulés, taux d'annulation, vols retardés, taux de retard, retard moyen, retard au 90ᵉ centile,
  part des retards dus en partie à la météo.

CUBE produit les 2⁵ = **32 niveaux d'agrégation**, du détail au total général (`grouping_id()`), soit **215 534
cellules**. Le cube est écrit en Delta (Gold, partitionné par niveau) et copié dans PostgreSQL pour Superset et l'API
(`GET /analytics/cube`, avec forage et filtres).

**Quelques enseignements** (vols BTS, janvier 2024) :

- taux de retard global **22,4 %**, annulations **3,7 %**, retard moyen 18,7 min ;
- par compagnie : Alaska (27,1 %), JetBlue (27,0 %) et American (26,4 %) sont les moins ponctuelles ; Alaska a aussi
  17,6 % d'annulations (tempêtes de janvier sur le nord-ouest) ;
- **par neige, le taux de retard passe de 29 % le matin à 45 % le soir** : les retards s'accumulent dans la journée.

## 7. Machine Learning

### 7.1 Feature engineering (Gold `features_ml`)

Règle centrale : **uniquement des informations connues avant le décollage** (pas d'heure de départ réelle ni de
cause de retard, sinon fuite de la cible).

- Temporelles : heure locale, jour de la semaine, mois ;
- Historiques glissantes sur les **7 jours précédents** (jour du vol exclu) : retard moyen de l'aéroport, de la
  route, taux d'annulation de la compagnie ;
- Trafic : indice de charge de l'aéroport à l'heure du départ ;
- Météo au départ et à l'arrivée, à l'heure la plus proche : vent, rafales, précipitations, neige, nébulosité, groupe
  météo ;
- Distance, compagnie (encodée avec une catégorie « inconnue » pour les compagnies absentes du BTS).

Jeu : 525 352 vols (annulés et déroutés exclus de la cible) ; découpage **temporel** (test = dernière semaine de
janvier, 120 972 vols jamais vus).

### 7.2 Modèles Spark MLlib

| Modèle | Usage | Résultat |
|---|---|---|
| **Random Forest** (100 arbres, profondeur 10 ; pipeline StringIndexer → OneHotEncoder → Imputer → VectorAssembler → StandardScaler) | Retard > 15 min | AUC **0,638**, PR-AUC 0,214 |
| **K-Means** (k choisi par silhouette entre 3 et 7) | Segments de passagers | k = 4, silhouette 0,56, accord avec les profils simulés (ARI) 0,32 |
| **ALS** (feedback implicite) | Recommandation de destinations | Hit rate@3 **0,58** contre 0,29 pour la popularité |

### 7.3 Comparaison avec d'autres familles

Même découpage, même seuil (choisi sur la validation) :

| Modèle | AUC | F1 |
|---|---|---|
| HistGradientBoosting (servi par l'API) | 0,630 | 0,295 |
| Random Forest (scikit-learn) | 0,629 | 0,291 |
| Réseau de neurones dense (Keras) | 0,624 | 0,289 |
| Régression logistique | 0,624 | 0,282 |
| Référence (taux constant) | 0,500 | 0,253 |

**Lecture** : tous les bons modèles plafonnent vers 0,63. La limite vient de l'information disponible avant le vol,
pas de l'algorithme : une grande partie des retards a des causes inconnues à l'avance (incident technique, retard de
l'avion précédent). Le modèle reste utile pour **classer** les vols par risque (un vol à 50 % est nettement plus à
risque qu'un vol à 10 %). La régression des minutes de retard ne fait pas mieux que la médiane (R² ≈ 0) :
résultat assumé et documenté.

Le modèle servi est le HistGradientBoosting (aussi bon que le Random Forest Spark, et servi sans Spark en quelques
millisecondes) ; le Random Forest MLlib est la référence Big Data, entraînée sur le même jeu.

### 7.4 Explicabilité

Pour chaque prédiction, l'API calcule la contribution de chaque variable (écart à la prédiction de référence) et le
site l'affiche (« le vent à l'arrivée augmente le risque de 6 points »).

## 8. MLOps : orchestration et suivi

### 8.1 Airflow

Trois DAG :

- **`dag_daily_pipeline`** (02:00 UTC) : Bronze et Silver (batch et flux), Gold, cube, réconciliation, catalogue,
  purge RGPD, export des features, validation Pandera, entraînement, évaluation, **promotion conditionnelle**
  (AUC ≥ 0,80 pour passer en Production, sinon Staging), chargement de la couche de service, notification ;
  `notify_failure` si une tâche échoue ;
- **`dag_drift_monitoring`** (08:00 UTC) : rapport Evidently (dérive des données et de la cible), métriques dans
  PostgreSQL → Prometheus → Grafana, alerte au-delà d'un seuil ;
- **`dag_retrain_trigger`** : réentraînement à la demande ou sur alerte de dérive ; le candidat n'est enregistré que
  s'il gagne au moins 0,01 d'AUC.

### 8.2 MLflow et versions

Chaque entraînement est un run MLflow (paramètres, métriques, modèle, commit Git, empreinte SHA-256 du jeu Gold).
Les modèles passent par le registre (Staging → Production) ; l'API charge la version en Production. Les données
brutes et le jeu de features sont versionnés avec DVC (stockage MinIO).

## 9. Restitution

- **Superset** : dashboard métier « Smart Aviation : retards et réservations », créé automatiquement
  (`scripts/superset_dashboard.py`) : indicateurs clés, retard par compagnie, par tranche horaire et météo, par jour,
  aéroports les plus en retard, réservations du site par destination et par jour (alimentées par le CDC),
  probabilité moyenne prédite par l'API. _[Capture d'écran.]_
- **Grafana** (temps réel) : requêtes et latence de l'API, prédictions par minute, distribution des probabilités,
  AUC en production, dérive ; alertes Prometheus → Alertmanager. _[Capture d'écran.]_
- **Site web** (React + FastAPI) : recherche et réservation de vols avec le risque de retard, tableau de bord en
  direct (WebSocket, vols réels AirLabs), page **Analyse** (exploration du cube avec forage), page **Gouvernance**,
  assistant conversationnel (RAG sur une base de connaissances, Ollama), notifications de risque. _[Captures.]_

## 10. Gouvernance, sécurité et RGPD

### 10.1 Catalogue de métadonnées

`src/governance/catalog.py` décrit les 28 jeux de données (sources, Bronze, Silver, Gold, service) :

- **métier** : description, responsable (rôle du trinôme), sensibilité, colonnes personnelles et mesure RGPD,
  conservation, contrôle qualité, tâche Airflow productrice ;
- **technique**, relevé chaque nuit par Spark (`build_catalog.py`) : schéma, lignes, version Delta, dernière
  opération, partitions, taille ;
- **lignage** amont → aval, affiché de façon interactive dans la page Gouvernance.

Choix : un catalogue intégré plutôt qu'OpenMetadata ou DataHub, qui demandent 4 à 6 Go de mémoire en plus
(Elasticsearch, serveur, base) sur un poste qui fait déjà tourner 27 conteneurs. Le format choisi (métadonnées
déclaratives + collecte automatique) est celui de ces outils, et pourrait y être exporté.

### 10.2 RGPD

- **Registre des traitements** : `docs/rgpd.md` (finalités, bases légales, données, conservation).
- **Minimisation** : e-mail et téléphone exclus par Debezium ; aucun nom dans Silver et Gold.
- **Droits** (page « Mon espace ») : export JSON de toutes les données (accès, portabilité), modification du profil,
  suppression du compte, désactivation des alertes.
- **Effacement de bout en bout** : PostgreSQL (suppression + pseudonymisation de la fiche, réservations passées
  gardées sans identité pour la comptabilité) → Kafka (CDC) → Silver ; puis job Spark `rgpd_purge` : suppression des
  événements CDC antérieurs dans Bronze, `VACUUM` ; registre `rgpd_demandes`. Testé : après la purge, Bronze ne
  contient plus le nom du passager.
- **Conservation** : messages des flux Bronze supprimés après 90 jours.

### 10.3 Sécurité

Mots de passe scrypt, sessions en cookie HttpOnly (empreinte SHA-256 en base), blocage après 5 échecs, jeton
d'administration, secrets hors Git (`.env`), réseaux Docker séparés, analyse statique (`bandit`, `flake8`).

## 11. Résultats et démonstration

Démonstration en direct (`scripts/demo.ps1`) :

1. Une réservation sur le site → visible en quelques secondes dans Kafka (Kafka UI, topic `bookings-cdc`).
2. Airflow : exécution du DAG quotidien, Bronze → Silver (Great Expectations) → Gold → cube → modèle.
3. MLflow : runs, métriques, modèle en Production.
4. Site : tableau de bord en direct (vols réels), prédiction expliquée d'un vol, page Analyse (cube), page
   Gouvernance (qualité, lignage, RGPD).
5. Superset : dashboard métier ; Grafana : supervision temps réel.
6. RGPD : export puis suppression d'un compte de test.

Tests automatisés : 251 tests unitaires, 19 tests Spark, 87 vérifications de bout en bout (Phase 9).

## 12. Limites et perspectives

| Limite | Perspective |
|---|---|
| Modèle entraîné sur des vols américains, appliqué à Casablanca | Accumuler les vols réels AirLabs de CMN (déjà stockés) et réentraîner sur ces données |
| AUC plafonnée à 0,63 avec les informations disponibles avant le vol | Ajouter la rotation des avions (retard du vol précédent), les NOTAM, la congestion en route |
| Un seul mois d'historique BTS | Charger 12 à 24 mois (saisonnalité) : même code, plus de ressources |
| Quota AirLabs gratuit : un relevé par heure | Offre payante ou source officielle de l'aéroport |
| Catalogue intégré, sans interface de recherche complète | Export vers OpenMetadata sur un serveur dédié |
| Tout tourne sur un poste (Docker Compose) | Kubernetes, Spark sur cluster, stockage objet managé |

## 13. Conclusion

Smart Aviation couvre la chaîne décisionnelle complète demandée : ingestion en flux et CDC, lakehouse Delta en
médaillon avec porte de qualité Great Expectations, cube Spark SQL, modèles Spark MLlib, orchestration Airflow avec
suivi MLflow, restitution Superset et Grafana, et gouvernance (catalogue, lignage, RGPD de bout en bout).
L'architecture Lambda répond au cas métier : un historique recalculé chaque nuit et des statuts de vols en temps réel,
réconciliés dans Gold. Le principal enseignement côté ML est qu'un modèle honnête (sans fuite de données) reste
limité par l'information connue avant le vol, mais suffit à classer les vols par risque et à prévenir les passagers.

---

## Annexes

### A. Commandes

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1                       # démarrage + vérifications
powershell -ExecutionPolicy Bypass -File scripts\spark-job.ps1 src/processing/gold_cube.py
python -m pytest -q tests
powershell -ExecutionPolicy Bypass -File scripts\test-phase9.ps1
```

### B. Structure du dépôt

```
dags/                Airflow (3 DAG)
docker/              images Airflow, API, Spark (Jupyter)
docs/                architecture, RGPD, benchmark, rapport, contribution
scripts/             démo, jobs Spark, tests de phase, Superset
src/ingestion/       producteurs Kafka, simulateurs, chargeurs historiques, Debezium
src/processing/      Bronze, Silver, Gold, Great Expectations, cube, réconciliation
src/ml/              modèles (scikit-learn, TensorFlow, Spark MLlib), benchmark
src/governance/      catalogue, purge RGPD
src/api/             FastAPI (prédiction, réservation, RGPD, analyse)
src/monitoring/      Prometheus, Alertmanager, Grafana, Evidently
web/                 site React
tests/               unitaires, Spark, DAG, intégration
```
