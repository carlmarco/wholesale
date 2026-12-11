"""Repro on a create_all() schema: idempotency, null clobbering, history uniqueness, bulk_upsert."""
import json, sys
sys.path.insert(0, '.')
from sqlalchemy import text
from src.wholesaler.db.session import get_db_session, engine
from src.wholesaler.db.base import Base, import_all_models
import_all_models(); Base.metadata.create_all(engine)
from src.wholesaler.etl.loaders import TaxSaleLoader, PropertyLoader, ForeclosureLoader, LeadScoreLoader
from src.wholesaler.models.property import TaxSaleProperty
from src.wholesaler.models.foreclosure import ForeclosureProperty
from src.wholesaler.scoring import LeadScore

def snap(s):
    q = lambda sql: s.execute(text(sql)).all()
    return dict(
        properties=q("select count(*) from properties")[0][0],
        tax_sales=q("select count(*) from tax_sales")[0][0],
        runs=q("select count(*) from data_ingestion_runs")[0][0],
        hist=q("select count(*) from lead_score_history")[0][0],
    )

rows = json.load(open('data/test/tax_sales.json'))[:5]
props = [TaxSaleProperty(**r) for r in rows]
for i in range(2):
    with get_db_session() as s:
        st = TaxSaleLoader().bulk_load(s, props)
    with get_db_session() as s:
        print(f"TaxSaleLoader run {i+1}: stats={st} state={snap(s)}")
with get_db_session() as s:
    print("tax_sales.updated_at advanced on rerun? ", s.execute(text("select bool_or(updated_at > created_at) from tax_sales")).scalar())

# null clobbering: foreclosure for same parcel with no lat/long should overwrite property coords?
pid = rows[0]['parcel_id']
with get_db_session() as s:
    before = s.execute(text("select latitude, longitude, situs_address from properties where parcel_id_original=:p"), {'p': pid}).one()
fc = ForeclosureProperty(parcel_number=pid, situs_address=None, latitude=None, longitude=None)
with get_db_session() as s:
    print("ForeclosureLoader stats:", ForeclosureLoader().bulk_load(s, [fc]))
with get_db_session() as s:
    after = s.execute(text("select latitude, longitude, situs_address from properties where parcel_id_original=:p"), {'p': pid}).one()
print("property coords before foreclosure load:", tuple(before), " after:", tuple(after))

# LeadScore history: score same parcel twice on same day
ls = LeadScore(total_score=50, distress_score=10, value_score=10, location_score=10, urgency_score=10, tier='C', reasons=['x'])
for i in range(2):
    try:
        with get_db_session() as s:
            print(f"LeadScoreLoader run {i+1}:", LeadScoreLoader().bulk_load(s, [({'parcel_id_normalized': pid}, ls)]))
    except Exception as e:
        print(f"LeadScoreLoader run {i+1} raised:", type(e).__name__, str(e).splitlines()[0][:160])
with get_db_session() as s:
    print("state after scoring twice:", snap(s))

try:
    with get_db_session() as s:
        PropertyLoader().bulk_load(s, props)
    print("PropertyLoader.bulk_load OK")
except Exception as e:
    print("PropertyLoader.bulk_load raised:", type(e).__name__, str(e).splitlines()[0][:200])
