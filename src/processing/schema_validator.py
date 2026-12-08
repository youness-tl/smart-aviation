"""Schémas Pandera des trois couches (pandas), construits à partir de quality_rules.py.

Spark applique les mêmes règles ligne à ligne (silver_layer.py) ; ces schémas servent à valider
un DataFrame pandas complet, par exemple un extrait Gold juste avant l'entraînement (Phase 4).
validate() lève pandera.errors.SchemaError à la première violation.
"""
import pandas as pd
import pandera as pa
from pandera import Check, Column, DataFrameSchema

from src.ingestion.historical.bts_schema import NUMERIC_COLUMNS, STANDARD_COLUMNS
from src.processing import quality_rules as qr
from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

_DTYPES = {"int": "Int64", "double": float}


def from_rules(rules: dict, dtypes: dict | None = None) -> DataFrameSchema:
    dtypes = dtypes or {}
    names = list(dict.fromkeys([*rules["required"], *rules["ranges"], *rules["allowed"]]))
    columns = {}
    for name in names:
        checks = []
        if name in rules["ranges"]:
            lo, hi = rules["ranges"][name]
            checks.append(Check.in_range(lo, hi))
        if name in rules["allowed"]:
            checks.append(Check.isin(rules["allowed"][name]))
        columns[name] = Column(dtypes.get(name), checks=checks, nullable=name not in rules["required"],
                               coerce=name in dtypes)
    return DataFrameSchema(columns, strict=False)


BRONZE_BTS = DataFrameSchema(
    {c: Column(_DTYPES.get(NUMERIC_COLUMNS.get(c)), nullable=True, coerce=c in NUMERIC_COLUMNS)
     for c in STANDARD_COLUMNS}, strict=False)

SILVER = {name: from_rules(rules) for name, rules in qr.RULES.items()}


def _gold_schema() -> DataFrameSchema:
    cols = {c: Column(float, nullable=True, coerce=True) for c in NUMERIC_FEATURES}
    cols.update({c: Column(str, nullable=False) for c in CATEGORICAL_FEATURES})
    cols["traffic_index"] = Column(float, Check.ge(0), nullable=True, coerce=True)
    cols["cancellation_rate_7d_airline"] = Column(float, Check.in_range(0, 1), nullable=True, coerce=True)
    cols["dep_hour_local"] = Column(float, Check.in_range(0, 23), nullable=False, coerce=True)
    cols["is_delayed"] = Column(int, Check.isin([0, 1]), coerce=True)
    cols["delay_minutes"] = Column(float, Check.ge(0), coerce=True)
    cols["delay_cause"] = Column(str, Check.isin(["none", "unknown", "carrier", "weather", "nas", "security",
                                                  "late_aircraft"]))
    return DataFrameSchema(cols, strict=False)


GOLD_FEATURES = _gold_schema()

SCHEMAS = {"bronze_bts": BRONZE_BTS, **{f"silver_{k}": v for k, v in SILVER.items()}, "gold_features": GOLD_FEATURES}


def validate(df: pd.DataFrame, schema_name: str) -> pd.DataFrame:
    """Valide et retourne le DataFrame (types éventuellement convertis). Lève SchemaError si violation."""
    return SCHEMAS[schema_name].validate(df, lazy=False)


__all__ = ["SCHEMAS", "validate", "pa"]
