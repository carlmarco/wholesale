"""DAG structure. Runs only where Airflow is installed (the CI 'airflow' job)."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

pytest.importorskip("airflow")

from airflow.dag_processing.dagbag import DagBag

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def dag():
    bag = DagBag(dag_folder=str(REPO_ROOT / "dags"))
    assert bag.import_errors == {}
    return bag.get_dag("wholesale_daily")


def test_one_dag_with_expected_order(dag):
    assert dag.max_active_runs == 1
    assert dag.catchup is False
    down = {t.task_id: sorted(t.downstream_task_ids) for t in dag.tasks}
    assert down["begin"] == ["extract_code_violations", "extract_foreclosures", "extract_tax_sales"]
    for e in ("extract_code_violations", "extract_foreclosures", "extract_tax_sales"):
        assert down[e] == ["extract_parcels"]
    chain = ["extract_parcels", "stage", "dq_gate", "publish", "enrich_spatial", "score", "report"]
    for a, b in itertools.pairwise(chain):
        assert down[a] == [b]


def test_retry_policy(dag):
    t = {task.task_id: task for task in dag.tasks}
    assert t["extract_foreclosures"].retries == 3
    assert t["dq_gate"].retries == 0, "a deterministic DQ failure must not be retried"
    assert t["report"].trigger_rule == "all_done"


def test_tasks_only_call_the_cli(dag):
    for task in dag.tasks:
        assert "WHOLESALE_BIN" in task.bash_command
