"""Great Expectations à l'entrée de la couche Silver.

Les suites d'attentes sont construites à partir de quality_rules.py (une seule définition des règles) :
  required -> expect_column_values_to_not_be_null
  ranges   -> expect_column_values_to_be_between
  allowed  -> expect_column_values_to_be_in_set
  + présence des colonnes et, en sortie, unicité de la clé métier.

Deux contrôles par table (silver_layer.py) :
- « entree » : données typées venant de Bronze, AVANT le tri valide/quarantaine. Une part de lignes invalides
  est tolérée (elles partent en quarantaine) ; au-delà de SA_GE_MIN_VALID (95 % de lignes conformes par
  attente), le job échoue : Silver n'est pas écrit et Airflow signale l'échec (porte de qualité).
- « sortie » : lignes retenues pour Silver ; tout doit être conforme (mostly = 1) et la clé unique.

En flux (micro-batchs), le contrôle d'entrée est journalisé sans bloquer le flux.
Résultats : data/quality/great_expectations/<table>/latest_<etape>.json (+ historique.jsonl), lus par l'API
(GET /quality) et le site (page Qualité).
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

GE_DIR = "quality/great_expectations"


class QualityGateError(RuntimeError):
    """Trop de lignes non conformes à l'entrée de Silver : la table n'est pas écrite."""


def min_valid() -> float:
    return float(os.environ.get("SA_GE_MIN_VALID", "0.95"))


def expectations(rules: dict, keys: list[str] | None = None, mostly: float = 1.0) -> list[tuple[str, dict]]:
    """Suite d'attentes (nom de la méthode GE, arguments) déduite des règles de quality_rules.py."""
    columns = list(dict.fromkeys([*rules["required"], *rules["ranges"], *rules["allowed"]]))
    suite: list[tuple[str, dict]] = [("expect_column_to_exist", {"column": c}) for c in columns]
    suite += [("expect_column_values_to_not_be_null", {"column": c, "mostly": mostly}) for c in rules["required"]]
    suite += [("expect_column_values_to_be_between", {"column": c, "min_value": lo, "max_value": hi, "mostly": mostly})
              for c, (lo, hi) in rules["ranges"].items()]
    suite += [("expect_column_values_to_be_in_set", {"column": c, "value_set": list(v), "mostly": mostly})
              for c, v in rules["allowed"].items()]
    if keys:
        suite.append(("expect_compound_columns_to_be_unique", {"column_list": list(keys)}) if len(keys) > 1
                     else ("expect_column_values_to_be_unique", {"column": keys[0]}))
    return suite


def run_suite(dataset, suite: list[tuple[str, dict]]) -> list[dict]:
    """Exécute la suite sur un dataset GE (PandasDataset ou SparkDFDataset)."""
    out = []
    for method, kwargs in suite:
        r = getattr(dataset, method)(**kwargs, result_format="BASIC")
        res = r.result or {}
        out.append({
            "expectation": method,
            "column": kwargs.get("column") or ",".join(kwargs.get("column_list", [])),
            "success": bool(r.success),
            "unexpected_percent": round(float(res.get("unexpected_percent") or 0.0), 4),
            "unexpected_count": int(res.get("unexpected_count") or 0),
            "mostly": kwargs.get("mostly", 1.0),
        })
    return out


def summarize(table: str, stage: str, results: list[dict], rows: int) -> dict:
    ok = sum(r["success"] for r in results)
    return {"table": table, "stage": stage, "rows": rows, "success": ok == len(results),
            "evaluated": len(results), "successful": ok, "success_percent": round(100 * ok / max(len(results), 1), 1),
            "validated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "engine": "great_expectations", "results": results}


def save(summary: dict, data_dir: str | os.PathLike) -> Path:
    """Dernier résultat par table et étape + historique (une ligne JSON par validation)."""
    from src.processing.spark_common import write_text_shared

    folder = Path(str(data_dir)) / GE_DIR / summary["table"]
    path = folder / f"latest_{summary['stage']}.json"
    write_text_shared(path, json.dumps(summary, ensure_ascii=False, indent=2))
    with open(folder / "historique.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({k: v for k, v in summary.items() if k != "results"}, ensure_ascii=False) + "\n")
    return path


def validate_spark(df, rules: dict, table: str, stage: str, keys: list[str] | None = None,
                   enforce: bool = True, data_dir: str | None = None) -> dict:
    """Valide un DataFrame Spark avec Great Expectations ; lève QualityGateError si enforce et échec."""
    from great_expectations.dataset import SparkDFDataset

    from src.processing.spark_common import DATA_DIR

    mostly = min_valid() if stage == "entree" else 1.0
    rows = df.count()
    summary = summarize(table, stage, run_suite(SparkDFDataset(df), expectations(rules, keys, mostly)) if rows else [],
                        rows)
    save(summary, data_dir or DATA_DIR)
    failed = [f"{r['expectation']}({r['column']}) {r['unexpected_percent']} %" for r in summary["results"]
              if not r["success"]]
    print(f"GE {table}/{stage}: {summary['successful']}/{summary['evaluated']} attentes OK sur {rows} lignes"
          + (f" ; échecs : {failed}" if failed else ""))
    if enforce and failed:
        raise QualityGateError(f"Great Expectations : {table} ({stage}) refusé : {failed}")
    return summary
