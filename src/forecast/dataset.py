"""Freeze post-review features before looking up the next calendar review."""

from datetime import date
from math import fsum, isclose
from pathlib import Path

from ..data.common import write_csv
from ..data.returns import month_end
from ..exposure.filings import DatedMatrix
from ..research.design import Quarter, purchase_lists
from ..research.funding import holdings_overlap
from ..research.simulation import Simulation, prepare_simulation, review_quarter

FINITE = {"within_cap", "repaired", "insufficient_cash"}
KNOWN = FINITE | {"infeasible"}
POSITION_FIELDS = ("row_id", "ticker", "series_id", "class_id", "value_usd", "purchase_usd",
                   "return_opening_usd", "return_fraction", "return_public_date", "monthly_accessions")
FILING_FIELDS = ("review_date", "ticker", "series_id", "class_id", "accession_number",
                 "holdings_date", "public_release_date", "menus")


def _portfolio_return(outcome):
    if outcome is None:
        return None
    # Opening holdings earn the return. A quarter-end top-up earns nothing yet.
    return fsum(outcome["gains"].values()) / fsum(outcome["opening"].values())


def _positions(row_id, balances, quarter, purchases, outcome):
    for key, value in sorted(balances.items()):
        source = outcome["sources"].get(key) if outcome else None
        yield dict(row_id=row_id, ticker=quarter.eligible[key], series_id=key[0], class_id=key[1],
                   value_usd=value, purchase_usd=purchases.get(key, 0.0),
                   return_opening_usd=outcome["opening"].get(key) if outcome else None,
                   return_fraction=source.fraction if source else None,
                   return_public_date=source.published if source else None,
                   monthly_accessions=source.accessions if source else None)


def _snapshot(path: Simulation, q: Quarter, matrix: DatedMatrix | None, menu_releases, overlaps):
    """Read only state known immediately after this review. Never use final-vintage ledgers."""
    review = path.reviews[-1]
    day = review["review_date"]
    account = path.account
    marked = account.marked_through
    latest = account.outcomes.get(marked)
    previous = account.outcomes.get(month_end(marked, -3))
    row_id = f"{q.period}/{path.recipe.portfolio_id}/{path.menu}/{path.cap:g}"
    row = dict(row_id=row_id, **path.key, archive_period=q.period, review_date=day,
               current_status=review["status"], current_reason=review["reason"],
               features_available=review["status"] in KNOWN, menu_available=review["menu_available"],
               marked_through=marked, input_last_release_date=None,
               before_company_id=review["largest_company_id"], before_weight=review["before_weight"],
               current_weight=review["after_weight"], fund_count=None, overlap=None, invested_usd=None,
               latest_return_fraction=_portfolio_return(latest),
               previous_return_fraction=_portfolio_return(previous),
               return_public_date=max(s.published for s in latest["sources"].values()) if latest else None,
               prior_contribution_usd=path.reviews[-2]["contribution_usd"] if len(path.reviews) > 1 else None,
               prior_contributions_usd=fsum(r["contribution_usd"] for r in path.reviews[:-1]),
               current_required_usd=review["required_cash_usd"], contribution_usd=review["contribution_usd"],
               remaining_cash_usd=review["remaining_cash_usd"])
    if matrix is None or review["before_weight"] is None:
        return row, []

    balances = account.observed_balances()
    tickers = tuple(sorted(q.eligible[k] for k in balances))
    if tickers not in overlaps:
        overlaps[tickers] = holdings_overlap(matrix, tickers)
    total = fsum(balances.values())
    if not isclose(total, review["observed_invested_usd"] + review["contribution_usd"], abs_tol=1e-8):
        raise RuntimeError(f"Post-review balances do not reconcile for {row_id}.")

    # A zero top-up can be determined from the held ETFs alone. A breach
    # requires the whole eligible menu, even if the optimizer buys just one ETF.
    releases = [matrix.filings[t].released for t in tickers]
    releases.extend(s.published for o in account.outcomes.values() for s in o["sources"].values())
    if review["breach"] and review["menu_available"]:
        releases.append(menu_releases[path.menu])
    if max(releases) > day:
        raise ValueError(f"Future filing used in {row_id}.")
    row.update(input_last_release_date=max(releases), fund_count=len(tickers),
               overlap=overlaps[tickers], invested_usd=total)
    return row, list(_positions(row_id, balances, q, account.purchases.get(day, {}), latest))


def _pair(row, following):
    """Missing observations never jump to the next usable date or become zero cash."""
    target = month_end(row["review_date"], 3)
    if following is not None and (
        target != following["review_date"]
        or any(row[k] != following[k] for k in ("portfolio_id", "menu", "company_cap"))
    ):
        raise ValueError(f"Misaligned forecast outcome for {row['row_id']}.")
    status = following["current_status"] if following else "outside_window"
    known = status in KNOWN
    amount = following["current_required_usd"] if status in FINITE else None
    if status in FINITE and amount is None:
        raise ValueError("A feasible review must have a minimum top-up.")
    # A quarterly decision is only observable at that review, even if the
    # underlying filings were published earlier. Use available_date for splits.
    row.update(outcome_row_id=following["row_id"] if following else None, outcome_review_date=target,
               outcome_status=status, outcome_reason=following["current_reason"] if following else "",
               outcome_public_date=following["input_last_release_date"] if known else None,
               outcome_available_date=target if known else None,
               next_infeasible=status == "infeasible" if known else None, next_top_up_usd=amount,
               usable_for_feasibility=row["features_available"] and known,
               usable_for_amount=row["features_available"] and amount is not None)


def _filings(q, matrix, menus):
    day = date.fromisoformat(q.decision_date)
    members = {m.name: set(m.tickers) for m in menus if not m.missing}
    for (sid, cid), ticker in sorted(q.eligible.items()):
        source = matrix.filings[ticker]
        if not source.holdings_date <= source.released <= day:
            raise ValueError(f"Invalid filing dates for {ticker} in {q.period}.")
        yield dict(review_date=day, ticker=ticker, series_id=sid, class_id=cid,
                   accession_number=source.accession, holdings_date=source.holdings_date,
                   public_release_date=source.released,
                   menus="|".join(name for name, funds in members.items() if ticker in funds))


def build_dataset(root: Path, start: str | None, through: str | None, portfolio_id: str | None,
                  starting_value: float, cash_budget: float) -> int:
    """Replay the minimum strategy once. Snapshot each path before advancing it."""
    dates, paths = prepare_simulation(root, start, through, portfolio_id, starting_value, cash_budget)
    rows, positions, filings = [], [], []
    errors = False
    prior = []
    for q in dates:
        matrix, failed = review_quarter(root, q, paths)
        errors |= failed
        menu_releases, overlaps = {}, {}
        if matrix is not None:
            menus = purchase_lists(q)
            filings.extend(_filings(q, matrix, menus))
            menu_releases = {m.name: max(matrix.filings[t].released for t in m.tickers)
                             for m in menus if m.tickers and not m.missing}

        current = []
        for path in paths:
            row, details = _snapshot(path, q, matrix, menu_releases, overlaps)
            current.append(row)
            positions.extend(details)
        if prior:
            for row, following in zip(prior, current, strict=True):
                _pair(row, following)
        rows.extend(current)
        prior = current
    for row in prior:
        _pair(row, None)

    output = root / "results/forecast" / f"{dates[0].period}-{dates[-1].period}" / (portfolio_id or "all")
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "filings.csv", FILING_FIELDS, filings)
    write_csv(output / "positions.csv", POSITION_FIELDS, positions)
    write_csv(output / "dataset.csv", rows[0].keys(), rows)
    usable = sum(r["usable_for_amount"] for r in rows)
    impossible = sum(r["usable_for_feasibility"] and r["next_infeasible"] for r in rows)
    print(f"{len(rows):,} reviews, {usable:,} usable cash targets, {impossible:,} usable infeasible outcomes")
    print(f"Forecast dataset saved under {output}")
    return int(errors)
