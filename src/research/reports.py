"""Paired funding statistics and comparisons within the same quarter, cap and menu."""

from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean

import numpy as np
from scipy.stats import rankdata

from ..data.common import write_csv
from .chart import write_chart
from .pairs import save_pairs


def mean_field(rows, column):
    return fmean(r[column] for r in rows) if rows else None


def summarize(rows: list[dict]) -> dict:
    """Use identical samples for the two plans within each comparison."""
    counts = Counter(r["all_status"] for r in rows)
    tested = [r for r in rows if r["all_status"] in ("feasible", "infeasible")]
    paired = [r for r in tested if r["all_status"] == "feasible"]
    largest_impossible = sum(r["largest_status"] == "infeasible" for r in tested)
    return dict(
        planned=len(rows), evaluated=len(tested), unavailable=counts["unavailable"],
        solver_errors=counts["solver_error"], paired_feasible=len(paired),
        zero_cash=sum(r["all_cash_fraction"] == 0 for r in paired),
        all_infeasible=counts["infeasible"], largest_infeasible=largest_impossible,
        all_infeasible_share=counts["infeasible"] / len(tested) if tested else None,
        largest_infeasible_share=largest_impossible / len(tested) if tested else None,
        mean_all_fraction=mean_field(paired, "all_cash_fraction"),
        mean_largest_fraction=mean_field(paired, "largest_cash_fraction"),
        mean_extra_fraction=mean_field(paired, "extra_cash_fraction"),
    )


def _rank_correlation(x, y):
    # Ties include portfolios needing no cash. A constant sample has no correlation.
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return float(np.corrcoef(rankdata(x), rankdata(y))[0, 1])


def compare_overlap(rows: list[dict]) -> dict:
    """Contrast count and overlap on the same multi-fund portfolios."""
    tested = [r for r in rows if r["overlap"] is not None and r["all_status"] in ("feasible", "infeasible")]
    finite = [r for r in tested if r["all_status"] == "feasible"]
    comparison = dict(multi_fund_evaluated=len(tested), multi_fund_feasible=len(finite))
    for predictor in ("fund_count", "overlap"):
        comparison[f"{predictor}_cash_spearman"] = _rank_correlation(
            [r[predictor] for r in finite], [r["all_cash_fraction"] for r in finite]
        )
        comparison[f"{predictor}_infeasible_spearman"] = _rank_correlation(
            [r[predictor] for r in tested], [int(r["all_status"] == "infeasible") for r in tested]
        )
    return comparison


def save_reports(output: Path, rows: list[dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    by_date, matched = defaultdict(list), defaultdict(list)
    for row in rows:
        day = (row["archive_period"], row["decision_date"])
        by_date[day].append(row)
        matched[(*day, row["menu"], row["company_cap"])].append(row)

    quarterly = [dict(archive_period=period, decision_date=day, **summarize(group))
                 for (period, day), group in sorted(by_date.items())]
    comparisons = [
        dict(archive_period=period, decision_date=day, menu=menu, company_cap=cap,
             **summarize(group), **compare_overlap(group))
        for (period, day, menu, cap), group in sorted(matched.items())
    ]
    write_csv(output / "cases.csv", rows[0].keys(), rows)
    write_csv(output / "quarterly.csv", quarterly[0].keys(), quarterly)
    write_csv(output / "comparisons.csv", comparisons[0].keys(), comparisons)
    save_pairs(output, rows)
    write_chart(output, quarterly, comparisons)
