# ADR 0003: One Airflow 3 DAG as a thin scheduler over the CLI, run on GitHub Actions

**Status:** accepted

## Context
The previous version had eight DAGs chained by misaligned `ExternalTaskSensor`s, with business logic inside the DAG files (audit DE-009, DE-010, DE-012). The pinned Airflow dependencies conflicted with the application's (Airflow 2.10 required SQLAlchemy < 2).

## Decision
- One DAG, `wholesale_daily`. Every task runs `wholesale run --run-id … --steps <step>`. XCom carries only the run_id.
- The pipeline is installed in its own virtualenv. Airflow is installed from its official constraints file in another, so neither constrains the other.
- `as_of` is the end of the data interval (`CronDataIntervalTimetable`, 06:00 America/New_York).
- `max_active_runs=1`. Publishes are also serialised by a Postgres advisory lock and must move forward in time (watermark check), so a manual CLI run cannot race the scheduler.
- Network-bound extracts retry with exponential backoff. The DQ gate never retries, because a deterministic failure does not fix itself. The report task runs even after a failure.
- Execution happens on GitHub Actions (`.github/workflows/pipeline.yml`) with `airflow dags test`, which runs the tasks in-process with no long-running scheduler. CI runs the same DAG on two consecutive fixture days.

## Consequences
- Business logic is testable without Airflow; the DAG has its own structure tests.
- `airflow dags test` on a runner has no scheduler and no web UI, and each run starts from an empty Airflow metadata DB. Run history is kept in the pipeline's `ops` tables, which persist only when `PIPELINE_DATABASE_URL` points at a durable database.
- A long-running deployment would use the scheduler with LocalExecutor and the same DAG file.
