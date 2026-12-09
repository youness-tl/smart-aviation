"""Chargement des modèles depuis le registre MLflow, avec cache mémoire.

- Stage Production en priorité, sinon Staging (le classifieur actuel, AUC 0,63, n'atteint pas le seuil de promotion
  0,80 du DAG quotidien : il reste en Staging mais l'API doit pouvoir répondre)
- Cache : le modèle chargé est gardé en mémoire ; toutes les SA_MODEL_CHECK_S secondes (5 min) on vérifie la
  dernière version du registre et on recharge si une nouvelle version a été promue ; rechargement forcé après
  SA_MODEL_TTL_S (1 h) même sans changement
- Un registre injoignable n'arrête pas l'API : on garde le modèle en cache, sinon erreur 503 sur l'endpoint
"""
import json
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from src.api.config import settings

CLASSIFIER = "smart-aviation-delay-classifier"
REGRESSOR = "smart-aviation-delay-regressor"
ANOMALY = "smart-aviation-sensor-anomaly"
STAGES = ("Production", "Staging")


class ModelUnavailable(RuntimeError):
    pass


@dataclass
class Loaded:
    model: Any
    name: str
    version: str
    stage: str
    run_id: str
    tags: dict
    extra: dict
    loaded_at: float


def _client():
    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(settings.mlflow_uri)
    return MlflowClient()


def latest_version(client, name: str):
    """(version, stage) la plus récente en Production, sinon en Staging."""
    for stage in STAGES:
        versions = [v for v in client.search_model_versions(f"name='{name}'") if v.current_stage == stage]
        if versions:
            return max(versions, key=lambda v: int(v.version)), stage
    raise ModelUnavailable(f"aucune version Production ou Staging pour {name}")


def load_sklearn(client, version) -> tuple[Any, dict]:
    import mlflow.sklearn

    return mlflow.sklearn.load_model(f"models:/{version.name}/{version.version}"), {}


def load_keras_anomaly(client, version) -> tuple[Any, dict]:
    """Autoencodeur LSTM : fichier .keras (Keras 3) + configuration (seuil, normalisation) du run."""
    import keras

    dst = Path(tempfile.mkdtemp(prefix="sa-anomaly-"))
    keras_dir = Path(client.download_artifacts(version.run_id, "keras", str(dst)))
    config = json.loads(Path(client.download_artifacts(version.run_id, "anomaly_config.json", str(dst)))
                        .read_text(encoding="utf-8"))
    model = keras.models.load_model(next(keras_dir.glob("*.keras")), compile=False)
    return model, config


class RegistryModel:
    def __init__(self, name: str, loader: Callable, clock: Callable[[], float] = time.monotonic,
                 client_factory: Callable = _client):
        self.name, self.loader, self.clock, self.client_factory = name, loader, clock, client_factory
        self.current: Loaded | None = None
        self.last_check = -1e18
        self.lock = threading.Lock()

    def get(self) -> Loaded:
        now = self.clock()
        with self.lock:
            cached = self.current
            fresh = cached is not None and now - cached.loaded_at < settings.model_ttl_s
            if fresh and now - self.last_check < settings.model_check_s:
                return cached
            try:
                client = self.client_factory()
                version, stage = latest_version(client, self.name)
                self.last_check = now
                if fresh and version.version == cached.version and stage == cached.stage:
                    return cached
                model, extra = self.loader(client, version)
                self.current = Loaded(model, self.name, str(version.version), stage, version.run_id,
                                      dict(version.tags or {}), extra, now)
                return self.current
            except Exception as e:  # noqa: BLE001 - registre ou MinIO injoignable : on garde le cache
                if cached is not None:
                    self.last_check = now
                    return cached
                raise ModelUnavailable(f"{self.name} : {e}") from e

    def status(self) -> dict:
        c = self.current
        return {"loaded": c is not None, "version": c.version if c else None, "stage": c.stage if c else None}


classifier = RegistryModel(CLASSIFIER, load_sklearn)
regressor = RegistryModel(REGRESSOR, load_sklearn)
anomaly = RegistryModel(ANOMALY, load_keras_anomaly)
