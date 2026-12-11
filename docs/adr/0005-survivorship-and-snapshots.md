# ADR 0005: Survivorship rules and snapshot semantics

**Status:** accepted

## Survivorship (`curated.dim_parcel`)
| attribute | priority | rule |
|---|---|---|
| situs address, city, zip | parcels > latest foreclosure filing | replaced only by a source of equal or higher rank; within the same rank a NULL never replaces a value |
| point geometry | parcels > foreclosures > tax sales | same rule |
| valuation, building attributes | parcels only | `COALESCE(new, old)`: NULL never replaces a value |

Within a run, the latest foreclosure filing wins, with ties broken by `(recording_date, source_record_id)`, so the result does not depend on the order the server returns records in. A test asserts this.

## Snapshots
- The sources publish current state, not change logs, so each run extracts a full snapshot. Code violations are the exception: they use a 365-day window ending at `as_of`.
- Events and violations seen in a run get `last_seen_as_of = as_of` and `is_current = true`. Those absent from the run are kept, with `is_current = false`. History is never deleted.
- Curated "current" flags are as of the latest published date. Publishing an older `as_of` is therefore refused (watermark). Historical backfill of live sources is impossible because the sources keep no history; it is a documented non-goal.

## Assumptions to verify against live data
- **Code violation status:** a case is open unless its status is one of CLOSED, COMPLIED, VOID, CANCELLED or DISMISSED. The real status vocabulary was not available when this was written.
- **Foreclosure identity:** the layer has no stable natural key. `PARCEL_NUMBER|RECORD_TYPE_DESCRIPTION|RECORDING_DATE` is used, falling back to `OBJECTID`.
- **Paging:** all three ArcGIS layers are assumed to expose `OBJECTID` for stable paging order.
