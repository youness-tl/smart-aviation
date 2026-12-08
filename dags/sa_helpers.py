"""Briques communes aux DAGs Smart Aviation (ignoré par le scheduler via .airflowignore : ce n'est pas un DAG).

- Spark : SparkSubmitOperator sur la connexion spark_local (mode local[*] dans le conteneur Airflow). Les workers du
  cluster spark-master ne voient ni ./data ni le même Python : le mode local évite ces deux écarts.
- Python : BashOperator qui lance le code du projet dans /opt/sa-venv (dépendances isolées de celles d'Airflow).
- Code de sortie 99 = SKIPPED (rien à faire) ; les tâches suivantes sont alors sautées.
"""
import os
from datetime import timedelta

from airflow.operators.bash import BashOperator
from airflow.providers.apache.spark.operators.spark_submit import SparkSubmitOperator

PROJECT = os.environ.get("SA_PROJECT_DIR", "/opt/smart-aviation")
PYTHON = "/opt/sa-venv/bin/python"
PACKAGES = os.environ.get(
    "SA_PACKAGES",
    "io.delta:delta-spark_2.12:3.1.0,org.apache.hadoop:hadoop-aws:3.3.4,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.0",
)
SKIP_EXIT_CODE = 99

DEFAULT_ARGS = {
    "owner": "smart-aviation",
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
    "execution_timeout": timedelta(hours=1),
}


def spark_job(task_id: str, script: str, args: list[str] | None = None, **kwargs) -> SparkSubmitOperator:
    """Job Spark du projet (chemin relatif à la racine, ex. src/processing/gold_layer.py)."""
    return SparkSubmitOperator(
        task_id=task_id,
        conn_id="spark_local",
        application=f"{PROJECT}/{script}",
        application_args=args or [],
        packages=PACKAGES,
        driver_memory="3g",
        name=f"sa-{task_id}",
        env_vars={"PYTHONPATH": PROJECT},
        verbose=False,
        **kwargs,
    )


def python_task(task_id: str, module_args: str, **kwargs) -> BashOperator:
    """`python -m <module_args>` dans le venv du projet ; 99 => SKIPPED."""
    return BashOperator(
        task_id=task_id,
        bash_command=f"{PYTHON} -m {module_args}",
        cwd=PROJECT,
        env={"PYTHONPATH": PROJECT, "SA_DATA_DIR": f"{PROJECT}/data"},
        append_env=True,
        skip_on_exit_code=SKIP_EXIT_CODE,
        **kwargs,
    )
