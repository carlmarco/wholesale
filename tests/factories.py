"""Minimal source payloads in the exact shape each API returns."""

from __future__ import annotations

from datetime import UTC, date, datetime
from itertools import count

_oid = count(1)


def ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp() * 1000)


def tax_sale(
    tda: str, parcel_display: str, *, status="Active Sale", sale="12/18/2025", lonlat=None
) -> dict:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(lonlat)} if lonlat else None,
        "properties": {
            "OBJECTID": next(_oid),
            "USER_TDA_NUM": tda,
            "USER_PARCEL": parcel_display,
            "USER_Sale_Date": sale,
            "USER_Deed_Status": status,
        },
    }


def foreclosure(
    parcel: str,
    recorded: date,
    *,
    rtype="Lis Pendens",
    address=None,
    lonlat=None,
    auction=None,
    oid=None,
) -> dict:
    return {
        "attributes": {
            "OBJECTID": oid or next(_oid),
            "PARCEL_NUMBER": parcel,
            "RECORD_TYPE_DESCRIPTION": rtype,
            "RECORDING_DATE": ms(recorded),
            "AUCTION_DATE": ms(auction) if auction else None,
            "SITUS_ADDRESS": address,
            "SITUS_CITY": "ORLANDO",
            "SITUS_ZIP": "32801",
            "DEFAULT_AMOUNT": 0,
            "OPENING_BID": 0,
        },
        "geometry": {"x": lonlat[0], "y": lonlat[1]} if lonlat else None,
    }


def parcel(
    parcel_id: str, *, address="100 MAIN ST", total_mkt=200000, lonlat=(-81.38, 28.54)
) -> dict:
    return {
        "attributes": {
            "OBJECTID": next(_oid),
            "PARCEL": parcel_id,
            "SITUS": address,
            "SITUS_CITY": "ORLANDO",
            "SITUS_ZIP": "32801",
            "TOTAL_MKT": total_mkt,
            "LAND_MKT": 50000,
            "AYB": 1975,
            "LATITUDE": lonlat[1] if lonlat else None,
            "LONGITUDE": lonlat[0] if lonlat else None,
        }
    }


def violation(apno: str, opened: date, *, x_ft=535000.0, y_ft=1540000.0, status="Open") -> dict:
    return {
        "apno": apno,
        "casetype": "Housing",
        "casedt": f"{opened.isoformat()}T00:00:00.000",
        "caseinfostatus": status,
        "gpsx": str(x_ft),
        "gpsy": str(y_ft),
        "derived_address": "1 TEST ST",
    }
