"""Détection d'anomalies capteurs : autoencodeur LSTM (TensorFlow / Keras).

Entrée : séquences de 50 pas × 3 features = les 3 capteurs d'un avion (TEMPERATURE, VIBRATION, PRESSION),
chacun normalisé par ses seuils : (valeur - seuil_min) / (seuil_max - seuil_min) -> [0, 1] en fonctionnement normal.
(Ajouter seuil_min et seuil_max en features n'apporterait rien : ils sont constants par capteur.)

Architecture : LSTM(64) -> LSTM(32) -> Dense(16) | RepeatVector(50) -> LSTM(32) -> LSTM(64) -> Dense(3), perte MSE.
Entraînement sur 30 jours de fonctionnement NORMAL (simulateur, 1 lecture / 2 min, 10 avions, aucune anomalie).
Seuil d'anomalie = moyenne + 3 × écart-type de l'erreur de reconstruction sur la validation normale.
Évaluation : séquences normales jamais vues + séquences avec une anomalie injectée (même mécanisme que le simulateur).

Sorties : MLflow (expérience smart-aviation-anomaly, modèle enregistré smart-aviation-sensor-anomaly en Staging)
          + models/lstm_autoencoder.keras et models/lstm_autoencoder.json (seuil, normalisation) versionnés avec DVC.
Lancement : python -m src.ml.anomaly_detector [--days 30] [--epochs 8]
"""
import argparse
import json
import os
import sys

import numpy as np

from src.ingestion.simulator_producer import AIRCRAFT, SENSORS, SensorSimulator
from src.ml import common

SEQ_LEN = 50
SENSOR_ORDER = list(SENSORS)          # TEMPERATURE, VIBRATION, PRESSION
REGISTRY_NAME = "smart-aviation-sensor-anomaly"
EXPERIMENT = "smart-aviation-anomaly"


def normalize(sensor: str, value: float) -> float:
    _, lo, hi, _, _ = SENSORS[sensor]
    return (value - lo) / (hi - lo)


def simulate_series(n_steps: int, anomaly_rate: float = 0.0, seed: int = 0) -> np.ndarray:
    """Séries normalisées par avion : tableau (n_avions, n_steps, 3)."""
    sim = SensorSimulator(anomaly_rate=anomaly_rate, seed=seed)
    out = np.empty((len(AIRCRAFT), n_steps, len(SENSOR_ORDER)), dtype=np.float32)
    for t in range(n_steps):
        for a, aircraft in enumerate(AIRCRAFT):
            for s, sensor in enumerate(SENSOR_ORDER):
                out[a, t, s] = normalize(sensor, sim.reading(aircraft, sensor)["value"])
    return out


def windows(series: np.ndarray, stride: int) -> np.ndarray:
    """(n_avions, n_steps, 3) -> (n_séquences, 50, 3)."""
    seqs = [s[i:i + SEQ_LEN] for s in series for i in range(0, s.shape[0] - SEQ_LEN + 1, stride)]
    return np.stack(seqs).astype(np.float32)


def inject_anomalies(seqs: np.ndarray, seed: int = 1) -> np.ndarray:
    """Une lecture hors seuils par séquence (comme le simulateur : valeur 5 à 25 % au-delà d'un seuil)."""
    rng = np.random.default_rng(seed)
    out = seqs.copy()
    for k in range(len(out)):
        t, s = rng.integers(SEQ_LEN), rng.integers(out.shape[2])
        out[k, t, s] = 1 + rng.uniform(0.05, 0.25) if rng.random() < 0.5 else -rng.uniform(0.05, 0.25)
    return out


def build_model():
    from tensorflow import keras
    from tensorflow.keras import layers

    n = len(SENSOR_ORDER)
    model = keras.Sequential([
        keras.Input(shape=(SEQ_LEN, n)),
        layers.LSTM(64, return_sequences=True),
        layers.LSTM(32),
        layers.Dense(16, activation="relu"),
        layers.RepeatVector(SEQ_LEN),
        layers.LSTM(32, return_sequences=True),
        layers.LSTM(64, return_sequences=True),
        layers.TimeDistributed(layers.Dense(n)),
    ], name="lstm_autoencoder")
    model.compile(optimizer=keras.optimizers.Adam(1e-3), loss="mse")
    return model


def reconstruction_error(model, seqs: np.ndarray) -> np.ndarray:
    """Erreur max par pas de temps : une seule lecture aberrante suffit à signaler la séquence."""
    recon = model.predict(seqs, batch_size=512, verbose=0)
    return np.max(np.mean((recon - seqs) ** 2, axis=2), axis=1)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--step-min", type=int, default=2, help="minutes entre deux lectures simulées")
    p.add_argument("--epochs", type=int, default=8)
    p.add_argument("--no-register", action="store_true")
    args = p.parse_args(argv)
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    import tensorflow as tf

    tf.keras.utils.set_random_seed(42)
    steps = args.days * 24 * 60 // args.step_min
    series = simulate_series(steps, seed=42)
    cut = int(steps * 0.8)
    train = windows(series[:, :cut], stride=10)
    val = windows(series[:, cut:], stride=SEQ_LEN)
    test_normal = windows(simulate_series(2000, seed=7), stride=SEQ_LEN)
    test_anomalous = inject_anomalies(test_normal)

    mlflow = common.setup_mlflow(EXPERIMENT)
    import mlflow.tensorflow  # noqa: F401

    params = {"seq_len": SEQ_LEN, "n_features": len(SENSOR_ORDER), "days": args.days, "step_min": args.step_min,
              "epochs": args.epochs, "batch_size": 256, "n_train_sequences": len(train), "threshold_rule": "mean+3std"}
    with mlflow.start_run(run_name="lstm_autoencoder") as run:
        mlflow.set_tags({"git_commit": common.git_commit(), "model_family": "tensorflow", "task": "sensor_anomaly",
                         "data": "simulateur IoT (fonctionnement normal)"})
        mlflow.log_params(params)
        model = build_model()
        hist = model.fit(train, train, validation_data=(val, val), epochs=args.epochs, batch_size=256,
                         shuffle=True, verbose=2)
        for epoch, (loss, vloss) in enumerate(zip(hist.history["loss"], hist.history["val_loss"])):
            mlflow.log_metrics({"loss": loss, "val_loss": vloss}, step=epoch)
        val_err = reconstruction_error(model, val)
        threshold = float(val_err.mean() + 3 * val_err.std())
        err_normal = reconstruction_error(model, test_normal)
        err_anom = reconstruction_error(model, test_anomalous)
        metrics = {"threshold": threshold,
                   "false_positive_rate": float(np.mean(err_normal > threshold)),
                   "detection_rate": float(np.mean(err_anom > threshold))}
        mlflow.log_metrics(metrics)
        common.MODELS_DIR.mkdir(exist_ok=True)
        path = common.MODELS_DIR / "lstm_autoencoder.keras"
        model.save(path)
        meta = {"threshold": threshold, "seq_len": SEQ_LEN, "sensor_order": SENSOR_ORDER,
                "normalization": {s: {"min": SENSORS[s][1], "max": SENSORS[s][2]} for s in SENSOR_ORDER},
                "error": "max sur les pas de temps de la MSE entre capteurs", "run_id": run.info.run_id, **metrics}
        (common.MODELS_DIR / "lstm_autoencoder.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        mlflow.log_artifact(str(path), "keras")
        mlflow.log_dict(meta, "anomaly_config.json")
        mlflow.tensorflow.log_model(model, "model")
        run_id = run.info.run_id
    common.log.info("anomaly_model_trained", **{k: round(v, 5) for k, v in metrics.items()})
    if not args.no_register:
        version = common.register(mlflow, run_id, "model", REGISTRY_NAME, {"threshold": round(threshold, 6)})
        common.log.info("model_registered", name=REGISTRY_NAME, version=version, stage="Staging")
    return 0


if __name__ == "__main__":
    sys.exit(main())
