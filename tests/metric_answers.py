"""Each library metric as MetricFlow prints it and as the engine gives it without dbt or
MetricFlow (the export and the source file), for the tests that compare the two: MetricFlow's
`mf query` (test_semantic_layer.py) and MetricService (test_metrics.py). Made-up data."""

from decimal import Decimal
from pathlib import Path

import duckdb

from concilium.build import EXPORT_NAME

METRICS = ("loans_per_month", "average_loan_days", "late_fees")


def number(x: str | None) -> str | None:
    """A metric value as MetricFlow prints it, compared to 6 decimal places."""
    return None if x in (None, "") else f"{Decimal(x):.6f}"


def answers(rows: list[dict], group: str | None) -> dict:
    return {(r[group] if group else "total"): tuple(number(r[m]) for m in METRICS)
            for r in rows}  # fmt: skip


def engine_answers(out: Path, library: Path, group: str | None, *, at_date: bool = False) -> dict:
    """Each metric as the engine gives it, without dbt or MetricFlow: the loans of loans.csv,
    each with the stable entity ids the engine resolved its member and item to (the export's
    loan__references), and a member's name as the engine reconciled it (its golden view): the
    current one, or with ``at_date`` the one true at the loan's date (business time, #34)."""
    when = "CAST(l.loaned_on AS TIMESTAMP)"
    true = (f"g.business_from <= {when} AND (g.business_to IS NULL OR g.business_to > {when})"
            if at_date else "g.business_to IS NULL")  # fmt: skip
    by = {None: "'total'", "metric_time__month": "strftime(date_trunc('month', CAST(l.loaned_on "
          "AS DATE)), '%Y-%m-%d %H:%M:%S')", "member": "m.entity_id", "item": "i.entity_id",
          "member__name": "g.name"}[group]  # fmt: skip
    sql = f"""
        SELECT {by} AS k, COUNT(l.loan_id), AVG(CAST(l.days AS INTEGER)),
               SUM(CAST(l.late_fee AS DECIMAL(8, 2)))
        FROM read_csv(?, all_varchar = true) AS l
        LEFT JOIN x.loan__references AS m ON m.record_id = l.loan_id AND m.field = 'member_ref'
        LEFT JOIN x.loan__references AS i ON i.record_id = l.loan_id AND i.field = 'item_code'
        LEFT JOIN x.member__golden_current AS g ON g.entity_id = m.entity_id AND g.valid_to IS NULL
            AND {true}
        GROUP BY 1"""
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{out / EXPORT_NAME}' AS x (READ_ONLY)")
        got = con.execute(sql, [str(library / "loans.csv")]).fetchall()
    finally:
        con.close()
    # no version true at a loan's date: MetricFlow shows the empty group as an empty text
    return {"" if k is None else k: (number(str(n)), number(str(avg)), number(str(fee)))
            for k, n, avg, fee in got}  # fmt: skip
