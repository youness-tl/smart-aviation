# ============================================================
#  Image Airflow du projet : Airflow 2.9.3 + Java 17 + Spark (local) + dépendances des tâches
#  - Airflow garde son environnement ; le code du projet tourne dans /opt/sa-venv (Python 3.12, comme l'hôte)
#  - spark-submit (de PySpark) lance les jobs Spark en mode local dans le conteneur Airflow
#  - les jars Delta / S3A / Kafka sont téléchargés à la construction (/opt/ivy), pas à chaque tâche
# ============================================================
FROM apache/airflow:2.9.3

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless procps \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/sa-venv /opt/ivy /opt/spark-conf \
 && chown -R airflow:0 /opt/sa-venv /opt/ivy /opt/spark-conf

ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    SPARK_HOME=/opt/sa-venv/lib/python3.12/site-packages/pyspark \
    SPARK_CONF_DIR=/opt/spark-conf \
    PYSPARK_PYTHON=/opt/sa-venv/bin/python \
    PYSPARK_DRIVER_PYTHON=/opt/sa-venv/bin/python \
    SA_PACKAGES=io.delta:delta-spark_2.12:3.1.0,org.apache.hadoop:hadoop-aws:3.3.4,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.0

USER airflow
COPY --chown=airflow:0 requirements-tasks.txt /tmp/requirements-tasks.txt
RUN python -m venv /opt/sa-venv \
 && /opt/sa-venv/bin/pip install --no-cache-dir -r /tmp/requirements-tasks.txt
RUN pip install --no-cache-dir "apache-airflow==2.9.3" apache-airflow-providers-apache-spark pytest \
      --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-2.9.3/constraints-3.12.txt"
RUN echo "spark.jars.ivy /opt/ivy" > /opt/spark-conf/spark-defaults.conf \
 && /opt/sa-venv/bin/python -c "from pyspark.sql import SparkSession as S; \
S.builder.master('local[1]').config('spark.jars.packages','$SA_PACKAGES').getOrCreate().stop()" \
 && chmod -R g+rwX /opt/ivy /opt/spark-conf

USER root
RUN ln -s "$SPARK_HOME/bin/spark-submit" /usr/local/bin/spark-submit
USER airflow
