# Comparaison des modèles

_Généré le 2026-12-10 14:00 UTC par `python -m src.ml.benchmark` ; mêmes données, même découpage et mêmes règles de seuil que les modèles du projet._

## 1. Retard au départ (> 15 min) : classification

Test : dernière semaine de janvier 2024 (120 972 vols jamais vus), seuil de décision choisi sur la validation (F1).

| Modèle | Famille | AUC | PR-AUC | F1 | Précision | Rappel | Entraînement | Prédiction (1 000 vols) |
|---|---|---|---|---|---|---|---|---|
| **HistGradientBoosting (utilisé)** | boosting | **0,630** | 0,208 | 0,295 | 0,206 | 0,517 | 26,2 s | 11,3 ms |
| Random Forest | ensemble d'arbres | 0,629 | 0,200 | 0,291 | 0,207 | 0,492 | 28,7 s | 3,8 ms |
| Régression logistique | linéaire | 0,624 | 0,211 | 0,282 | 0,208 | 0,438 | 2,5 s | 1,4 ms |
| Réseau de neurones dense (Keras) | deep learning | 0,624 | 0,204 | 0,289 | 0,200 | 0,519 | 32,9 s | 3,1 ms |
| Arbre de décision | arbre | 0,599 | 0,185 | 0,283 | 0,178 | 0,692 | 7,2 s | 1,4 ms |
| Naive Bayes gaussien | probabiliste | 0,598 | 0,187 | 0,277 | 0,193 | 0,491 | 1,9 s | 5,9 ms |
| Référence (taux constant) | baseline | 0,500 | 0,145 | 0,253 | 0,145 | 1,000 | 1,6 s | 2,1 ms |

## 2. Minutes de retard (vols en retard) : régression

| Modèle | Famille | MAE (min) | RMSE (min) | R² | Entraînement |
|---|---|---|---|---|---|
| Réseau de neurones dense (Keras) | deep learning | 44,0 | 99,0 | -0,053 | 8,9 s |
| **HistGradientBoosting (utilisé)** | boosting | **44,0** | 98,4 | -0,041 | 9,1 s |
| Référence (médiane) | baseline | 44,6 | 99,3 | -0,060 | 0,3 s |
| Régression Ridge | linéaire | 52,2 | 95,6 | 0,018 | 0,9 s |
| Random Forest | ensemble d'arbres | 52,9 | 95,1 | 0,028 | 26,7 s |
| Arbre de décision | arbre | 53,7 | 96,4 | 0,002 | 1,5 s |

## 3. Anomalies des capteurs

Taux de détection par type d'anomalie (seuil fixé sur des séquences normales de validation).

| Modèle | Famille | Faux positifs | Hors seuils | Capteur figé | Oscillation | AUC oscillation |
|---|---|---|---|---|---|---|
| ACP (reconstruction) | linéaire | 0,8% | 100,0% | 5,8% | 100,0% | 1,000 |
| Autoencodeur dense (Keras) | deep learning | 1,8% | 100,0% | 1,5% | 100,0% | 1,000 |
| **Autoencodeur LSTM (utilisé)** | deep learning | 1,8% | 100,0% | 1,2% | 100,0% | 1,000 |
| Z-score par capteur | statistique | 1,8% | 100,0% | 1,2% | 100,0% | 0,999 |
| Règle de seuils (min/max) | règle | 0,0% | 100,0% | 0,0% | 0,0% | 0,999 |
| Isolation Forest | ensemble d'arbres | 1,0% | 1,0% | 1,5% | 36,2% | 0,980 |
## Conclusions

- **Retard (classification)** : le HistGradientBoosting utilisé est le meilleur (AUC 0,630), mais tous les bons
  modèles sont entre 0,62 et 0,63, réseau de neurones compris. La limite vient des données disponibles avant le vol
  (horaire, route, compagnie, météo, statistiques récentes), pas du choix du modèle.
- **Minutes de retard (régression)** : aucun modèle ne fait vraiment mieux que la médiane (R² proche de 0). Une fois
  qu'un vol est en retard, sa durée dépend surtout de causes qu'on ne connaît pas à l'avance. Le boosting et le réseau
  de neurones optimisent l'erreur absolue (MAE) ; Ridge, l'arbre et le Random Forest optimisent l'erreur quadratique :
  leur RMSE est un peu meilleure, leur MAE nettement moins bonne.
- **Anomalies capteurs** : toutes les méthodes détectent 100 % des valeurs hors seuils et des oscillations ; aucune ne
  détecte un capteur figé, car le bruit du simulateur est faible et sans structure temporelle. Sur ces données
  simulées, l'autoencodeur LSTM n'apporte pas de gain par rapport à un z-score ou à une ACP ; son intérêt viendrait
  avec des données réelles ayant des dépendances dans le temps (cycles de vol, montée en température…).
