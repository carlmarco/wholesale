"""wholesale_daily: one DAG, thin orchestration over the ``wholesale`` CLI.

Design (docs/adr/0003-airflow-scope.md):

* Every task shells out to the CLI. Business logic lives in the package, is tested without
  Airflow, and runs in its own virtualenv (``WHOLESALE_BIN``), so Airflow's pinned
  dependencies never constrain the pipeline's.
* ``as_of`` is the end of the data interval: the run scheduled for the interval
  [D-1 06:00, D 06:00) America/New_York processes data as of D.
* XCom carries only the run_id printed by ``begin``.
* ``max_active_runs=1`` plus the publish advisory lock keep publishes ordered; the DQ gate
  refuses an as_of older than the latest published one.
* Retries: network-bound extracts retry with exponential backoff; the DQ gate never retries
  (a deterministic failure does not fix itself); the report runs even after a failure.

Environment:
    WHOLESALE_BIN            path to the CLI (default: ``wholesale`` on PATH)
    WHOLESALE_MODE           fixtures | live (default: fixtures)
    WHOLESALE_DATABASE_URL   pipeline database (read by the CLI)
    WHOLESALE_REPORT_DIR     where run reports are written (default: /tmp/wholesale-reports)
    WHOLESALE_ALERT_WEBHOOK  optional URL that receives a JSON POST when a task fails
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from airflow.timetables.interval import CronDataIntervalTimetable

log = logging.getLogger(__name__)

CLI = "${WHOLESALE_BIN:-wholesale} --log-level INFO"
RUN_ID = "{{ ti.xcom_pull(task_ids='begin') }}"
AS_OF = "{{ data_interval_end | ds }}"


def notify_failure(context) -> None:
    ti = context["task_instance"]
    payload = {
        "dag_id": ti.dag_id,
        "task_id": ti.task_id,
        "logical_date": str(context.get("logical_date")),
        "try_number": ti.try_number,
        "pipeline_run_id": ti.xcom_pull(task_ids="begin"),
        "exception": str(context.get("exception"))[:500],
    }
    log.error("wholesale task failed: %s", payload)
    url = os.environ.get("WHOLESALE_ALERT_WEBHOOK")
    if url:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
        )
        try:
            urllib.request.urlopen(req, timeout=10)
        except OSError as exc:  # alerting must never mask the original failure
            log.warning("alert webhook failed: %s", exc)


def step(task_id: str, steps: str, **kwargs) -> BashOperator:
    return BashOperator(
        task_id=task_id,
        bash_command=f"{CLI} run --run-id {RUN_ID} --steps {steps}",
        **kwargs,
    )


with DAG(
    dag_id="wholesale_daily",
    description="Orange County distress signals: extract -> raw -> staging -> DQ gate -> curated -> spatial -> score",
    schedule=CronDataIntervalTimetable("0 6 * * *", timezone=pendulum.timezone("America/New_York")),
    start_date=pendulum.datetime(2025, 11, 1, tz="America/New_York"),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=2),
    default_args={
        "owner": "data-eng",
        "retries": 0,
        "on_failure_callback": notify_failure,
        "execution_timeout": timedelta(minutes=30),
    },
    tags=["wholesale", "postgis"],
) as dag:
    begin = BashOperator(
        task_id="begin",
        bash_command=f"{CLI} begin --as-of {AS_OF} --mode ${{WHOLESALE_MODE:-fixtures}}",
        do_xcom_push=True,  # last stdout line = run_id
    )

    extract_kwargs = {
        "retries": 3,
        "retry_delay": timedelta(minutes=2),
        "retry_exponential_backoff": True,
    }
    extracts = [
        step(f"extract_{source}", f"extract_{source}", **extract_kwargs)
        for source in ("tax_sales", "foreclosures", "code_violations")
    ]
    # Parcels are fetched for the parcel IDs the distress sources referenced.
    extract_parcels = step("extract_parcels", "extract_parcels", **extract_kwargs)

    stage = step("stage", "stage", retries=1, retry_delay=timedelta(minutes=1))
    dq_gate = step("dq_gate", "dq_gate")
    publish = step("publish", "publish", retries=1, retry_delay=timedelta(minutes=1))
    enrich_spatial = step("enrich_spatial", "enrich_spatial", retries=1)
    score = step("score", "score", retries=1)

    report = BashOperator(
        task_id="report",
        bash_command=(
            'mkdir -p "${WHOLESALE_REPORT_DIR:-/tmp/wholesale-reports}" && '
            f'{CLI} report --run-id {RUN_ID} --format md --output "${{WHOLESALE_REPORT_DIR:-/tmp/wholesale-reports}}/{RUN_ID}.md"'
        ),
        trigger_rule="all_done",
    )

    (
        begin
        >> extracts
        >> extract_parcels
        >> stage
        >> dq_gate
        >> publish
        >> enrich_spatial
        >> score
        >> report
    )
