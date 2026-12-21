"""Matched differences within one funding run. Missing pairs stay in the audit files."""

from itertools import combinations
from pathlib import Path

import pandas as pd

from ..data.common import write_csv


def _difference(left, right):
    """Cash is comparable only for two finite plans. Infeasibility uses all tested pairs."""
    a, b = left["all_status"], right["all_status"]
    tested = {a, b} <= {"feasible", "infeasible"}
    delta = left["all_cash_usd"] - right["all_cash_usd"] if a == b == "feasible" else None
    change = 100 * ((a == "infeasible") - (b == "infeasible")) if tested else None
    return delta, change


def paired_rows(rows):
    """Compare recipes with broad market, then compare each nested menu with its supersets."""
    cases = {(r["decision_date"], r["company_cap"], r["portfolio_id"], r["menu"]): r for r in rows}
    portfolios, menus = [], []
    for (day, cap, name, menu), row in cases.items():
        key = dict(decision_date=day, company_cap=cap, portfolio_id=name,
                   starting_value_usd=row["starting_value_usd"])
        base = cases[day, cap, "broad_market", menu]
        if name != "broad_market":
            extra, change = _difference(row, base)
            portfolios.append(dict(**key, menu=menu, fund_count=row["fund_count"], overlap=row["overlap"],
                                   status=row["all_status"], broad_status=base["all_status"],
                                   required_usd=row["all_cash_usd"], broad_usd=base["all_cash_usd"],
                                   extra_usd=extra, infeasible_delta_pp=change))
        if menu != "core":
            continue
        for small, large in combinations(("core", "expanded", "universe"), 2):
            before, after = cases[day, cap, name, small], cases[day, cap, name, large]
            saved, change = _difference(before, after)
            menus.append(dict(**key, smaller=small, larger=large, smaller_size=before["menu_size"],
                              larger_size=after["menu_size"], before_status=before["all_status"],
                              after_status=after["all_status"], before_usd=before["all_cash_usd"],
                              after_usd=after["all_cash_usd"], saved_usd=saved, infeasible_reduction_pp=change))
    return portfolios, menus


def menu_savings(menus: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Count newly feasible cases separately from savings on finite pairs."""
    expanded = menus[menus.larger_size > menus.smaller_size]
    savings = expanded.groupby(["smaller", "larger"], sort=False, as_index=False).agg(
        tested=("infeasible_reduction_pp", "count"), finite=("saved_usd", "count"),
        mean_saved_usd=("saved_usd", "mean"), newly_feasible=("infeasible_reduction_pp", lambda x: x.eq(100).sum()),
        infeasible_reduction_pp=("infeasible_reduction_pp", "mean"),
    )
    dates = expanded.loc[expanded.infeasible_reduction_pp.notna(), "decision_date"].nunique()
    return savings, int(dates)


def portfolio_ranking(pairs: pd.DataFrame) -> pd.DataFrame:
    """Rank portfolios with at least one tested pair, keeping missing cash blank."""
    ranking = pairs.groupby("portfolio_id", as_index=False).agg(
        tested=("infeasible_delta_pp", "count"), finite=("extra_usd", "count"),
        mean_extra_usd=("extra_usd", "mean"), infeasible_delta_pp=("infeasible_delta_pp", "mean"),
    ).sort_values("mean_extra_usd", ascending=False)
    return ranking[ranking.tested > 0]


def save_pairs(output: Path, rows: list[dict]) -> None:
    portfolios, menus = paired_rows(rows)
    for name, pairs in (("portfolio_pairs", portfolios), ("menu_pairs", menus)):
        write_csv(output / f"{name}.csv", pairs[0].keys(), pairs)
