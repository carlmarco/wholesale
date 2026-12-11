SHELL := /bin/bash
export WHOLESALE_DATABASE_URL ?= postgresql+psycopg://wholesale:wholesale@localhost:5432/wholesale
export WHOLESALE_TEST_ADMIN_URL ?= postgresql+psycopg://wholesale:wholesale@localhost:5432/postgres
AIRFLOW_VERSION ?= 3.4.1
AIRFLOW_VENV ?= .airflow-venv
CONSTRAINTS := https://raw.githubusercontent.com/apache/airflow/constraints-$(AIRFLOW_VERSION)/constraints-3.12.txt

.PHONY: install db-up db-down migrate lint test demo api benchmark airflow-test

install:            ## create .venv from the lock file
	uv sync --locked --all-extras

db-up:              ## start PostGIS and wait until it is healthy
	docker compose up -d --wait db

db-down:
	docker compose down

migrate: db-up
	uv run alembic upgrade head

lint:
	uv run ruff check .
	uv run ruff format --check .

test: db-up         ## full suite against a throwaway PostGIS database
	uv run pytest

demo: migrate       ## two fixture days, an idempotent rerun, then a counts-only report
	uv run wholesale --console-logs run --as-of 2025-12-01
	uv run wholesale --console-logs run --as-of 2025-12-02
	@RUN_ID=$$(uv run wholesale --log-level WARNING run --as-of 2025-12-02 | tail -1); \
	  uv run wholesale report --run-id $$RUN_ID

api: migrate        ## read-only API on http://127.0.0.1:8000/docs
	uv run uvicorn wholesaler.api.app:app --host 127.0.0.1 --port 8000

benchmark: migrate  ## proximity benchmark; writes docs/BENCHMARK.md
	uv run python scripts/benchmark_proximity.py --out docs/BENCHMARK.md --note "Measured locally."

$(AIRFLOW_VENV):
	uv venv --python 3.12 $(AIRFLOW_VENV)
	VIRTUAL_ENV=$(AIRFLOW_VENV) uv pip install "apache-airflow==$(AIRFLOW_VERSION)" --constraint "$(CONSTRAINTS)"

airflow-test: migrate $(AIRFLOW_VENV)  ## run the DAG once with Airflow in its own venv (as CI does)
	export AIRFLOW_HOME=$$PWD/airflow_home AIRFLOW__CORE__DAGS_FOLDER=$$PWD/dags \
	       AIRFLOW__CORE__LOAD_EXAMPLES=False WHOLESALE_BIN=$$PWD/.venv/bin/wholesale \
	       WHOLESALE_REPORT_DIR=$$PWD/out/reports; \
	$(AIRFLOW_VENV)/bin/airflow db migrate >/dev/null && \
	$(AIRFLOW_VENV)/bin/airflow dags test wholesale_daily 2025-12-01T11:00:00+00:00
