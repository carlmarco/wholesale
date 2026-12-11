"""Repro: run TaxSaleLoader against a schema created by `alembic upgrade head`."""
import json, sys
sys.path.insert(0, '.')
from src.wholesaler.db.session import get_db_session, health_check
from src.wholesaler.etl.loaders import TaxSaleLoader, PropertyLoader
from src.wholesaler.models.property import TaxSaleProperty
from sqlalchemy import text

print("health_check() ->", health_check())
rows = json.load(open('data/test/tax_sales.json'))[:3]
props = [TaxSaleProperty(**r) for r in rows]
with get_db_session() as s:
    stats = TaxSaleLoader().bulk_load(s, props)
    print("TaxSaleLoader stats:", stats)
with get_db_session() as s:
    print("tax_sales rows:", s.execute(text("select count(*) from tax_sales")).scalar())
    print("properties rows:", s.execute(text("select count(*) from properties")).scalar())
    print("ingestion runs:", s.execute(text("select id, source_type, status, records_failed from data_ingestion_runs")).all())
try:
    with get_db_session() as s:
        print("PropertyLoader.bulk_load:", PropertyLoader().bulk_load(s, props))
except Exception as e:
    print("PropertyLoader.bulk_load raised:", type(e).__name__, str(e)[:200])
