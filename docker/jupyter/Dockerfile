# ============================================================
#  Image Spark (Jupyter) du projet : pyspark-notebook + Great Expectations
#  Great Expectations valide les données à l'entrée de la couche Silver (src/processing/ge_checks.py)
# ============================================================
FROM jupyter/pyspark-notebook:latest
# psycopg2 : registre RGPD (src/governance/rgpd_purge.py)
RUN pip install --no-cache-dir "great-expectations==0.18.0" "psycopg2-binary==2.9.9"
