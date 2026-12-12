"""Collecte automatique des métadonnées techniques des tables Delta (catalogue de gouvernance).

Pour chaque jeu Delta du catalogue (src/governance/catalog.py) : schéma (colonnes, types), nombre de lignes,
version Delta, date et type de la dernière opération, colonnes de partition, taille.
Sortie : data/governance/catalog_technique.json, lue par l'API (GET /catalog).

Lancement : scripts/spark-job.ps1 src/governance/build_catalog.py   (tâche Airflow « catalog » du DAG quotidien)
"""
import json
import sys
from datetime import datetime, timezone

from src.governance.catalog import DATASETS
from src.processing.spark_common import DATA_DIR, spark_session, table_exists, write_text_shared


def describe(spark, path: str) -> dict | None:
    from delta.tables import DeltaTable

    if not table_exists(spark, path):
        return None
    detail = spark.sql(f"DESCRIBE DETAIL delta.`{path}`").first()
    last = DeltaTable.forPath(spark, path).history(1).first()
    df = spark.read.format("delta").load(path)
    return {
        "columns": [{"name": f.name, "type": f.dataType.simpleString(), "nullable": f.nullable} for f in df.schema],
        "rows": df.count(),
        "delta_version": int(last["version"]),
        "last_operation": last["operation"],
        "last_modified": last["timestamp"].replace(tzinfo=timezone.utc).isoformat(),
        "partition_columns": list(detail["partitionColumns"] or []),
        "size_bytes": int(detail["sizeInBytes"] or 0),
        "files": int(detail["numFiles"] or 0),
    }


def main() -> int:
    spark = spark_session("build_catalog")
    tables = {}
    for d in DATASETS:
        if d["format"] != "delta":
            continue
        try:
            tables[d["location"]] = describe(spark, d["location"])
        except Exception as e:  # noqa: BLE001 - une table illisible n'empêche pas le reste du catalogue
            tables[d["location"]] = {"error": str(e)[:200]}
        info = tables[d["location"]]
        print(f"CATALOG {d['name']}: " + ("absente" if info is None else
                                          info.get("error") or f"{info['rows']} lignes, v{info['delta_version']}"))
    body = {"scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tables": tables}
    write_text_shared(f"{DATA_DIR}/governance/catalog_technique.json", json.dumps(body, ensure_ascii=False, indent=2))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
