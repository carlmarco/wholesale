# Defect reproductions

Run these from the repository root against a **disposable** PostGIS database. They write data.

| Script | Database schema | Shows |
|---|---|---|
| `r1_loader_on_migrated_db.py` | built by `alembic upgrade head` | DE-001, DE-002, DE-021 |
| `r2_idempotency.py` | built by `create_all` (the script creates the tables itself) | DE-002, DE-003, DE-006, DE-023, DE-024 |
| `r3_transform_coord_wipe.py violations_synthetic.csv` | after r2 | DE-004 |
| `r4_scraper_network_failure.py` | none; needs the ArcGIS hosts to be unreachable | DE-005 |

```bash
export DATABASE_URL=postgresql+psycopg2://USER:PASS@127.0.0.1:5432/scratch_db
python audit/repro/r2_idempotency.py
```

The results observed during the audit are in `../VERIFICATION.md` §3.
