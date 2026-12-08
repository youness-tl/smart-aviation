# Données (gérées par DVC)

| Dossier           | Contenu                                   |
|-------------------|-------------------------------------------|
| `raw/bts/`        | CSV BTS ou Kaggle (entraînement)          |
| `raw/weather/`    | Historique Open-Meteo (Parquet)           |
| `raw/opensky/`    | Mouvements ADS-B OpenSky                  |
| `reference/`      | `airports.csv` OurAirports                |

Ces dossiers ne contiennent aucun fichier suivi par Git : DVC refuse de prendre en charge
un dossier dont Git suit déjà un fichier (`.gitkeep` compris). Ils n'existent donc pas
après un `git clone` ; `dvc pull` les recrée, et les chargeurs les créent s'ils manquent.

```powershell
dvc add data/raw/bts data/raw/weather data/raw/opensky data/reference
dvc push
```
