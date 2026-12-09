# Profils de voyageurs et recommandations de destinations

Smart Aviation regroupe les passagers en segments à partir de leurs réservations des 12 derniers mois : fréquence des voyages, prix moyen, part en classe affaires, distance et part de long-courrier, délai entre réservation et départ, voyages en été ou le week-end, nombre de destinations, taux d'annulation. La segmentation utilise l'algorithme K-Means (Spark MLlib) ; le nombre de segments est choisi automatiquement.

Les recommandations de destinations utilisent le filtrage collaboratif ALS : on propose à un passager des destinations appréciées par des voyageurs aux habitudes proches, qu'il n'a pas encore visitées.

Important : dans la version de démonstration, les réservations sont des données SIMULÉES (passagers fictifs). Les segments et recommandations illustrent la méthode et ne décrivent pas de vrais clients.
