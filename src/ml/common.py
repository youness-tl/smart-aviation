"""Outils communs à l'entraînement (hôte) : données, découpage temporel, prétraitement, MLflow."""
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from src.ingestion.common import PROJECT_ROOT, get_logger, load_env
from src.ml.split import split_date, validation_date
from src.processing.feature_contract import CATEGORICAL_FEATURES, FEATURE_COLUMNS, NUMERIC_FEATURES

FEATURES_PATH = PROJECT_ROOT / "data" / "processed" / "features_ml"
MODELS_DIR = PROJECT_ROOT / "models"
CANDIDATES_DIR = PROJECT_ROOT / "data" / "processed" / "candidates"   # modèles en attente de comparaison
EXPERIMENT = "smart-aviation-delay"

log = get_logger("ml")


@dataclass
class Split:
    train: pd.DataFrame       # entraînement complet (fit + validation)
    fit: pd.DataFrame         # partie ajustement
    val: pd.DataFrame         # partie validation (seuil de décision)
    test: pd.DataFrame        # période la plus récente, jamais vue
    info: dict


def load_features(path: Path = FEATURES_PATH) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df["flight_date"] = pd.to_datetime(df["flight_date"]).dt.date
    for c in CATEGORICAL_FEATURES:
        df[c] = df[c].astype(str)
    return df


def temporal_split(df: pd.DataFrame) -> Split:
    lo, hi = df["flight_date"].min(), df["flight_date"].max()
    first_test = split_date(lo, hi)
    first_val = validation_date(lo, first_test)
    train = df[df["flight_date"] < first_test]
    test = df[df["flight_date"] >= first_test]
    fit, val = train[train["flight_date"] < first_val], train[train["flight_date"] >= first_val]
    info = {"train_start": str(lo), "val_start": str(first_val), "test_start": str(first_test), "test_end": str(hi),
            "n_fit": len(fit), "n_val": len(val), "n_test": len(test)}
    return Split(train, fit, val, test, info)


def preprocessor():
    """Imputation (avec indicateur de valeur manquante) + one-hot de la compagnie et des groupes météo.

    handle_unknown="ignore" : une compagnie jamais vue (ex. AT, Royal Air Maroc) est codée « autre » (tous les bits à 0),
    l'équivalent du StringIndexer(handleInvalid="keep") de Spark. Pas de StandardScaler : inutile pour des arbres.
    """
    from sklearn.compose import ColumnTransformer
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import OneHotEncoder

    return ColumnTransformer([
        ("num", SimpleImputer(strategy="median", add_indicator=True), NUMERIC_FEATURES),
        ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_FEATURES),
    ], verbose_feature_names_out=False)


def X(df: pd.DataFrame) -> pd.DataFrame:
    return df[FEATURE_COLUMNS]


# ---------------------------------------------------------------- MLflow
def setup_mlflow(experiment: str = EXPERIMENT):
    """Connexion depuis l'hôte : les URL de .env visent le réseau Docker, on passe par localhost."""
    load_env()
    import mlflow

    from src.processing.register_dataset import host_url

    os.environ["MLFLOW_S3_ENDPOINT_URL"] = host_url(os.environ.get("MLFLOW_S3_ENDPOINT_URL", ""), "http://localhost:9000")
    os.environ.setdefault("AWS_ACCESS_KEY_ID", os.environ.get("MINIO_ROOT_USER", ""))
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", os.environ.get("MINIO_ROOT_PASSWORD", ""))
    mlflow.set_tracking_uri(host_url(os.environ.get("MLFLOW_TRACKING_URI", ""), "http://localhost:5000"))
    mlflow.set_experiment(experiment)
    return mlflow


def git_commit(root: Path = PROJECT_ROOT) -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return _git_commit_from_files(root)


def _git_commit_from_files(root: Path) -> str:
    """Sans binaire git (conteneur Airflow) : lit .git/HEAD, puis la référence ou packed-refs."""
    git = root / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head
        ref = head.split(" ", 1)[1].strip()
        if (git / ref).exists():
            return (git / ref).read_text(encoding="utf-8").strip()
        for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    except OSError:
        pass
    return "unknown"


def data_fingerprint(path: Path = FEATURES_PATH) -> str:
    """SHA-256 du contenu d'un dossier, stable d'une machine à l'autre.

    Les noms de fichiers sont ignorés (Spark y met un UUID à chaque export) : seule compte la liste triée des
    empreintes des fichiers.

    Contrairement au hash du fichier .dvc, il reflète les données réellement présentes : un export fait par Airflow
    change l'empreinte même tant que `dvc add` n'a pas été relancé sur l'hôte.
    """
    import hashlib

    if not path.exists():
        return "absent"
    files = (p for p in path.rglob("*") if p.is_file() and not p.name.startswith((".", "_")))
    digests = sorted(hashlib.sha256(f.read_bytes()).hexdigest() for f in files)
    return hashlib.sha256(" ".join(digests).encode()).hexdigest()


def dvc_hash(dvc_file: Path) -> str:
    """md5 du dossier enregistré dans le fichier .dvc (identifie exactement les données d'entraînement)."""
    if not dvc_file.exists():
        return "untracked"
    for line in dvc_file.read_text(encoding="utf-8").splitlines():
        line = line.strip().lstrip("- ")
        if line.startswith("md5:"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def lineage_tags(split: Split) -> dict:
    tags = {"git_commit": git_commit(),
            "dvc_dataset_hash": dvc_hash(FEATURES_PATH.parent / "features_ml.dvc"),
            "dataset_fingerprint": data_fingerprint(),
            "split": "temporal", **{f"split_{k}": str(v) for k, v in split.info.items()}}
    return tags


def register(mlflow, run_id: str, artifact: str, name: str, tags: dict | None = None) -> str:
    """Enregistre le modèle dans le registre MLflow et le passe en Staging (l'ancienne version Staging est archivée)."""
    from mlflow.tracking import MlflowClient

    version = mlflow.register_model(f"runs:/{run_id}/{artifact}", name).version
    client = MlflowClient()
    client.transition_model_version_stage(name, version, stage="Staging", archive_existing_versions=True)
    for k, v in (tags or {}).items():
        client.set_model_version_tag(name, version, k, str(v))
    return version


def save_local(model, name: str, metadata: dict, directory: Path = MODELS_DIR) -> Path:
    """Copie locale : models/<name>.joblib + <name>.json (models/ est versionné avec DVC)."""
    import joblib

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.joblib"
    joblib.dump(model, path, compress=3)
    (directory / f"{name}.json").write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")
    return path
