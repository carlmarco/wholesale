"""Parcel identifier normalization.

Orange County, FL publishes the same parcel in two layouts:

* Display format, used by the Tax Sale dataset: ``SS-TT-RR-SSSS-BB-LLL``
  (section, township, range, subdivision, block, lot), e.g. ``29-22-28-8850-02-050``.
* GIS format, used by the parcel and foreclosure layers: 15 digits with the first
  three pairs reversed, ``RRTTSS`` + ``SSSSBBLLL``, e.g. ``282229885002050``.

The canonical key is the 15-digit GIS format. Stripping the dashes from a display ID
(the previous implementation) gives ``292228885002050`` and silently never joins.

The reversal is inferred from the PLSS grid that covers the county: townships 20-24 S,
ranges 27-34 E, sections 1-36. A display ID whose leading pairs are not a valid
section/township/range, or a GIS ID whose leading pairs are not range/township/section,
is rejected instead of guessed.
"""

from __future__ import annotations

import re

_DISPLAY = re.compile(r"^(\d{2})-(\d{2})-(\d{2})-(\d{4})-(\d{2})-(\d{3})$")
_GIS = re.compile(r"^\d{15}$")

TOWNSHIPS = range(20, 25)
RANGES = range(27, 35)
SECTIONS = range(1, 37)


def _valid_str(section: int, township: int, range_: int) -> bool:
    return section in SECTIONS and township in TOWNSHIPS and range_ in RANGES


def normalize_parcel_id(raw: str | None) -> str | None:
    """Return the canonical 15-digit parcel ID, or ``None`` if ``raw`` is not a valid ID."""
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None

    m = _DISPLAY.match(value)
    if m:
        sec, twp, rng, sub, blk, lot = m.groups()
        if not _valid_str(int(sec), int(twp), int(rng)):
            return None
        return f"{rng}{twp}{sec}{sub}{blk}{lot}"

    compact = value.replace(" ", "")
    if _GIS.match(compact):
        rng, twp, sec = int(compact[0:2]), int(compact[2:4]), int(compact[4:6])
        if not _valid_str(sec, twp, rng):
            return None
        return compact
    return None
