# Test fixtures: provenance and pseudonymization

`tests/fixtures/snapshots/` holds two snapshot days (2025-12-01 and 2025-12-02) of all four sources, in the exact payload shape each API returns. They contain no real personal names, no phone numbers, and no real parcel identifiers.

## Provenance

| source | records (day 1 / day 2) | origin |
|---|---|---|
| tax_sales | 60 / 58 | Real records captured in Nov 2025 by the previous scrapers, pseudonymized |
| foreclosures | 117 / 117 | Real records captured in Nov 2025, pseudonymized. Day 2: 3 removed, 2 synthetic filings added, 1 duplicated row |
| parcels | 150 / 150 | 90 real parcel records, pseudonymized. 60 synthetic records for tax-sale parcels: the legacy capture never fetched them, so attributes were copied from a deterministic "donor" parcel |
| code_violations | 600 / 615 | **Fully synthetic.** The legacy capture of this source was empty. Points cluster near distress locations inside Orlando; about 2% have missing coordinates, as real Socrata data does. Day 2: 10 cases closed, 15 new |

The quarantine counts come from two places:
- **Real defects:** foreclosure filings with no parcel number.
- **Synthetic defects:** violations with zero coordinates.

## Pipeline

1. `scripts/fixtures/legacy_convert.py` (input: private legacy captures; output: private API-format snapshots) rebuilds each API's payload shape and adds the synthetic records above.
2. `scripts/build_fixtures.py` (input: any API-format snapshot, e.g. one from `scripts/record_snapshot.py`; output: committed fixtures) pseudonymizes.

Inputs and intermediate files live outside the repository (`private/` is git-ignored).

## Transformations (`scripts/build_fixtures.py`)

Every transformation is keyed with HMAC-SHA256 over a secret (`PSEUDONYMIZATION_KEY`, at least 32 characters, never committed). The mapping is therefore:
- **consistent:** the same real parcel becomes the same fake parcel in every source and on every day, so joins still work;
- **not reversible:** it cannot be inverted or recomputed without the key.

| field | treatment |
|---|---|
| borrower, trustee, owner names | replaced with `SYNTHETIC BORROWER 1234` and similar values. The extractor drops these fields anyway; they stay in the fixtures so that a test can prove they never reach the database |
| lender phone | removed (null) |
| parcel ID | the section/township/range prefix (about one square mile) is kept so IDs still validate; the 9-digit subdivision/block/lot suffix is replaced. Collisions are re-drawn |
| tax deed application number | sequence number replaced, year kept |
| street number | replaced; street name, city and ZIP kept |
| coordinates | one consistent offset per parcel: 100–250 m in a keyed direction |
| market values, taxes, amounts | multiplied by one keyed factor per parcel in [0.9, 1.1] |
| lender names (companies), dates, statuses, property types | kept |

## Checks performed when the fixtures were built
- None of the name and phone values from the purged files appears in the fixtures (443 search patterns, built from every distinct value of 6 or more characters). The only hit was a corporate lender name ("Deutsche Bank National Trust Company"), which is kept on purpose.
- None of the 170 real parcel IDs appears in the fixtures.
- `tests/test_pipeline.py::test_no_pii_reaches_the_database` asserts that no name or phone field reaches `raw`.

## Regenerating

The key used for the committed fixtures is not stored in the repository. Rebuilding with a different key produces different (equally valid) fixtures. Expected values in tests come from fixture structure (counts of removed, added and changed records), not from specific IDs, so tests do not depend on the key.
