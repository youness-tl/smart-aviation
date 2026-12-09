"""Phase 8 : structure des workflows GitHub Actions et script de réentraînement."""
import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))   # YAML 1.1 : la clé « on » est lue comme le booléen True
    return data


@pytest.fixture(scope="module")
def trigger():
    spec = importlib.util.spec_from_file_location("trigger_retrain", ROOT / "scripts" / "trigger_retrain.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ci_triggers_and_jobs():
    ci = load("ci.yml")
    assert {"push", "pull_request", "workflow_call"} <= set(ci["on"])
    assert {"lint", "test", "spark", "dags", "docker", "web"} <= set(ci["jobs"])
    assert ci["permissions"] == {"contents": "read"}
    test = ci["jobs"]["test"]
    assert test["services"]["postgres"]["image"] == "pgvector/pgvector:pg16"
    steps = " ".join(s.get("run", "") for s in test["steps"])
    assert "init-postgres.sql" in steps and "tests/test_schemas.py" in steps and "--cov=src" in steps
    assert "tests/integration" in steps and test["env"]["SA_INTEGRATION"] == "1"


def test_cd_runs_ci_then_publishes_then_deploys():
    cd = load("cd.yml")
    assert cd["on"]["push"]["tags"] == ["v*.*.*"]
    jobs = cd["jobs"]
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["publish"]["needs"] == "ci" and jobs["publish"]["permissions"]["packages"] == "write"
    assert jobs["deploy"]["needs"] == "publish" and "self-hosted" in jobs["deploy"]["runs-on"]
    assert "DEPLOY_ENABLED" in jobs["deploy"]["if"]                 # jamais en attente d'un runner absent
    names = [s["name"] for s in jobs["deploy"]["steps"]]
    assert any("santé" in n for n in names) and any("précédente" in n for n in names)


def test_retrain_is_weekly_and_manual():
    rt = load("retrain.yml")
    assert rt["on"]["schedule"] == [{"cron": "0 3 * * 0"}]
    assert rt["on"]["workflow_dispatch"]["inputs"]["force"]["type"] == "boolean"
    job = rt["jobs"]["retrain"]
    assert "SELF_HOSTED_RUNNER" in job["if"] and "self-hosted" in job["runs-on"]
    assert "trigger_retrain.py" in " ".join(s.get("run", "") for s in job["steps"])


@pytest.mark.parametrize("name", ["ci.yml", "cd.yml", "retrain.yml"])
def test_no_secret_in_clear(name):
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    for key, value in re.findall(r"(?im)^\s*([A-Z_]*(?:PASSWORD|TOKEN|SECRET|KEY)[A-Z_]*)\s*:\s*(\S+)", text):
        assert value.startswith("${{") or value == "ci_only_password", (key, value)


def test_trigger_summary(trigger):
    run = {"dag_run_id": "github__x", "state": "success"}
    text = trigger.summary(run, {"dataset_check": "success", "train_candidate": "success",
                                 "compare_promote": "skipped", "notify": "success"})
    assert "modèle en place conservé" in text and "| compare_promote | skipped |" in text
    assert "promu" in trigger.summary(run, {"dataset_check": "success", "compare_promote": "success"})
    assert "données identiques" in trigger.summary(run, {"dataset_check": "skipped", "compare_promote": "skipped"})
    assert "ÉCHEC" in trigger.summary({**run, "state": "failed"}, {"dataset_check": "failed"})


def test_env_example_covers_compose_variables():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    needed = set(re.findall(r"\$\{([A-Z_]+)\}", compose))                 # variables sans valeur par défaut
    defined = set(re.findall(r"(?m)^([A-Z_]+)=", example))
    assert needed <= defined, needed - defined
    assert not re.search(r"(?mi)(PASSWORD|SECRET|KEY)=(?!change-me$)\S+", example)   # que des valeurs factices
