# Gouvernance et RGPD

## 1. Registre des traitements (art. 30)

| Traitement | Finalité | Base légale | Données | Personnes | Conservation |
|---|---|---|---|---|---|
| Comptes du site | Connexion, profil, préférences de voyage | Contrat (art. 6.1.b) | Nom, prénom, e-mail, téléphone, empreinte du mot de passe (scrypt), préférences | Clients inscrits | Durée du compte ; effacement sur demande |
| Réservations | Vente et suivi des billets | Contrat ; obligation légale (pièces comptables) | Identifiant passager, vol, classe, siège, prix | Clients | 10 ans, sans identité après effacement du compte |
| Alertes de retard | Prévenir le passager d'un risque de retard | Intérêt légitime ; désactivable (opposition, art. 21) | Vol, probabilité, message | Clients avec un vol à venir | Durée du compte |
| Assistant de réservation | Répondre et réserver en langage naturel | Contrat | Messages échangés | Clients connectés | Effaçable par le client ; supprimé avec le compte |
| Segmentation et recommandations | Proposer des destinations | Intérêt légitime | Historique de voyages (agrégé), segment | Clients | Recalculé chaque nuit ; supprimé avec le compte |
| Lakehouse (Bronze CDC) | Historique technique, rejeu | Intérêt légitime | Événements CDC (nom, prénom ; e-mail et téléphone exclus) | Clients | Flux : 90 jours ; événements d'une personne effacée : purgés |

Données de démonstration : les passagers simulés portent des noms de code (`SIM-00042`) et des e-mails en
`@sim.example.com` ; aucun e-mail ni SMS n'est réellement envoyé.

## 2. Droits des personnes (page « Mon espace »)

| Droit | Mise en œuvre |
|---|---|
| Accès et portabilité (art. 15, 20) | Bouton « Télécharger mes données » : `GET /me/data-export`, JSON de toutes les données du compte (profil, préférences, réservations, notifications, conversations, sessions, segment, recommandations). |
| Rectification (art. 16) | Formulaire « Mon profil ». |
| Effacement (art. 17) | Bouton « Supprimer mon compte » (mot de passe + « SUPPRIMER ») : `POST /me/delete`. |
| Opposition (art. 21) | Préférence « Recevoir les notifications de risque de retard ». |

### Chaîne de l'effacement

1. **PostgreSQL** (une transaction, `src/api/privacy.py`) : suppression des sessions, du compte, des conversations,
   des notifications, du segment et des recommandations ; annulation des réservations à venir ; fiche passager
   **pseudonymisée** (nom et prénom remplacés, e-mail et téléphone effacés). Les réservations passées restent
   attachées à un identifiant sans identité (art. 17.3 : obligation de conserver les pièces comptables).
   La demande est inscrite au registre `rgpd_demandes`.
2. **Kafka → Silver** : Debezium transmet la fiche pseudonymisée ; Silver ne stocke de toute façon aucun nom.
3. **Bronze** (job Spark `src/governance/rgpd_purge.py`, tâche Airflow quotidienne) : suppression (`DELETE`
   Delta) des événements CDC de la personne **antérieurs** à l'effacement ; l'événement d'effacement est gardé
   pour qu'un rejeu reproduise l'état effacé. Puis `VACUUM` (7 jours, minimum de Delta) : les anciens fichiers
   Parquet, qui contiennent encore les lignes supprimées, sont effacés physiquement. La date de purge est notée
   dans le registre (`GET /admin/rgpd`).

Vérifié de bout en bout : après la purge, Bronze ne garde que l'événement « Effacé » du passager, et Silver n'a ni
nom ni prénom.

## 3. Minimisation et pseudonymisation

- Debezium exclut `passagers.email` et `passagers.telephone` (`column.exclude.list`) : ils n'entrent jamais dans Kafka.
- Les tables `comptes` et `sessions` (mots de passe, jetons) ne sont pas captées par Debezium.
- Silver `bookings_passagers` ne garde que l'identifiant, la date de création et `sim_ref` (nom de code des seuls
  passagers simulés, utilisé pour évaluer la segmentation) ; nom et prénom ne sont pas copiés.
- Gold et les modèles n'utilisent que des identifiants techniques.

## 4. Sécurité

- Mots de passe : scrypt (sel aléatoire), jamais journalisés ; blocage après 5 échecs.
- Sessions : jeton aléatoire de 256 bits en cookie HttpOnly / SameSite ; la base n'en garde que l'empreinte SHA-256.
- Administration : jeton `ADMIN_TOKEN` (en-tête `X-Admin-Token`), comparaison à temps constant.
- Secrets : fichier `.env` non versionné ; clés d'API (AirLabs) jamais écrites dans les journaux ni les erreurs.
- Réseau : services répartis en trois réseaux Docker (`net-kafka`, `net-spark`, `net-app`).
- Analyse statique : `bandit` et `flake8` dans les tests.

## 5. Catalogue de métadonnées

`src/governance/catalog.py` décrit chaque jeu de données (28 au total, des sources au service) :

- **métadonnées métier** : couche, description, responsable (rôle du trinôme), sensibilité (publique, interne,
  pseudonymisée, personnelle), colonnes personnelles et mesure RGPD, durée de conservation, contrôle qualité,
  tâche Airflow qui le produit, jeux amont ;
- **métadonnées techniques**, relevées automatiquement chaque nuit par `src/governance/build_catalog.py` (Spark) :
  schéma, nombre de lignes, version Delta, dernière opération, partitions, taille ; et pour PostgreSQL, colonnes et
  volumes lus dans `information_schema` ;
- **lignage** déduit des jeux amont.

Consultation : `GET /catalog` et page **Gouvernance** du site (onglets Qualité, Catalogue, Lignage, RGPD).
Un test vérifie que le catalogue est cohérent : pas de doublon, pas d'amont inconnu, pas de donnée personnelle sans
mesure RGPD.
