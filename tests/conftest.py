"""Configuration commune des tests.

data/reference/airports.csv est versionné par DVC : il manque dans un clone neuf (CI GitHub). Les tests utilisent alors
tests/fixtures/airports_sample.csv, un extrait du même fichier OurAirports (domaine public) limité aux aéroports
cités par les tests et le simulateur de réservations.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "data" / "reference" / "airports.csv").exists():
    os.environ.setdefault("SA_AIRPORTS_CSV", str(ROOT / "tests" / "fixtures" / "airports_sample.csv"))
