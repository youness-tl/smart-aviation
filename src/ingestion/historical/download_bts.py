"""Télécharge un ou plusieurs mois BTS (TranStats, Reporting Carrier On-Time Performance)
et extrait le CSV dans data/raw/bts/.

Exemple : python -m src.ingestion.historical.download_bts --year 2024 --months 1 2 3
Alternative : déposer à la main un CSV Kaggle dans data/raw/bts/ (bronze_batch bts le reconnaît aussi).
"""
import argparse
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import requests

from src.ingestion.common import DATA_DIR, get_logger

URL = "https://transtats.bts.gov/PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_{year}_{month}.zip"
OUTPUT_DIR = DATA_DIR / "raw" / "bts"

log = get_logger("download_bts")


def extract_csv(zpath: Path, target: Path) -> Path:
    """Extrait l'unique CSV de l'archive BTS (les noms avec chemin sont refusés)."""
    with zipfile.ZipFile(zpath) as z:
        csvs = [n for n in z.namelist() if n.lower().endswith(".csv") and "/" not in n and ".." not in n]
        if len(csvs) != 1:
            raise RuntimeError(f"archive BTS inattendue : {z.namelist()}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with z.open(csvs[0]) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
    return target


def download_month(year: int, month: int, output_dir: Path = OUTPUT_DIR) -> Path:
    target = output_dir / f"bts_{year}_{month:02d}.csv"
    if target.exists():
        log.info("already_present", path=str(target))
        return target
    with tempfile.TemporaryDirectory() as tmp:
        zpath = Path(tmp) / "bts.zip"
        with requests.get(URL.format(year=year, month=month), stream=True, timeout=600) as r:
            r.raise_for_status()
            with open(zpath, "wb") as f:
                shutil.copyfileobj(r.raw, f)
        extract_csv(zpath, target)
    log.info("month_downloaded", path=str(target), size_mb=round(target.stat().st_size / 1e6, 1))
    return target


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--months", type=int, nargs="+", required=True)
    p.add_argument("--from-zip", type=Path, help="archive déjà téléchargée (un seul mois)")
    args = p.parse_args(argv)
    if args.from_zip:
        target = extract_csv(args.from_zip, OUTPUT_DIR / f"bts_{args.year}_{args.months[0]:02d}.csv")
        log.info("month_extracted", path=str(target))
        return 0
    for m in args.months:
        download_month(args.year, m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
