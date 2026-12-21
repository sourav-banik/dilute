"""Matched strategy outcomes and the orders behind them."""

from itertools import groupby
from math import fsum, isclose
from pathlib import Path
from statistics import median

import pandas as pd

from ..data.common import write_csv
from .reports import mean_field
from .strategies import STRATEGIES


def _breaches(reviews, indices):
    hits = [i for i in indices if reviews[i]["breach"]]
    first = hits[0] if hits else None
    return dict(observed_reviews=len(indices), breaches=len(hits),
                breach_frequency=len(hits) / len(indices) if indices else None,
                first_breach_date=reviews[first]["review_date"] if hits else None,
                quarters_to_first_breach=first)


def _matched_reviews(group):
    """Pair observed exposures by date and separately flag incomplete purchase lists."""
    if tuple(p.strategy for p in group) != STRATEGIES:
        raise ValueError("Each comparison requires one path for every strategy.")
    calendar = [r["review_date"] for r in group[0].reviews]
    if not calendar or any([r["review_date"] for r in p.reviews] != calendar for p in group[1:]):
        raise ValueError("Strategies must share the same review dates.")

    # A missing ETF can prevent trading while leaving exposure observable.
    # Keep the opening review out of both follow-up samples.
    paired = [i for i in range(1, len(calendar)) if all(p.reviews[i]["breach"] is not None for p in group)]
    with_menu = [i for i in paired if all(p.reviews[i]["menu_available"] for p in group)]
    return paired, with_menu


def compare_paths(paths, starting_value):
    """Compare the six copies of each portfolio, menu and cap on the same calendar."""
    for _, group in groupby(paths, key=lambda path: path.key):
        group = list(group)
        paired, with_menu = _matched_reviews(group)
        opening = group[0].reviews[0]
        n = len(group[0].reviews)
        # Select by opening coverage. A later disclosure gap cannot remove a
        # starting portfolio. Solver failures invalidate the comparison.
        reason = ""
        if opening["breach"] is None:
            reason = opening["reason"] or "Missing opening valuation"
        elif not opening["menu_available"]:
            reason = "Incomplete opening purchase list"
        elif any(r["status"] == "solver_error" for p in group for r in p.reviews):
            reason = "Solver error in comparison group"
        for path in group:
            reviews = path.reviews
            account = path.account
            if (reviews[0]["opening_cash_usd"] != opening["opening_cash_usd"] or
                    reviews[0]["observed_invested_usd"] != opening["observed_invested_usd"]):
                raise RuntimeError("Mismatched initial holdings or cash across strategies.")
            contributions = fsum(r["contribution_usd"] for r in reviews)
            sales = fsum(fsum(s.values()) for s in account.sales.values())
            buys = fsum(fsum(b.values()) for b in account.purchases.values())
            if not (isclose(contributions + account.cash, opening["opening_cash_usd"], abs_tol=1e-8)
                    and isclose(buys, contributions + sales, abs_tol=1e-8)):
                raise RuntimeError(f"Unbalanced strategy cash flows for {path.key} {path.strategy}.")
            observed = [i for i in range(1, n) if reviews[i]["breach"] is not None]
            metrics = _breaches(reviews, observed)
            common = _breaches(reviews, paired)
            yield dict(**path.key, strategy=path.strategy, included=not reason, exclusion_reason=reason,
                       starting_value_usd=starting_value, starting_cash_usd=opening["opening_cash_usd"],
                       cumulative_contributions_usd=contributions, cumulative_sales_usd=sales,
                       remaining_cash_usd=account.cash,
                       provisional_sales_usd=fsum(fsum(s.values()) for d, s in account.sales.items()
                                                  if d > account.marked_through),
                       opening_breach=reviews[0]["breach"], follow_up_reviews=n - 1, **metrics,
                       **{f"paired_{k}": v for k, v in common.items()},
                       paired_reviews_with_menu=len(with_menu),
                       paired_breaches_with_menu=sum(reviews[i]["breach"] for i in with_menu),
                       blocked_reviews=sum(r["status"] == "unavailable" and r["breach"] is not None
                                           for r in reviews),
                       unavailable_reviews=sum(r["status"] == "unavailable" for r in reviews),
                       solver_errors=sum(r["status"] == "solver_error" for r in reviews))


def summarize(rows):
    """Average path dollar totals. Pool only reviews observed for every strategy."""
    for strategy in STRATEGIES:
        subset = [r for r in rows if r["strategy"] == strategy and r["included"]]
        count = sum(r["paired_observed_reviews"] for r in subset)
        hits = sum(r["paired_breaches"] for r in subset)
        with_menu = sum(r["paired_reviews_with_menu"] for r in subset)
        hits_with_menu = sum(r["paired_breaches_with_menu"] for r in subset)
        times = [r["paired_quarters_to_first_breach"] for r in subset
                 if r["paired_first_breach_date"] is not None]

        yield dict(strategy=strategy, paths=len(subset),
                   mean_cumulative_contributions_usd=mean_field(subset, "cumulative_contributions_usd"),
                   mean_cumulative_sales_usd=mean_field(subset, "cumulative_sales_usd"),
                   mean_remaining_cash_usd=mean_field(subset, "remaining_cash_usd"),
                   breach_frequency=hits / count if count else None,
                   median_quarters_to_first_breach=median(times) if times else None,
                   paired_reviews=count, breaches=hits, paths_with_breach=len(times),
                   paths_without_observations=sum(r["paired_observed_reviews"] == 0 for r in subset),
                   mean_provisional_sales_usd=mean_field(subset, "provisional_sales_usd"),
                   paired_reviews_with_menu=with_menu, paired_breaches_with_menu=hits_with_menu,
                   breach_frequency_with_menu=hits_with_menu / with_menu if with_menu else None,
                   blocked_reviews=sum(r["blocked_reviews"] for r in subset))


def after_repairs(reviews: pd.DataFrame) -> pd.DataFrame:
    """Pair each repair with the next observed pre-trade breach on that same path."""
    keys = ["strategy", "portfolio_id", "menu", "company_cap"]
    ordered = reviews.sort_values([*keys, "review_date"])
    # Every repair begins with a breach. Include intervening unfunded breaches
    # even when the purchase list or cash requirement was unavailable.
    hits = ordered.loc[ordered["breach"].eq(True)].copy()
    hits["gaps"] = ordered.breach.isna().cumsum()
    fields = ["review_date", "excess_pp", "required_cash_usd", "contribution_usd", "status", "gaps"]
    following = hits.groupby(keys)[fields].shift(-1)
    following["gap_before_breach"] = (following.gaps > hits.gaps).where(following.review_date.notna())
    repaired = hits.loc[hits.status == "repaired", [*keys, "review_date", "contribution_usd"]]
    return repaired.join(following.drop(columns="gaps").add_prefix("next_"))


def _trades(paths):
    for path in paths:
        for order in path.trades:
            day = order["review_date"]
            key = order["series_id"], order["class_id"]
            account = path.account
            yield dict(order, strategy=path.strategy, ordered_buy_usd=order["buy_usd"],
                       ordered_sale_usd=order.get("sale_usd", 0.0),
                       buy_usd=account.purchases[day].get(key, 0.0),
                       sale_usd=account.sales.get(day, {}).get(key, 0.0),
                       provisional=day in account.sales and day > account.marked_through)


def _show(value, fmt=",.2f"):
    return format(value, fmt) if value is not None else "-"


def save_comparison(output: Path, paths, starting_value: float) -> None:
    output.mkdir(parents=True, exist_ok=True)
    rows = list(compare_paths(paths, starting_value))
    summary = list(summarize(rows))
    write_csv(output / "comparison.csv", rows[0].keys(), rows)
    write_csv(output / "summary.csv", summary[0].keys(), summary)
    write_csv(output / "reviews.csv", ("strategy", *paths[0].reviews[0]),
              (dict(strategy=p.strategy, **r) for p in paths for r in p.reviews))
    write_csv(output / "trades.csv", ("strategy", *paths[0].key, "review_date", "ticker", "series_id",
              "class_id", "ordered_buy_usd", "ordered_sale_usd", "buy_usd", "sale_usd", "provisional"),
              _trades(paths))

    coverage = summary[0]
    print(f"Matched groups {coverage['paths']:,}/{len(rows) // len(STRATEGIES):,}"
          f"   Shared follow-up reviews per strategy {coverage['paired_reviews']:,}"
          f"   With a complete purchase list {coverage['paired_reviews_with_menu']:,}")
    print("Strategy           Mean added $    Mean sold $    Mean cash $    Breach rate   Median first (qtrs)")
    for row in summary:
        print(f"{row['strategy']:17} {_show(row['mean_cumulative_contributions_usd']):>13}"
              f" {_show(row['mean_cumulative_sales_usd']):>14} {_show(row['mean_remaining_cash_usd']):>14}"
              f" {_show(row['breach_frequency'], '.2%'):>14} {_show(row['median_quarters_to_first_breach'], 'g'):>21}")
    if any(r["provisional_sales_usd"] for r in rows):
        print("Sale totals include provisional orders awaiting returns. See trades.csv for details.")
    print(f"Strategy reports saved under {output}")
