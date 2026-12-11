"""Repro: replicate dags/daily_transformation_pipeline.py::enrich_properties body (lines 79-118) on wholesaler_ca."""
import sys; sys.path.insert(0, '.')
from sqlalchemy import text
from src.wholesaler.db.session import get_db_session
from src.wholesaler.enrichers.geo_enricher import GeoPropertyEnricher
from src.wholesaler.etl import PropertyLoader
from src.wholesaler.db import PropertyRepository
from src.wholesaler.models.property import TaxSaleProperty
with get_db_session() as s:
    print("BEFORE non-null coords:", s.execute(text("select count(*) from properties where latitude is not null")).scalar(),
          "of", s.execute(text("select count(*) from properties")).scalar())
enricher = GeoPropertyEnricher(code_enforcement_csv_path=sys.argv[1])
with get_db_session() as session:
    repo, loader = PropertyRepository(), PropertyLoader()
    ids = [r[0] for r in session.execute(text("select parcel_id_normalized from properties where is_active"))]
    for pid in ids:
        p = repo.get_by_parcel(session, pid)
        tsp = TaxSaleProperty(parcel_id=p.parcel_id_original, tda_number=None, situs_address=p.situs_address,
                              city=p.city, state=p.state, zip_code=p.zip_code)  # exactly as DAG lines 95-102
        enriched = enricher.enrich_properties([tsp])[0]
        repo.upsert(session, loader.load_from_enriched(session, enriched))
    session.commit()
with get_db_session() as s:
    print("AFTER non-null coords:", s.execute(text("select count(*) from properties where latitude is not null")).scalar())
