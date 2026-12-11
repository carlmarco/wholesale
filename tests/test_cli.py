import uuid

from sqlalchemy import text

from tests.conftest import DAY1
from wholesaler import cli
from wholesaler.config import get_settings
from wholesaler.db import get_engine


def run_cli(monkeypatch, database_url, args, capsys):
    monkeypatch.setenv("WHOLESALE_DATABASE_URL", database_url)
    get_settings.cache_clear()
    get_engine.cache_clear()
    code = cli.main(["--log-level", "WARNING", *args])
    return code, capsys.readouterr().out.strip().splitlines()


def test_begin_then_steps_then_report(db, database_url, monkeypatch, capsys):
    code, out = run_cli(monkeypatch, database_url, ["begin", "--as-of", DAY1.isoformat()], capsys)
    assert code == 0
    run_id = uuid.UUID(out[-1])
    for steps in ("extract", "stage,dq_gate", "publish,enrich_spatial,score"):
        code, out = run_cli(
            monkeypatch, database_url, ["run", "--run-id", str(run_id), "--steps", steps], capsys
        )
        assert code == 0 and out[-1] == str(run_id)
    with db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT status FROM ops.pipeline_runs WHERE run_id = :r"), {"r": run_id}
            ).scalar_one()
            == "succeeded"
        )
    code, out = run_cli(monkeypatch, database_url, ["report", "--run-id", str(run_id)], capsys)
    report = "\n".join(out)
    assert code == 0 and "status **succeeded**" in report and "| foreclosures |" in report


def test_failure_exits_nonzero_and_marks_run_failed(db, database_url, monkeypatch, capsys):
    code, out = run_cli(
        monkeypatch, database_url, ["run", "--as-of", "2025-11-01"], capsys
    )  # no snapshot that early
    assert code == 1
    with db.connect() as conn:
        status, error = conn.execute(
            text("SELECT status, error FROM ops.pipeline_runs WHERE run_id = :r"), {"r": out[-1]}
        ).one()
    assert status == "failed" and "SnapshotNotFoundError" in error
