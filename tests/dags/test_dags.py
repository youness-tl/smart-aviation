"""Intégrité des DAGs (Phase 5). Nécessite Airflow : lancés dans le conteneur sa-airflow-scheduler.

  docker exec sa-airflow-scheduler python -m pytest /opt/smart-aviation/tests/dags -q -p no:cacheprovider
"""
import os

import pytest

pytest.importorskip("airflow")
from airflow.models import DagBag  # noqa: E402

DAGS_DIR = os.environ.get("AIRFLOW__CORE__DAGS_FOLDER", "/opt/airflow/dags")
EXPECTED = {"dag_daily_pipeline", "dag_drift_monitoring", "dag_retrain_trigger"}


@pytest.fixture(scope="module")
def dagbag():
    return DagBag(dag_folder=DAGS_DIR, include_examples=False)


def test_no_import_errors(dagbag):
    assert dagbag.import_errors == {}


def test_expected_dags_only(dagbag):
    assert set(dagbag.dag_ids) == EXPECTED     # sa_helpers.py est ignoré (.airflowignore)


@pytest.mark.parametrize("dag_id, schedule", [
    ("dag_daily_pipeline", "0 2 * * *"),
    ("dag_drift_monitoring", "0 8 * * *"),
    ("dag_retrain_trigger", None),
])
def test_schedule_and_catchup(dagbag, dag_id, schedule):
    dag = dagbag.get_dag(dag_id)
    assert dag.schedule_interval == schedule
    assert dag.catchup is False and dag.max_active_runs == 1


def test_no_cycles_and_retries(dagbag):
    from airflow.utils.dag_cycle_tester import check_cycle

    for dag in dagbag.dags.values():
        check_cycle(dag)
        for task in dag.tasks:
            assert task.retries >= (0 if task.task_id == "notify_failure" else 1), task.task_id
            assert task.execution_timeout is not None, task.task_id


def test_daily_pipeline_order(dagbag):
    dag = dagbag.get_dag("dag_daily_pipeline")
    assert dag.max_active_tasks == 1

    def downstream(task_id):
        return dag.get_task(task_id).get_flat_relative_ids(upstream=False)

    chain = ["bronze_batch", "silver_batch", "gold", "export_features", "validate", "train", "evaluate", "promote",
             "notify"]
    for before, after in zip(chain, chain[1:]):
        assert after in downstream(before), f"{before} -> {after}"
    assert "train" in downstream("register_dataset") and "gold" in downstream("stream_silver")
    assert dag.get_task("notify_failure").trigger_rule == "one_failed"
    assert "serving" in downstream("segmentation") and "serving" in downstream("export_features")
    assert "notify" in downstream("serving")


def test_spark_tasks_use_local_connection(dagbag):
    from airflow.providers.apache.spark.operators.spark_submit import SparkSubmitOperator

    spark = [t for t in dagbag.get_dag("dag_daily_pipeline").tasks if isinstance(t, SparkSubmitOperator)]
    assert {t.task_id for t in spark} == {"stream_bronze", "stream_silver", "bronze_batch", "silver_batch", "gold",
                                          "export_features", "segmentation"}
    for t in spark:
        assert t._conn_id == "spark_local" and "delta-spark" in t.packages
        assert os.path.exists(t.application), t.application


def test_python_tasks_skip_on_99(dagbag):
    from airflow.operators.bash import BashOperator

    for dag in dagbag.dags.values():
        for t in dag.tasks:
            if isinstance(t, BashOperator):
                assert t.skip_on_exit_code == [99] or t.skip_on_exit_code == 99, t.task_id
                assert "/opt/sa-venv/bin/python -m src." in t.bash_command


def test_retrain_has_force_param(dagbag):
    dag = dagbag.get_dag("dag_retrain_trigger")
    assert dag.params["force"] is False
    assert [t.task_id for t in dag.topological_sort()] == ["dataset_check", "train_candidate", "compare_promote",
                                                           "notify"]


def test_connections_from_environment():
    from airflow.hooks.base import BaseHook

    assert BaseHook.get_connection("spark_local").host == "local[*]"
    assert BaseHook.get_connection("postgres_default").host == "postgres"
