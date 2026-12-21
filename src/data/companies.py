"""Report company exposures and excluded instruments for a dated ETF portfolio."""

from datetime import date


def report(db, cutoff: date, ticker: str | None, series_id: str | None, limit: int) -> None:
    # Keep the whole dated screen as identifier evidence even for one ticker.
    # Pass its exact file partitions to DuckDB to avoid scanning unrelated ZIP vintages.
    screen = db.execute("""
        SELECT DISTINCT archive_period, series_id, ticker FROM eligible_as_of(?)
    """, [cutoff]).fetchall()
    periods = {row[0] for row in screen}
    if ticker:
        matches = {sid for _, sid, symbol in screen if symbol == ticker}
        if len(matches) != 1:
            raise ValueError(f"No unique eligible series for {ticker} on {cutoff}")
        series_id = matches.pop()
    elif series_id:
        filing = db.execute("""
            SELECT archive_period FROM filings_as_of(?) WHERE series_id = ?
        """, [cutoff, series_id]).fetchone()
        if not filing:
            raise ValueError(f"No public filing for {series_id} on {cutoff}")
        periods.add(filing[0])
    if not periods:
        raise ValueError(f"No eligible ETFs on {cutoff}")

    db.execute("""
        CREATE OR REPLACE TEMP TABLE selected_positions AS
        FROM position_matches_as_of(?, ?, ?)
        WHERE (? IS NULL OR series_id = ?)
    """, [cutoff, series_id if not ticker else None, sorted(periods), series_id, series_id])
    summary = db.execute("""
        SELECT instrument, count(*), countif(is_uncertain),
               sum(CASE WHEN is_uncertain THEN weight_pct ELSE 0 END), countif(weight_mismatch),
               CASE WHEN count(weight_pct) = count(*) THEN sum(weight_pct) END
        FROM selected_positions GROUP BY instrument ORDER BY instrument
    """).fetchall()
    if not summary:
        raise ValueError("No reported positions for this selection")
    print(f"{cutoff}  {ticker or series_id or 'Eligible ETFs'}")
    for instrument, count, uncertain, uncertain_weight, mismatches, weight in summary:
        line = f"{instrument}: {count:,} positions"
        if series_id:
            line += f"  {weight:.6f}%" if weight is not None else "  incomplete weights"
        if uncertain:
            line += f"  {uncertain:,} uncertain"
            if series_id and uncertain_weight is not None:
                line += f" ({uncertain_weight:.6f}% of NAV)"
        if mismatches:
            line += f"  {mismatches:,} weight discrepancies"
        print(line)

    if not series_id:
        print(f"{len({sid for _, sid, _ in screen}):,} eligible series")
        return
    rows = db.execute("""
        SELECT company_id, company_name, weight_pct, position_count, is_uncertain, weight_mismatch
        FROM aggregate_companies('selected_positions')
        ORDER BY weight_pct DESC NULLS LAST, company_id LIMIT ?
    """, [limit]).fetchall()
    print("Weight | Company ID | Reported name | Positions | Match")
    for key, name, weight, count, uncertain, mismatch in rows:
        pct = f"{weight:.6f}%" if weight is not None else "unknown"
        label = "uncertain" if uncertain else "reported LEI"
        if mismatch:
            label += " (weight discrepancy)"
        print(f"{pct} | {key} | {name or '-'} | {count} | {label}")
