# ============================================================
#  Image de l'API Smart Aviation (FastAPI + modèles MLflow + RAG)
#  Python 3.12 comme l'hôte et Airflow : les modèles scikit-learn / Keras sont rechargés à l'identique
#  (le cahier des charges citait 3.11-slim). Contexte de construction : racine du projet.
# ============================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    SA_EMBED_CACHE=/opt/fastembed SA_AIRPORTS_CSV=/app/data/reference/airports.csv \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1 TF_CPP_MIN_LOG_LEVEL=2

RUN useradd --create-home --uid 10001 api
WORKDIR /app
COPY docker/api/requirements-api.txt /tmp/requirements-api.txt
RUN pip install -r /tmp/requirements-api.txt

# Modèle d'embeddings téléchargé à la construction : pas de téléchargement au premier appel
RUN python -c "from fastembed import TextEmbedding; \
TextEmbedding('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', cache_dir='/opt/fastembed')" \
 && chown -R api /opt/fastembed

COPY src/ /app/src/
COPY docs/knowledge/ /app/docs/knowledge/
COPY data/reference/airports.csv /app/data/reference/airports.csv

USER api
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=8)"
CMD ["uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
