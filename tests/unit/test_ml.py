"""Phase 4 : découpage temporel, prétraitement, seuils, métriques, autoencodeur (sans MLflow ni Spark)."""
from datetime import date, timedelta

import numpy as np
import pandas as pd

from src.ml import anomaly_detector as ad
from src.ml import common
from src.ml.cause_classifier import cause_metrics
from src.ml.delay_classifier import best_threshold, classification_metrics
from src.ml.delay_regressor import regression_metrics
from src.ml.split import split_date, validation_date
from src.ml.split import test_days as n_test_days
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES


def test_split_one_month_uses_last_week():
    assert n_test_days(date(2024, 1, 1), date(2024, 1, 31)) == 7
    assert split_date(date(2024, 1, 1), date(2024, 1, 31)) == date(2024, 1, 25)


def test_split_one_year_uses_last_two_months():
    assert split_date(date(2025, 1, 1), date(2025, 12, 31)) == date(2025, 11, 1)


def test_validation_is_before_test():
    v = validation_date(date(2024, 1, 1), date(2024, 1, 25))
    assert date(2024, 1, 1) < v < date(2024, 1, 25)


def synthetic(n_days=31, per_day=40, seed=0):
    rng = np.random.default_rng(seed)
    rows = []
    for d in range(n_days):
        for _ in range(per_day):
            wind = rng.uniform(0, 60)
            row = {c: rng.normal() for c in NUMERIC_FEATURES}
            row.update(dep_wind_speed_kmh=wind, dep_hour_local=int(rng.integers(5, 23)),
                       avg_dep_delay_7d_origin=None if d < 1 else rng.normal(10, 5),
                       airline_iata=str(rng.choice(["AA", "DL", "UA"])), dep_weather_group="clair",
                       arr_weather_group="pluie", flight_date=date(2024, 1, 1) + timedelta(days=d))
            row["is_delayed"] = int(wind + rng.normal(0, 10) > 40)
            row["delay_minutes"] = max(0.0, wind - 30 + rng.normal(0, 5))
            rows.append(row)
    return pd.DataFrame(rows)


def test_temporal_split_has_no_overlap():
    s = common.temporal_split(synthetic())
    assert s.fit["flight_date"].max() < s.val["flight_date"].min()
    assert s.train["flight_date"].max() < s.test["flight_date"].min()
    assert len(s.fit) + len(s.val) == len(s.train) and s.info["test_start"] == "2024-01-25"


def test_pipeline_handles_unknown_airline_and_missing_history():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.pipeline import Pipeline

    df = synthetic()
    pipe = Pipeline([("prep", common.preprocessor()), ("model", HistGradientBoostingClassifier(max_iter=30))])
    pipe.fit(common.X(df), df["is_delayed"])
    cmn = df.head(5).copy()
    cmn["airline_iata"] = "AT"                      # Royal Air Maroc : absente de l'entraînement
    cmn["avg_dep_delay_7d_origin"] = None           # pas d'historique pour CMN
    proba = pipe.predict_proba(common.X(cmn))[:, 1]
    assert proba.shape == (5,) and np.all((proba >= 0) & (proba <= 1))
    names = pipe.named_steps["prep"].get_feature_names_out()
    assert "missingindicator_avg_dep_delay_7d_origin" in names
    assert not any(n.startswith(("dep_iata", "arr_iata")) for n in names)
    assert set(CATEGORICAL_FEATURES) <= set(common.X(df).columns)


def test_threshold_and_metrics():
    y = np.array([0, 0, 0, 1, 1])
    p = np.array([0.1, 0.2, 0.35, 0.4, 0.9])
    t = best_threshold(y, p)
    assert 0.35 < t <= 0.4
    m = classification_metrics(y, p, t)
    assert m["auc"] == 1.0 and m["f1"] == 1.0 and m["positive_rate"] == 0.4


def test_regression_and_cause_metrics():
    r = regression_metrics([20, 40, 100], [20, 40, 70], baseline_value=40)
    assert r["mae"] == 10 and r["mae_baseline_median"] == 80 / 3 and r["mae_gain_vs_baseline"] > 0
    c = cause_metrics(["nas", "nas", "weather"], ["nas", "weather", "weather"])
    assert round(c["accuracy"], 3) == 0.667 and round(c["accuracy_baseline_majority"], 3) == 0.667


def test_dvc_hash(tmp_path):
    f = tmp_path / "features_ml.dvc"
    f.write_text("outs:\n- md5: abc123.dir\n  size: 10\n  path: features_ml\n", encoding="utf-8")
    assert common.dvc_hash(f) == "abc123.dir"
    assert common.dvc_hash(tmp_path / "absent.dvc") == "untracked"


def test_sensor_windows_normal_and_injected():
    series = ad.simulate_series(120, seed=3)
    assert series.shape == (10, 120, 3) and series.min() >= 0 and series.max() <= 1
    seqs = ad.windows(series, stride=50)
    assert seqs.shape == (10 * 2, 50, 3)
    bad = ad.inject_anomalies(seqs)
    assert ((bad > 1) | (bad < 0)).any(axis=(1, 2)).all()      # une lecture hors seuils par séquence


def test_autoencoder_shape():
    model = ad.build_model()
    out = model.predict(np.zeros((2, ad.SEQ_LEN, 3), dtype=np.float32), verbose=0)
    assert out.shape == (2, ad.SEQ_LEN, 3)
