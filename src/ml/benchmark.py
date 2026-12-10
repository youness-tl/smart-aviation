"""Comparaison des modèles du projet avec d'autres familles de modèles, dans les MÊMES conditions.

Trois tâches, chacune évaluée exactement comme le modèle utilisé par le projet :
1. Retard au départ (> 15 min), classification : découpage temporel de common.temporal_split, seuil de décision
   choisi sur la validation (F1), métriques sur la semaine de test jamais vue.
   Modèles : référence (taux constant), régression logistique, arbre de décision, Naive Bayes, Random Forest,
   HistGradientBoosting (UTILISÉ), réseau de neurones dense (deep learning, Keras).
2. Minutes de retard (vols en retard), régression : référence (médiane), Ridge, arbre, Random Forest,
   HistGradientBoosting (UTILISÉ), réseau de neurones dense (Keras).
3. Anomalies capteurs : règle de seuils, z-score, Isolation Forest, ACP, autoencodeur dense, autoencodeur LSTM
   (UTILISÉ, modèle models/lstm_autoencoder.keras). Deux scénarios : valeur hors seuils (celui du simulateur) et
   anomalies SUBTILES restant dans les seuils (capteur figé, oscillation anormale) ; seuil = moyenne + 3 écarts-types
   des scores sur des séquences normales de validation, comme le modèle du projet.

Sorties : data/processed/metrics/benchmark.json, docs/benchmark.md, un run MLflow par modèle (expérience
smart-aviation-benchmark ; --no-mlflow pour s'en passer).
Lancement : python -m src.ml.benchmark [--tasks classification,regression,anomaly] [--no-mlflow]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np

from src.ml import common

OUT_JSON = common.PROJECT_ROOT / "data" / "processed" / "metrics" / "benchmark.json"
OUT_MD = common.PROJECT_ROOT / "docs" / "benchmark.md"
EXPERIMENT = "smart-aviation-benchmark"
SEED = 42


# ---------------------------------------------------------------- réseau dense (Keras), pour tableaux de features
class KerasMLP:
    """Perceptron multicouche (deep learning) : Dense(128) -> Dropout -> Dense(64) -> Dropout -> Dense(32) -> sortie."""

    def __init__(self, task: str, epochs: int = 20):
        self.task, self.epochs, self.model = task, epochs, None

    def _build(self, n_in: int):
        from tensorflow import keras
        from tensorflow.keras import layers

        out = layers.Dense(1, activation="sigmoid" if self.task == "classification" else None)
        model = keras.Sequential([keras.Input(shape=(n_in,)),
                                  layers.Dense(128, activation="relu"), layers.Dropout(0.2),
                                  layers.Dense(64, activation="relu"), layers.Dropout(0.2),
                                  layers.Dense(32, activation="relu"), out])
        if self.task == "classification":
            model.compile(keras.optimizers.Adam(1e-3), loss="binary_crossentropy", metrics=[keras.metrics.AUC()])
        else:
            model.compile(keras.optimizers.Adam(1e-3), loss="mae")
        return model

    def fit(self, X, y):
        import tensorflow as tf

        tf.keras.utils.set_random_seed(SEED)
        X = np.asarray(X, dtype=np.float32)
        y = np.asarray(y, dtype=np.float32)
        self.model = self._build(X.shape[1])
        weights = None
        if self.task == "classification":   # même équilibrage des classes que les arbres (class_weight="balanced")
            pos = y.mean()
            weights = {0: 0.5 / (1 - pos), 1: 0.5 / pos}
        stop = tf.keras.callbacks.EarlyStopping(patience=3, restore_best_weights=True)
        self.model.fit(X, y, epochs=self.epochs, batch_size=1024, validation_split=0.1, class_weight=weights,
                       callbacks=[stop], verbose=0)
        self.epochs_run = len(self.model.history.history["loss"])
        return self

    def predict_proba(self, X):
        p = self.model.predict(np.asarray(X, dtype=np.float32), batch_size=4096, verbose=0).ravel()
        return np.column_stack([1 - p, p])

    def predict(self, X):
        return self.model.predict(np.asarray(X, dtype=np.float32), batch_size=4096, verbose=0).ravel()


def pipeline(model, scale: bool):
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    steps = [("prep", common.preprocessor())]
    if scale:   # modèles sensibles à l'échelle (linéaires, réseaux de neurones) ; inutile pour les arbres
        steps.append(("scale", StandardScaler()))
    return Pipeline(steps + [("model", model)])


# ---------------------------------------------------------------- 1. classification du retard
def classification_models() -> dict:
    from sklearn.dummy import DummyClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.naive_bayes import GaussianNB
    from sklearn.tree import DecisionTreeClassifier

    from src.ml.delay_classifier import candidates

    used = candidates(SEED)
    return {
        "Référence (taux constant)": ("baseline", pipeline(DummyClassifier(strategy="prior"), False)),
        "Régression logistique": ("linéaire", pipeline(LogisticRegression(max_iter=500, class_weight="balanced"), True)),
        "Naive Bayes gaussien": ("probabiliste", pipeline(GaussianNB(), True)),
        "Arbre de décision": ("arbre", pipeline(DecisionTreeClassifier(
            max_depth=12, min_samples_leaf=50, class_weight="balanced", random_state=SEED), False)),
        "Random Forest": ("ensemble d'arbres", pipeline(used["delay_rf"][0], False)),
        "HistGradientBoosting (utilisé)": ("boosting", pipeline(used["delay_gbt"][0], False)),
        "Réseau de neurones dense (Keras)": ("deep learning", pipeline(KerasMLP("classification"), True)),
    }


def run_classification(mlflow) -> list[dict]:
    from src.ml.delay_classifier import best_threshold, classification_metrics

    split = common.temporal_split(common.load_features())
    results = []
    for name, (family, pipe) in classification_models().items():
        t0 = time.perf_counter()
        pipe.fit(common.X(split.fit), split.fit["is_delayed"])
        train_s = time.perf_counter() - t0
        threshold = best_threshold(split.val["is_delayed"], pipe.predict_proba(common.X(split.val))[:, 1])
        t1 = time.perf_counter()
        proba = pipe.predict_proba(common.X(split.test))[:, 1]
        predict_ms = (time.perf_counter() - t1) / len(split.test) * 1000 * 1000   # ms pour 1 000 vols
        m = classification_metrics(split.test["is_delayed"], proba, threshold)
        row = {"model": name, "family": family, "used": "utilisé" in name, "threshold": round(threshold, 4),
               **{k: round(float(v), 4) for k, v in m.items()}, "train_s": round(train_s, 1),
               "predict_ms_per_1000": round(predict_ms, 2)}
        results.append(row)
        log_run(mlflow, "classification", row)
        common.log.info("benchmark_classification", model=name, auc=row["auc"], f1=row["f1"], train_s=row["train_s"])
    return results


# ---------------------------------------------------------------- 2. régression des minutes de retard
def regression_models() -> dict:
    from sklearn.dummy import DummyRegressor
    from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
    from sklearn.linear_model import Ridge
    from sklearn.tree import DecisionTreeRegressor

    from src.ml.delay_regressor import PARAMS

    return {
        "Référence (médiane)": ("baseline", pipeline(DummyRegressor(strategy="median"), False)),
        "Régression Ridge": ("linéaire", pipeline(Ridge(alpha=1.0), True)),
        "Arbre de décision": ("arbre", pipeline(DecisionTreeRegressor(
            max_depth=10, min_samples_leaf=50, random_state=SEED), False)),
        "Random Forest": ("ensemble d'arbres", pipeline(RandomForestRegressor(n_estimators=100, max_depth=12,
                                                                              min_samples_leaf=20, n_jobs=-1,
                                                                              random_state=SEED), False)),
        "HistGradientBoosting (utilisé)": ("boosting", pipeline(HistGradientBoostingRegressor(
            **PARAMS, early_stopping=True, random_state=SEED), False)),
        "Réseau de neurones dense (Keras)": ("deep learning", pipeline(KerasMLP("regression"), True)),
    }


def run_regression(mlflow) -> list[dict]:
    from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

    df = common.load_features()
    split = common.temporal_split(df[df["delay_minutes"] > 15])   # même population que delay_regressor
    y_train, y_test = split.train["delay_minutes"], split.test["delay_minutes"]
    results = []
    for name, (family, pipe) in regression_models().items():
        t0 = time.perf_counter()
        pipe.fit(common.X(split.train), y_train)
        train_s = time.perf_counter() - t0
        pred = pipe.predict(common.X(split.test))
        row = {"model": name, "family": family, "used": "utilisé" in name,
               "mae": round(float(mean_absolute_error(y_test, pred)), 2),
               "rmse": round(float(np.sqrt(mean_squared_error(y_test, pred))), 2),
               "r2": round(float(r2_score(y_test, pred)), 4), "train_s": round(train_s, 1)}
        results.append(row)
        log_run(mlflow, "regression", row)
        common.log.info("benchmark_regression", model=name, mae=row["mae"], train_s=row["train_s"])
    return results


# ---------------------------------------------------------------- 3. anomalies capteurs
def subtle_anomalies(seqs: np.ndarray, kind: str, seed: int = 2) -> np.ndarray:
    """Anomalies qui restent DANS les seuils, sur 25 pas d'un capteur : « fige » (capteur bloqué sur sa valeur) ou
    « oscillation » (va-et-vient de ±0,25 autour de sa moyenne)."""
    rng = np.random.default_rng(seed)
    out = seqs.copy()
    for k in range(len(out)):
        s, t = rng.integers(out.shape[2]), rng.integers(0, out.shape[1] - 25)
        if kind == "fige":
            out[k, t:t + 25, s] = out[k, t, s]
        else:
            centre = float(np.clip(out[k, t:t + 25, s].mean(), 0.3, 0.7))
            out[k, t:t + 25, s] = centre + 0.25 * np.where(np.arange(25) % 2, 1, -1)
    return np.clip(out, 0.0, 1.0)


def anomaly_scorers(train: np.ndarray) -> dict:
    """Chaque méthode renvoie une fonction score(séquences) : plus le score est haut, plus c'est anormal."""
    from sklearn.decomposition import PCA
    from sklearn.ensemble import IsolationForest
    from tensorflow import keras
    from tensorflow.keras import layers

    from src.ml.anomaly_detector import reconstruction_error

    flat = train.reshape(len(train), -1)
    mu, sd = train.reshape(-1, train.shape[2]).mean(0), train.reshape(-1, train.shape[2]).std(0) + 1e-6

    iso = IsolationForest(n_estimators=200, random_state=SEED, n_jobs=-1).fit(flat)
    pca = PCA(n_components=0.95, random_state=SEED).fit(flat)

    keras.utils.set_random_seed(SEED)
    dense = keras.Sequential([keras.Input(shape=(flat.shape[1],)), layers.Dense(64, activation="relu"),
                              layers.Dense(16, activation="relu"), layers.Dense(64, activation="relu"),
                              layers.Dense(flat.shape[1])])
    dense.compile(keras.optimizers.Adam(1e-3), loss="mse")
    dense.fit(flat, flat, epochs=15, batch_size=256, validation_split=0.1, verbose=0,
              callbacks=[keras.callbacks.EarlyStopping(patience=3, restore_best_weights=True)])
    lstm = keras.models.load_model(common.MODELS_DIR / "lstm_autoencoder.keras")

    def recon_max(reconstruct, s):
        """Comme le modèle LSTM : erreur quadratique moyenne entre capteurs, maximum sur les pas de temps."""
        f = s.reshape(len(s), -1)
        return np.max(np.mean(((reconstruct(f) - f).reshape(s.shape)) ** 2, axis=2), axis=1)

    return {
        "Règle de seuils (min/max)": ("règle", lambda s: np.max(np.maximum(s - 1, -s), axis=(1, 2))),
        "Z-score par capteur": ("statistique", lambda s: np.max(np.abs((s - mu) / sd), axis=(1, 2))),
        "Isolation Forest": ("ensemble d'arbres", lambda s: -iso.score_samples(s.reshape(len(s), -1))),
        "ACP (reconstruction)": ("linéaire", lambda s: recon_max(lambda f: pca.inverse_transform(pca.transform(f)), s)),
        "Autoencodeur dense (Keras)": ("deep learning",
                                       lambda s: recon_max(lambda f: dense.predict(f, batch_size=1024, verbose=0), s)),
        "Autoencodeur LSTM (utilisé)": ("deep learning", lambda s: reconstruction_error(lstm, s)),
    }


def run_anomaly(mlflow, days: int = 30) -> list[dict]:
    from sklearn.metrics import roc_auc_score

    from src.ml.anomaly_detector import SEQ_LEN, inject_anomalies, simulate_series, windows

    steps = days * 24 * 60 // 2                         # mêmes données que l'entraînement du modèle LSTM
    series = simulate_series(steps, seed=42)
    cut = int(steps * 0.8)
    train = windows(series[:, :cut], stride=10)
    val = windows(series[:, cut:], stride=SEQ_LEN)
    normal = windows(simulate_series(2000, seed=7), stride=SEQ_LEN)
    scenarios = {"hors_seuils": inject_anomalies(normal), "fige": subtle_anomalies(normal, "fige"),
                 "oscillation": subtle_anomalies(normal, "oscillation")}
    results = []
    for name, (family, score) in anomaly_scorers(train).items():
        t0 = time.perf_counter()
        v = score(val)
        threshold = float(v.mean() + 3 * v.std())
        if family == "règle":
            threshold = 0.0                              # la règle : toute valeur hors [min, max] est une anomalie
        s_norm = score(normal)
        row = {"model": name, "family": family, "used": "utilisé" in name,
               "false_positive_rate": round(float(np.mean(s_norm > threshold)), 4)}
        for scen, seqs in scenarios.items():
            s_an = score(seqs)
            row[f"detection_{scen}"] = round(float(np.mean(s_an > threshold)), 4)
            row[f"auc_{scen}"] = round(float(roc_auc_score(np.r_[np.zeros(len(s_norm)), np.ones(len(s_an))],
                                                           np.r_[s_norm, s_an])), 4)
        row["score_s"] = round(time.perf_counter() - t0, 1)
        results.append(row)
        log_run(mlflow, "anomaly", row)
        common.log.info("benchmark_anomaly", model=name, fpr=row["false_positive_rate"],
                        det=row["detection_hors_seuils"], det_frozen=row["detection_fige"], det_osc=row["detection_oscillation"])
    return results


# ---------------------------------------------------------------- MLflow et rapport
def log_run(mlflow, task: str, row: dict) -> None:
    if mlflow is None:
        return
    with mlflow.start_run(run_name=f"{task}: {row['model']}"):
        mlflow.set_tags({"task": f"benchmark_{task}", "family": row["family"], "used_by_project": str(row["used"])})
        mlflow.log_metrics({k: v for k, v in row.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})


def fmt(v, pct=False, digits=3):
    if pct:
        return f"{v:.1%}".replace(".", ",")
    return f"{v:.{digits}f}".replace(".", ",") if isinstance(v, float) else str(v)


def write_markdown(report: dict) -> None:
    lines = ["# Comparaison des modèles", "",
             f"_Généré le {report['generated_at'][:16].replace('T', ' ')} UTC par `python -m src.ml.benchmark` ; "
             "mêmes données, même découpage et mêmes règles de seuil que les modèles du projet._", ""]
    if c := report.get("classification"):
        lines += ["## 1. Retard au départ (> 15 min) : classification", "",
                  f"Test : dernière semaine de janvier 2024 ({report['split']['n_test']:,} vols jamais vus), "
                  .replace(",", " ", 1) + "seuil de décision choisi sur la validation (F1).", "",
                  "| Modèle | Famille | AUC | PR-AUC | F1 | Précision | Rappel | Entraînement "
                  "| Prédiction (1 000 vols) |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in sorted(c, key=lambda r: -r["auc"]):
            b = "**" if r["used"] else ""
            lines.append(f"| {b}{r['model']}{b} | {r['family']} | {b}{fmt(r['auc'])}{b} | {fmt(r['pr_auc'])} | "
                         f"{fmt(r['f1'])} | {fmt(r['precision'])} | {fmt(r['recall'])} | "
                         f"{fmt(r['train_s'], digits=1)} s | {fmt(r['predict_ms_per_1000'], digits=1)} ms |")
        lines.append("")
    if g := report.get("regression"):
        lines += ["## 2. Minutes de retard (vols en retard) : régression", "",
                  "| Modèle | Famille | MAE (min) | RMSE (min) | R² | Entraînement |", "|---|---|---|---|---|---|"]
        for r in sorted(g, key=lambda r: r["mae"]):
            b = "**" if r["used"] else ""
            lines.append(f"| {b}{r['model']}{b} | {r['family']} | {b}{fmt(r['mae'], digits=1)}{b} | "
                         f"{fmt(r['rmse'], digits=1)} | {fmt(r['r2'])} | {fmt(r['train_s'], digits=1)} s |")
        lines.append("")
    if a := report.get("anomaly"):
        lines += ["## 3. Anomalies des capteurs", "",
                  "Taux de détection par type d'anomalie (seuil fixé sur des séquences normales de validation).", "",
                  "| Modèle | Famille | Faux positifs | Hors seuils | Capteur figé | Oscillation | AUC oscillation |",
                  "|---|---|---|---|---|---|---|"]
        for r in sorted(a, key=lambda r: -r["auc_oscillation"]):
            b = "**" if r["used"] else ""
            lines.append(f"| {b}{r['model']}{b} | {r['family']} | {fmt(r['false_positive_rate'], True)} | "
                         f"{fmt(r['detection_hors_seuils'], True)} | {fmt(r['detection_fige'], True)} | "
                         f"{fmt(r['detection_oscillation'], True)} | {fmt(r['auc_oscillation'])} |")
        lines.append("")
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tasks", default="classification,regression,anomaly")
    p.add_argument("--no-mlflow", action="store_true")
    args = p.parse_args(argv)
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    tasks = set(args.tasks.split(","))
    mlflow = None
    if not args.no_mlflow:
        try:
            mlflow = common.setup_mlflow(EXPERIMENT)
        except Exception as e:  # noqa: BLE001 - la comparaison reste utile sans MLflow
            common.log.warning("mlflow_unavailable", detail=str(e)[:150])
    report = json.loads(OUT_JSON.read_text(encoding="utf-8")) if OUT_JSON.exists() else {}
    report["split"] = common.temporal_split(common.load_features()).info
    if "classification" in tasks:
        report["classification"] = run_classification(mlflow)
    if "regression" in tasks:
        report["regression"] = run_regression(mlflow)
    if "anomaly" in tasks:
        report["anomaly"] = run_anomaly(mlflow)
    report["generated_at"] = datetime.now(timezone.utc).isoformat()
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown(report)
    print(f"Résultats : {OUT_JSON} et {OUT_MD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
