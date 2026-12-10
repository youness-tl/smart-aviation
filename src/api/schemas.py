"""Schémas de l'API : Pydantic v2 (requêtes / réponses, validation stricte) et Pandera (features avant le modèle)."""
from datetime import datetime
from typing import Literal

import pandera as pa
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.processing.feature_contract import CATEGORICAL_FEATURES, NUMERIC_FEATURES

FLIGHT_PATTERN = r"^[A-Z0-9]{2}\d{1,4}[A-Z]?$"
IATA_AIRPORT = r"^[A-Z]{3}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------- retard
class DelayRequest(Strict):
    flight_iata: str = Field(..., examples=["AT700"], description="numéro de vol IATA (compagnie + numéro)")
    # Facultatif : horaire explicite, prioritaire sur PostgreSQL (vols) et AirLabs
    dep_iata: str | None = Field(None, pattern=IATA_AIRPORT)
    arr_iata: str | None = Field(None, pattern=IATA_AIRPORT)
    sched_dep_utc: datetime | None = None
    sched_arr_utc: datetime | None = None

    @field_validator("flight_iata", mode="before")
    @classmethod
    def normalize_flight(cls, v: str) -> str:
        v = str(v).replace(" ", "").upper()
        import re

        if not re.match(FLIGHT_PATTERN, v):
            raise ValueError("numéro de vol IATA invalide (ex. AT700, AF1234)")
        return v


class Explanation(BaseModel):
    feature: str
    label: str
    value: float | str | None
    reference: float | str
    effect: float = Field(..., description="probabilité du vol moins probabilité avec la valeur de référence")


class DelayResponse(BaseModel):
    flight: str
    dep_iata: str
    arr_iata: str
    sched_dep_utc: datetime
    is_delayed: int
    probability: float
    decision_threshold: float
    delay_minutes_predicted: int = Field(..., description="minutes prévues si retard (0 si pas de retard prévu)")
    delay_minutes_if_delayed: int = Field(..., description="estimation conditionnelle du régresseur")
    confidence: Literal["low", "medium", "high"]
    model_version: str
    model_stage: str
    schedule_source: Literal["request", "postgres", "airlabs"]
    weather_available: bool
    missing_features: list[str]
    inference_ms: float
    explanation: list[Explanation] | None = Field(None, description="avec ?explain=true : effet de chaque variable")


# ---------------------------------------------------------------- anomalies capteurs
class SensorReading(Strict):
    type: Literal["TEMPERATURE", "VIBRATION", "PRESSION"]
    value: float = Field(..., allow_inf_nan=False)
    timestamp: datetime


class AnomalyRequest(Strict):
    aircraft_id: str = Field(..., min_length=1, max_length=30)
    sensor_readings: list[SensorReading] = Field(..., min_length=1, max_length=500)


class AnomalyResponse(BaseModel):
    aircraft_id: str
    is_anomaly: bool
    reconstruction_error: float
    threshold: float
    alert_level: Literal["NONE", "MEDIUM", "HIGH"]
    out_of_range: list[str]
    n_steps: int
    padded_steps: int
    model_version: str


# ---------------------------------------------------------------- chatbot
class ChatRequest(Strict):
    user_id: int | None = Field(None, ge=1)   # ignoré si un client est connecté (cookie de session)
    message: str = Field(..., min_length=1, max_length=2000)


class Source(BaseModel):
    source: str
    title: str
    similarity: float


class ChatResponse(BaseModel):
    response: str
    sources: list[Source]
    flights: list[dict]
    model: str
    latency_ms: float
    offers: list[dict] = []            # vols proposés à la réservation (assistant, données simulées)
    booking: dict | None = None        # réservation créée ou annulée
    suggestions: list[str] = []        # relances proposées à l'utilisateur


# ---------------------------------------------------------------- passagers
class Recommendation(BaseModel):
    rank: int
    destination: str
    score: float


class PassengerProfile(BaseModel):
    passager_id: int
    segment: str | None
    profile: dict
    recommendations: list[Recommendation]
    synthetic_data: bool


# ---------------------------------------------------------------- Pandera : une ligne de features
FEATURES_SCHEMA = pa.DataFrameSchema(
    {
        **{c: pa.Column(float, nullable=True, coerce=True) for c in NUMERIC_FEATURES},
        "dep_hour_local": pa.Column(float, pa.Check.in_range(0, 23), coerce=True),
        "dep_dow": pa.Column(float, pa.Check.in_range(1, 7), coerce=True),
        "dep_month": pa.Column(float, pa.Check.in_range(1, 12), coerce=True),
        "distance_km": pa.Column(float, pa.Check.in_range(1, 20_000), coerce=True),
        "dep_cloud_cover_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True, coerce=True),
        "arr_cloud_cover_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=True, coerce=True),
        **{c: pa.Column(str, coerce=True) for c in CATEGORICAL_FEATURES},
    },
    strict=True,
)
