# Comment Smart Aviation prédit les retards

## Le modèle
Un modèle de gradient boosting (scikit-learn) estime la probabilité qu'un vol parte avec plus de 15 minutes de retard. Il a été entraîné sur l'historique public des vols intérieurs américains du Bureau of Transportation Statistics (BTS), janvier 2024, croisé avec la météo horaire Open-Meteo.

## Informations utilisées
- l'heure, le jour de la semaine et le mois du départ (heure locale) ;
- la distance du vol et la compagnie ;
- le retard moyen des 7 derniers jours à l'aéroport de départ et sur la route, le taux d'annulation récent de la compagnie ;
- l'intensité du trafic prévu à l'aéroport ;
- la météo prévue au départ et à l'arrivée (vent, rafales, précipitations, neige, nuages).

L'identité des aéroports n'est pas utilisée directement : le modèle raisonne sur leurs conditions (trafic, météo, retards récents).

## Fiabilité et limites
- Sur des vols jamais vus, le modèle distingue les vols retardés des autres avec une AUC d'environ 0,63 : c'est mieux que le hasard (0,5) mais loin d'une certitude.
- Pour les aéroports absents de l'historique BTS (par exemple Casablanca ou Paris), les statistiques récentes sont inconnues et la prédiction repose surtout sur l'heure, la compagnie et la météo : elle est moins fiable.
- La « confiance » affichée indique l'écart entre la probabilité et le seuil de décision, pas une garantie.
- Le modèle est réentraîné et surveillé automatiquement (dérive des données) par les pipelines Airflow.
