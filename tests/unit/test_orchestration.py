"""Règles de décision des DAGs (Phase 5) : promotion, réentraînement, dérive, idempotence, empreinte des données."""
import pytest

from src.ml import common
from src.orchestration import tasks


@pytest.mark.parametrize("auc, prod, min_auc, expected", [
    (0.85, None, 0.80, True),     # au-dessus du seuil, pas de Production
    (0.85, 0.83, 0.80, True),     # meilleur que la Production
    (0.85, 0.85, 0.80, False),    # égalité : on garde la Production
    (0.84, 0.86, 0.80, False),    # régression
    (0.63, None, 0.80, False),    # sous le seuil du cahier des charges (cas actuel des données 2024)
])
def test_should_promote(auc, prod, min_auc, expected):
    ok, reason = tasks.should_promote(auc, prod, min_auc)
    assert ok is expected and reason


@pytest.mark.parametrize("cand, ref, gain, expected", [
    (0.70, None, 0.01, True),
    (0.65, 0.63, 0.01, True),
    (0.635, 0.63, 0.01, False),   # gain trop faible : du bruit
    (0.60, 0.63, 0.01, False),
])
def test_candidate_wins(cand, ref, gain, expected):
    assert tasks.candidate_wins(cand, ref, gain)[0] is expected


def test_drift_threshold_is_strict():
    assert tasks.drift_detected(0.31, 0.3) and not tasks.drift_detected(0.3, 0.3)


def test_idempotency_key_fits_column():
    key = tasks.idempotency_key("pipeline", "scheduled__2026-12-08T02:00:00+00:00" * 5)
    assert key.startswith("pipeline:") and len(key) <= 100
    assert tasks.idempotency_key("drift", "r1") == tasks.idempotency_key("drift", "r1")


def test_cli_parses_all_commands():
    p = tasks.parser()
    assert p.parse_args(["promote", "--min-auc", "0.7"]).min_auc == 0.7
    assert p.parse_args(["dataset-check", "--force", "True"]).force is True
    assert p.parse_args(["dataset-check", "--force", "False"]).force is False
    assert p.parse_args(["notify", "--kind", "drift", "--run-id", "x"]).kind == "drift"
    with pytest.raises(SystemExit):
        p.parse_args(["notify", "--kind", "spam", "--run-id", "x"])


def test_drift_alert_skips_without_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "STATE_DIR", tmp_path)
    tasks.write_state("drift", {"share_drifted": 0.1, "drifted_columns": [], "ds": "2026-12-07", "report": "s3://x"})
    args = tasks.parser().parse_args(["drift-alert", "--threshold", "0.3", "--run-id", "r"])
    assert args.fn(args) == tasks.SKIP


def test_data_fingerprint_ignores_file_names(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "part-0001-uuid1.parquet").write_bytes(b"xyz")
    (a / "_SUCCESS").write_bytes(b"")
    (b / "part-0001-uuid2.parquet").write_bytes(b"xyz")
    assert common.data_fingerprint(a) == common.data_fingerprint(b)
    (b / "part-0002-uuid2.parquet").write_bytes(b"new")
    assert common.data_fingerprint(a) != common.data_fingerprint(b)
    assert common.data_fingerprint(tmp_path / "absent") == "absent"


def test_git_commit_from_files(tmp_path):
    sha = "a" * 40
    (tmp_path / ".git" / "refs" / "heads").mkdir(parents=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (tmp_path / ".git" / "refs" / "heads" / "main").write_text(sha + "\n")
    assert common._git_commit_from_files(tmp_path) == sha
    (tmp_path / ".git" / "refs" / "heads" / "main").unlink()
    (tmp_path / ".git" / "packed-refs").write_text(f"# pack-refs\n{'b' * 40} refs/heads/main\n")
    assert common._git_commit_from_files(tmp_path) == "b" * 40
