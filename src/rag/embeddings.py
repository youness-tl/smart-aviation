"""Embeddings multilingues (fastembed / ONNX, ~220 Mo, sans PyTorch).

Modèle : sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (384 dimensions = colonne vector(384) de la
table embeddings). Choisi plutôt que sentence-transformers (~2 Go avec PyTorch) : même famille de modèle, exécuté
en ONNX. Les vecteurs sont normalisés : distance cosinus pgvector (<=>) = 1 - produit scalaire.
"""
import os
import threading

import numpy as np

DIM = 384
_model = None
_lock = threading.Lock()


def model():
    global _model
    with _lock:
        if _model is None:
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            from fastembed import TextEmbedding

            from src.api.config import settings

            _model = TextEmbedding(settings.embed_model, cache_dir=settings.embed_cache)
    return _model


def embed(texts: list[str]) -> list[np.ndarray]:
    vectors = [np.asarray(v, dtype=np.float32) for v in model().embed(texts)]
    return [v / (np.linalg.norm(v) or 1.0) for v in vectors]


def to_pgvector(v: np.ndarray) -> str:
    """Littéral pgvector '[x1,x2,...]' (passé en paramètre puis converti par ::vector)."""
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"
