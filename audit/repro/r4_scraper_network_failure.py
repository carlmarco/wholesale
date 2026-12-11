"""Repro: scraper behaviour when the source is unreachable (audit container has no route to ArcGIS)."""
import sys; sys.path.insert(0, '.')
from src.wholesaler.scrapers.tax_sale_scraper import TaxSaleScraper
from src.wholesaler.scrapers.foreclosure_scraper import ForeclosureScraper
r1 = TaxSaleScraper().fetch_properties()
r2 = ForeclosureScraper().fetch_foreclosures()
print("tax sale result:", type(r1).__name__, len(r1), "| foreclosure result:", type(r2).__name__, len(r2), "| exception raised: no")
