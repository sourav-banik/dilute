"""Matched historical strategies and path-specific follow-up funding."""

from pathlib import Path

import pandas as pd
import streamlit as st

from src.dashboard import chart, download, report, study_order
from src.data.common import DEFAULT_DATA_DIR
from src.research.comparison import after_repairs


@st.cache_data(show_spinner=False, max_entries=3)
def repair_report(path: Path, modified: int) -> pd.DataFrame:
    """Keep the small repair table in the cache and release the full ledger."""
    columns = ["strategy", "portfolio_id", "menu", "company_cap", "review_date", "breach",
               "excess_pp", "required_cash_usd", "contribution_usd", "status"]
    return after_repairs(pd.read_csv(path, usecols=columns))


root = DEFAULT_DATA_DIR / "results/research/strategies"
runs = sorted((p.parent for p in root.glob("*/*/summary.csv")), key=study_order, reverse=True)
if not runs:
    st.info("Run `python -m src.cli research compare` to compare the six strategies.")
    st.stop()
folder = st.sidebar.selectbox("Strategy study", runs, format_func=lambda p: f"{p.parent.name} / {p.name}")
if not (folder / "comparison.csv").is_file():
    st.info("The comparison file is missing. Run `python -m src.cli research compare` to rebuild the study.")
    st.stop()
summary = report(folder / "summary.csv")
paths = report(folder / "comparison.csv")
paths = paths[paths.included]
if paths.empty:
    st.info("No starting portfolios met the common coverage requirements.")
    st.stop()
opening = paths.iloc[0]
st.caption(rf"Each strategy starts with \${opening.starting_value_usd:,.2f} invested and "
           rf"\${opening.starting_cash_usd:,.2f} in cash. Amounts are averages per path.")
with st.container(border=True):
    st.subheader("How often did the cap break?")
    results = summary.assign(breach_pct=(summary.breach_frequency * 100).round(4))
    st.caption("The rate counts pre-trade breaches after the opening date, including unresolved breaches. "
               "Only reviews observed for all six strategies count.")
    if results.breach_pct.notna().any():
        chart(results, "strategy", {"breach_pct": "Breach rate"}, "strategy-rates",
              "Share of matched follow-up reviews above the company cap by strategy", bars=True)
    else:
        st.info("No follow-up date has an observation for every strategy.")
        download(results, "strategy-rates", "Download strategy summary (CSV)")
    st.dataframe(results, hide_index=True, column_order=[
        "strategy", "mean_cumulative_contributions_usd", "mean_cumulative_sales_usd", "mean_remaining_cash_usd",
        "breach_pct", "median_quarters_to_first_breach", "paired_reviews", "paths_without_observations"],
        column_config={"strategy": "Strategy", "mean_cumulative_contributions_usd": "Added ($)",
                       "mean_cumulative_sales_usd": "Sold ($)", "mean_remaining_cash_usd": "Cash left ($)",
                       "breach_pct": "Breach (%)", "median_quarters_to_first_breach": "Median quarters to first",
                       "paired_reviews": "Reviews", "paths_without_observations": "Unobserved paths"},
        alt="Average strategy funding, sales and cash with matched breach rates and timing")
    if summary.mean_provisional_sales_usd.gt(0).any():
        st.caption("Some sales are provisional until later returns become public.")

with st.container(border=True):
    st.subheader("Time to first observed breach")
    strategies = list(summary.strategy)
    strategy = st.selectbox("Strategy", strategies, index=strategies.index("minimum"))
    selected = paths[paths.strategy == strategy]
    first = selected.paired_quarters_to_first_breach.dropna().astype(int)
    st.caption(f"{len(first):,} of {len(selected):,} paths had an observed breach. "
               "Timing excludes paths without an observed breach. Gaps can delay detection.")
    if not first.empty:
        counts = first.value_counts().sort_index().rename_axis("quarters").reset_index(name="paths")
        st.bar_chart(counts, x="quarters", y="paths", x_label="Quarters from start", y_label="Paths",
                     alt="Number of paths by quarter of first observed breach")
    download(selected, "strategy-paths", "Download paths and breach dates (CSV)")

    st.subheader("Funding after a successful repair")
    st.caption("This follows each repaired portfolio through its own observable reviews. "
               "A blank next date means no later breach was observed. A blank amount means unknown funding.")
    source = folder / "reviews.csv"
    if strategy == "do_nothing":
        st.info("This strategy makes no repairs.")
    elif not source.is_file():
        st.info("The quarterly reviews needed to trace repairs are unavailable.")
    else:
        repairs = repair_report(source, source.stat().st_mtime_ns)
        keys = ["strategy", "portfolio_id", "company_cap", "menu"]
        follow = repairs.merge(selected[keys], on=keys, validate="many_to_one")
        if follow.empty:
            st.info("No successful repairs were recorded for this strategy.")
        else:
            st.caption(f"{follow.next_review_date.count():,} of {len(follow):,} repairs had a later breach. "
                       "Excess is measured in percentage points. Funding follows the selected strategy.")
            st.dataframe(follow, hide_index=True, column_order=[
                "portfolio_id", "menu", "company_cap", "review_date", "contribution_usd", "next_review_date",
                "next_excess_pp", "next_required_cash_usd", "next_contribution_usd", "next_status", "next_gap_before_breach"],
                column_config={"portfolio_id": "Portfolio", "menu": "List", "company_cap": st.column_config.NumberColumn(
                    "Cap", format="percent"), "review_date": "Repair date", "contribution_usd": "Added ($)",
                    "next_review_date": "Next breach", "next_excess_pp": "Excess (pp)", "next_status": "Outcome",
                    "next_required_cash_usd": "Needed ($)", "next_contribution_usd": "Funded ($)",
                    "next_gap_before_breach": "After gap"},
                alt="Repair dates and subsequent breach excess and funding")
            download(follow, "strategy-repairs", "Download repair follow-up (CSV)")
