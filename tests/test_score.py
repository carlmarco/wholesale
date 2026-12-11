from datetime import date, timedelta

from sqlalchemy import text

from wholesaler.pipeline import sqlfiles

AS_OF = date(2025, 12, 1)


def setup(conn, pid, events, open_nearby):
    conn.execute(
        text(
            "INSERT INTO curated.dim_parcel (parcel_id, first_seen_as_of, last_seen_as_of) VALUES (:p, :d, :d)"
        ),
        {"p": pid, "d": AS_OF},
    )
    for i, (source, etype, status, scheduled, current) in enumerate(events):
        conn.execute(
            text(
                "INSERT INTO curated.fct_distress_event (source, source_event_id, event_type, parcel_id, status, "
                "scheduled_date, first_seen_as_of, last_seen_as_of, is_current) "
                "VALUES (:s, :id, :t, :p, :st, :sch, :d, :d, :cur)"
            ),
            {
                "s": source,
                "id": f"{pid}-{i}",
                "t": etype,
                "p": pid,
                "st": status,
                "sch": scheduled,
                "d": AS_OF,
                "cur": current,
            },
        )
    conn.execute(
        text(
            "INSERT INTO curated.parcel_violation_proximity (parcel_id, as_of_date, radius_m, n_violations, n_open_violations) "
            "VALUES (:p, :d, 402.336, :n, :n)"
        ),
        {"p": pid, "d": AS_OF, "n": open_nearby},
    )


def test_components_tiers_and_exclusions(db):
    with db.begin() as conn:
        setup(
            conn,
            "282229000000001",
            [
                ("tax_sales", "tax_deed_application", "Active Sale", None, True),
                (
                    "foreclosures",
                    "notice_of_foreclosure",
                    "Notice of Foreclosure",
                    AS_OF + timedelta(days=30),
                    True,
                ),
            ],
            open_nearby=3,
        )
        setup(
            conn,
            "282229000000002",
            [("foreclosures", "lis_pendens", "Lis Pendens", None, True)],
            open_nearby=9,
        )
        setup(
            conn,
            "282229000000003",
            [("tax_sales", "tax_deed_application", "Active Sale", None, False)],
            open_nearby=0,
        )
        sqlfiles.execute(conn, "curated/score.sql", {"as_of": AS_OF})
        rows = {
            r.parcel_id: r for r in conn.execute(text("SELECT * FROM curated.lead_score_daily"))
        }

    a = rows["282229000000001"]
    assert a.components == {
        "tax_deed": 35,
        "foreclosure": 25,
        "auction_within_90d": 10,
        "stacked_distress": 10,
        "open_violations_nearby": 12,
    }
    assert (a.score, a.tier) == (92, "A")
    b = rows["282229000000002"]
    assert (b.score, b.tier) == (25 + 20, "B")  # violations capped at 5 * 4
    assert "282229000000003" not in rows  # no current distress, no score
