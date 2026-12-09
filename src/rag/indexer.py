"""Indexation RAG : docs/knowledge/*.md -> morceaux -> embeddings -> PostgreSQL pgvector (table embeddings).

- Découpage par section (titres ##), sections longues coupées à ~900 caractères avec chevauchement de 150 ;
  chaque morceau commence par le titre du document et de la section (meilleur contexte pour la recherche)
- Idempotent : les morceaux d'un fichier sont remplacés (DELETE source + INSERT) ; un fichier inchangé
  (même empreinte SHA-256) n'est pas ré-encodé
- Index HNSW cosinus créé par scripts/init-postgres.sql

Lancement : python -m src.rag.indexer [--force]
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from src.ingestion.common import PROJECT_ROOT, get_logger

KNOWLEDGE_DIR = PROJECT_ROOT / "docs" / "knowledge"
MAX_CHARS, OVERLAP = 900, 150
log = get_logger("rag_indexer")


def chunk_markdown(text: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[dict]:
    lines = text.strip().splitlines()
    title = lines[0].lstrip("# ").strip() if lines and lines[0].startswith("#") else "Document"
    sections, current, heading = [], [], title
    for line in lines[1:]:
        if line.startswith("## "):
            if "".join(current).strip():
                sections.append((heading, "\n".join(current).strip()))
            heading, current = line.lstrip("# ").strip(), []
        else:
            current.append(line)
    if "".join(current).strip():
        sections.append((heading, "\n".join(current).strip()))
    chunks = []
    for heading, body in sections:
        prefix = title if heading == title else f"{title} — {heading}"
        start = 0
        while start < len(body):
            end = min(len(body), start + max_chars)
            if end < len(body):                   # coupe en fin de phrase ou de ligne si possible
                cut = max(body.rfind("\n", start, end), body.rfind(". ", start, end))
                end = cut + 1 if cut > start + max_chars // 2 else end
            chunks.append({"title": title, "section": heading, "content": f"{prefix}\n{body[start:end].strip()}"})
            if end >= len(body):
                break
            start = max(end - overlap, start + 1)
    return chunks


def index_file(cur, path: Path, force: bool = False) -> int:
    from src.rag.embeddings import embed, to_pgvector

    text = path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode()).hexdigest()
    source = path.name
    cur.execute("SELECT metadata->>'sha256' FROM embeddings WHERE source = %s LIMIT 1", (source,))
    row = cur.fetchone()
    if row and row[0] == digest and not force:
        return 0
    chunks = chunk_markdown(text)
    vectors = embed([c["content"] for c in chunks])
    cur.execute("DELETE FROM embeddings WHERE source = %s", (source,))
    for i, (c, v) in enumerate(zip(chunks, vectors)):
        meta = {"title": c["title"], "section": c["section"], "chunk": i, "sha256": digest}
        cur.execute("INSERT INTO embeddings (content, embedding, source, metadata) VALUES (%s, %s::vector, %s, %s)",
                    (c["content"], to_pgvector(v), source, json.dumps(meta, ensure_ascii=False)))
    return len(chunks)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--force", action="store_true", help="ré-encode même les fichiers inchangés")
    args = p.parse_args(argv)
    from src.api.db import cursor

    files = sorted(KNOWLEDGE_DIR.glob("*.md"))
    with cursor() as cur:
        counts = {f.name: index_file(cur, f, args.force) for f in files}
        names = [f.name for f in files]
        cur.execute("DELETE FROM embeddings WHERE source LIKE %s AND NOT (source = ANY(%s))", ("%.md", names))
        cur.execute("SELECT count(*) FROM embeddings")
        total = cur.fetchone()[0]
    log.info("indexed", files=len(files), new_chunks=sum(counts.values()), total_chunks=total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
