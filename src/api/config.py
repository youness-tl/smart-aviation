"""Configuration de l'API (variables d'environnement, valeurs par défaut sûres).

Dans Docker les services s'appellent postgres, mlflow, minio, ollama ; sur l'hôte (tests, développement) on passe
par localhost. Aucun secret n'a de valeur par défaut : ils viennent de .env.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

from src.ingestion.common import PROJECT_ROOT, load_env

load_env()
IN_DOCKER = Path("/.dockerenv").exists()


def _host(service: str) -> str:
    return service if IN_DOCKER else "localhost"


@dataclass(frozen=True)
class Settings:
    pg_host: str = os.environ.get("SA_PG_HOST", _host("postgres"))
    pg_port: int = int(os.environ.get("SA_PG_PORT", "5432"))
    pg_db: str = os.environ.get("POSTGRES_DB", "smart_aviation")
    pg_user: str = os.environ.get("POSTGRES_USER", "")
    pg_password: str = field(default=os.environ.get("POSTGRES_PASSWORD", ""), repr=False)
    mlflow_uri: str = os.environ.get("SA_MLFLOW_URI", f"http://{_host('mlflow')}:5000")
    s3_endpoint: str = os.environ.get("SA_S3_ENDPOINT_URL", f"http://{_host('minio')}:9000")
    # LLM : Ollama de l'hôte Windows (GPU) ; depuis un conteneur il est joint via host.docker.internal
    ollama_url: str = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434" if IN_DOCKER
                                     else "http://127.0.0.1:11434")
    ollama_model: str = os.environ.get("OLLAMA_MODEL", "qwen3.5:4b")
    llm_timeout_s: float = float(os.environ.get("SA_LLM_TIMEOUT_S", "90"))
    embed_model: str = os.environ.get("SA_EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
    embed_cache: str = os.environ.get("SA_EMBED_CACHE", str(PROJECT_ROOT / ".cache" / "fastembed"))
    airports_csv: Path = Path(os.environ.get("SA_AIRPORTS_CSV", PROJECT_ROOT / "data" / "reference" / "airports.csv"))
    airlabs_key: str = field(default=os.environ.get("AIRLABS_API_KEY", ""), repr=False)
    model_ttl_s: int = int(os.environ.get("SA_MODEL_TTL_S", "3600"))
    model_check_s: int = int(os.environ.get("SA_MODEL_CHECK_S", "300"))
    rag_top_k: int = int(os.environ.get("SA_RAG_TOP_K", "4"))
    rag_min_similarity: float = float(os.environ.get("SA_RAG_MIN_SIMILARITY", "0.5"))
    index_on_startup: bool = os.environ.get("SA_INDEX_ON_STARTUP", "true").lower() == "true"
    cors_origins: tuple = tuple(os.environ.get("SA_CORS_ORIGINS",
                                               "http://localhost:8085,http://localhost:5173").split(","))
    # Site web (Phase 9)
    admin_token: str = field(default=os.environ.get("ADMIN_TOKEN", ""), repr=False)   # vide : pages admin coupées
    airflow_url: str = os.environ.get("AIRFLOW_URL", "http://airflow-webserver:8080" if IN_DOCKER
                                      else "http://localhost:8082")
    grafana_url: str = os.environ.get("SA_GRAFANA_PUBLIC_URL", "http://localhost:3000")   # vue par le navigateur
    dashboard_refresh_s: int = int(os.environ.get("SA_DASHBOARD_REFRESH_S", "900"))     # prédictions des routes
    ws_interval_s: float = float(os.environ.get("SA_WS_INTERVAL_S", "5"))
    notify_interval_s: int = int(os.environ.get("SA_NOTIFY_INTERVAL_S", "900"))   # notifications de risque (0 = jamais)
    notify_horizon_h: int = int(os.environ.get("SA_NOTIFY_HORIZON_H", "72"))      # départs concernés
    live_interval_min: int = int(os.environ.get("SA_LIVE_INTERVAL_MIN", "60"))   # vols réels AirLabs (0 = jamais)
    live_stale_h: int = int(os.environ.get("SA_LIVE_STALE_H", "3"))   # au-delà, retour au programme simulé


settings = Settings()

# MLflow lit ses identifiants S3 (artefacts dans MinIO) dans l'environnement
os.environ["MLFLOW_S3_ENDPOINT_URL"] = settings.s3_endpoint
os.environ.setdefault("AWS_ACCESS_KEY_ID", os.environ.get("MINIO_ROOT_USER", ""))
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", os.environ.get("MINIO_ROOT_PASSWORD", ""))
