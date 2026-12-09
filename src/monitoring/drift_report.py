"""Rapport quotidien de qualité ML (Evidently 0.4) et règles d'alerte.

generate_daily_report(reference, current, output_path) :
  - DataDriftPreset    : dérive de chaque feature et de la probabilité prédite (colonne prediction)
  - TargetDriftPreset  : dérive de la cible is_delayed (seulement si le jeu courant est étiqueté)
  - DataQualityPreset  : valeurs manquantes, plages
  - AUC sur le jeu courant s'il est étiqueté (« AUC en production » : vols réels dont on connaît l'issue)

drift_score = part des colonnes en dérive (0 à 1) : le prompt d'origine lisait dataset_drift, qui est un booléen ;
les seuils 0,3 / 0,5 n'ont de sens que sur une proportion.

Les étiquettes arrivent après coup (on ne sait qu'un vol est en retard qu'une fois posé) : le jeu courant étiqueté est
la période la plus récente des features Gold (jamais vue à l'entraînement), les prédictions de l'API du jour servent
à la dérive des features seulement.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

TARGET = "is_delayed"
PREDICTION = "prediction"

# Seuils d'alerte (aussi codés dans les règles Prometheus src/monitoring/alertmanager_rules.yml)
DRIFT_ORANGE = 0.3     # notification à l'équipe
DRIFT_RED = 0.5        # réentraînement obligatoire
AUC_RED = 0.75
NULL_RATE_MAX = 0.05


@dataclass(frozen=True)
class Alert:
    name: str
    severity: str      # orange | rouge | qualite
    message: str


def alerts_for(metrics: dict) -> list[Alert]:
    """Règles d'alerte du rapport (pures, testées)."""
    out = []
    drift = metrics.get("drift_score")
    if drift is not None and drift > DRIFT_RED:
        out.append(Alert("DataDriftHigh", "rouge",
                         f"dérive {drift:.0%} des colonnes > {DRIFT_RED:.0%} : réentraînement obligatoire"))
    elif drift is not None and drift > DRIFT_ORANGE:
        out.append(Alert("DataDriftModerate", "orange", f"dérive {drift:.0%} des colonnes > {DRIFT_ORANGE:.0%}"))
    auc = metrics.get("auc")
    if auc is not None and auc < AUC_RED:
        out.append(Alert("ModelAUCDegraded", "rouge", f"AUC {auc:.3f} < {AUC_RED}"))
    nulls = metrics.get("max_null_rate")
    if nulls is not None and nulls > NULL_RATE_MAX:
        out.append(Alert("DataQualityNulls", "qualite",
                         f"{nulls:.1%} de valeurs manquantes ({metrics.get('max_null_column')}) > {NULL_RATE_MAX:.0%}"))
    return out


def alert_level(alerts: list[Alert]) -> int:
    """0 = aucune, 1 = qualité / orange, 2 = rouge (exposé à Prometheus)."""
    return max((2 if a.severity == "rouge" else 1 for a in alerts), default=0)


def null_rates(df: pd.DataFrame, columns: list[str]) -> pd.Series:
    return df[columns].isna().mean().sort_values(ascending=False)


def roc_auc(y_true, y_score) -> float | None:
    from sklearn.metrics import roc_auc_score

    y = pd.Series(y_true).dropna()
    if y.nunique() < 2:
        return None
    return float(roc_auc_score(y.astype(int), pd.Series(y_score).loc[y.index]))


def daily_auc(current: pd.DataFrame, day_column: str = "flight_date") -> dict[str, float]:
    """AUC jour par jour du jeu courant étiqueté : la courbe « AUC en production »."""
    if TARGET not in current or day_column not in current:
        return {}
    out = {}
    for day, part in current.groupby(day_column):
        value = roc_auc(part[TARGET], part[PREDICTION])
        if value is not None:
            out[str(day)] = round(value, 4)
    return out


def generate_daily_report(reference: pd.DataFrame, current: pd.DataFrame, output_path: str | None,
                          numerical: list[str], categorical: list[str]) -> tuple[dict, object]:
    """reference / current : features + colonne prediction (+ is_delayed si étiqueté). Retourne (métriques, rapport)."""
    from evidently import ColumnMapping
    from evidently.metric_preset import DataDriftPreset, DataQualityPreset, TargetDriftPreset
    from evidently.report import Report

    labelled = TARGET in current and TARGET in reference and current[TARGET].notna().any()
    presets = [DataDriftPreset(), DataQualityPreset()] + ([TargetDriftPreset()] if labelled else [])
    columns = numerical + categorical + [PREDICTION]
    keep = columns + ([TARGET] if labelled else [])
    mapping = ColumnMapping(target=TARGET if labelled else None, prediction=None,
                            numerical_features=numerical + [PREDICTION], categorical_features=categorical)
    report = Report(metrics=presets)
    report.run(reference_data=reference[keep], current_data=current[keep], column_mapping=mapping)
    if output_path:
        report.save_html(output_path)

    results = report.as_dict()["metrics"]
    dataset = next(m["result"] for m in results if m["metric"] == "DatasetDriftMetric")
    table = next(m["result"] for m in results if m["metric"] == "DataDriftTable")
    by_column = {c: r for c, r in table["drift_by_columns"].items() if c != TARGET}
    nulls = null_rates(current, numerical + categorical)
    metrics = {
        "drift_score": round(float(dataset["share_of_drifted_columns"]), 4),
        "dataset_drift": bool(dataset["dataset_drift"]),
        "n_drifted_features": int(sum(r["drift_detected"] for r in by_column.values())),
        "n_columns": len(by_column),
        "feature_drift": {c: {"score": round(float(r["drift_score"]), 4), "drifted": bool(r["drift_detected"]),
                              "test": r["stattest_name"]} for c, r in sorted(by_column.items())},
        "drifted_columns": sorted(c for c, r in by_column.items() if r["drift_detected"]),
        "prediction_drift": bool(by_column.get(PREDICTION, {}).get("drift_detected", False)),
        "max_null_rate": round(float(nulls.iloc[0]), 4) if len(nulls) else 0.0,
        "max_null_column": nulls.index[0] if len(nulls) else None,
        "labelled": bool(labelled),
        "n_reference": len(reference), "n_current": len(current),
    }
    if labelled:
        target = table["drift_by_columns"].get(TARGET) or {}
        metrics["target_drift"] = bool(target.get("drift_detected", False))
        metrics["auc"] = roc_auc(current[TARGET], current[PREDICTION])
        metrics["auc_reference"] = roc_auc(reference[TARGET], reference[PREDICTION])
        metrics["delay_rate"] = round(float(current[TARGET].mean()), 4)
        metrics["delay_rate_reference"] = round(float(reference[TARGET].mean()), 4)
        metrics["daily_auc"] = daily_auc(current)
    metrics["alerts"] = [a.__dict__ for a in alerts_for(metrics)]
    metrics["alert_level"] = alert_level(alerts_for(metrics))
    return metrics, report
