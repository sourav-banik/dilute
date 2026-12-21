"""Separate company rallies and downside loss across the same trade plans."""

import pandas as pd
import streamlit as st

from src.analysis import DECLINE, PortfolioAnalysis, downside_table
from src.dashboard import chart, download, show_trades
from src.optimization.stress import RALLY


def stress_table(result: PortfolioAnalysis) -> pd.DataFrame:
    comparison = result.stress
    if comparison is None:
        return pd.DataFrame()
    rows = []
    for rank, (issuer, starting) in enumerate(comparison.starting_rallies.items(), 1):
        company = result.exposures.loc[issuer].get("company_name", issuer)
        current = comparison.current_rallies.get(issuer)
        robust = comparison.robust_rallies.get(issuer)
        rows.append({
            "analysis_date": result.analysis_date.isoformat(), "scenario": f"#{rank}",
            "company": company, "company_id": issuer, "rally_pct": RALLY * 100,
            "company_cap_pct": result.company_cap_pct,
            "no_trades_pct": starting.max_weight * 100,
            "minimum_cash_pct": current.max_weight * 100 if current else None,
            "stress_aware_pct": robust.max_weight * 100 if robust else None,
            "minimum_cash_usd": comparison.current.required_cash_usd,
            "stress_aware_cash_usd": comparison.robust.required_cash_usd,
        })
    # All-null columns still need a numeric type for the chart when a plan is infeasible.
    precision = {"no_trades_pct": 4, "minimum_cash_pct": 4, "stress_aware_pct": 4,
                 "minimum_cash_usd": 2, "stress_aware_cash_usd": 2}
    return pd.DataFrame(rows).astype(dict.fromkeys(precision, float)).round(pd.Series(precision))


@st.fragment
def show_stress(frame: pd.DataFrame) -> None:
    st.write(f"Each scenario raises one of the {len(frame)} largest companies by {RALLY:.0%}. "
             "The bars show the largest company weight after that move.")
    if frame.stress_aware_pct.isna().all():
        st.info("No purchase plan meets the cap across all rallies. Its values are left blank.")
    st.dataframe(frame[["scenario", "company", "company_id"]], hide_index=True,
                 column_config={"scenario": "Scenario", "company": "Rallying company", "company_id": "Company ID"},
                 alt="Company that rallies in each scenario, ranked by starting weight")
    chart(frame, "scenario", {"no_trades_pct": "No trades", "minimum_cash_pct": "Minimum cash",
                              "stress_aware_pct": "Stress-aware"}, "stress",
          "Largest company weight after each separate rally for three trading plans",
          bars=True, cap=frame.company_cap_pct.iloc[0])


result = st.session_state.analysis
if result.stress is None:
    st.info("Run the analysis again to calculate rally scenarios.")
else:
    comparison = result.stress
    robust = comparison.robust
    with st.grid(3):
        for label, amount in (("Minimum cash today", comparison.current.required_cash_usd),
                              ("Cash to withstand all rallies", robust.required_cash_usd),
                              ("Additional cash", comparison.extra_cash_usd)):
            st.metric(label, "Infeasible" if amount is None else f"${amount:,.2f}", border=True)

    with st.container(border=True):
        st.subheader("Largest company after each rally", icon=":material/bar_chart:")
        show_stress(stress_table(result))
    with st.container(border=True):
        st.subheader("Stress-aware purchases", icon=":material/shield:")
        st.caption("This purchase plan ignores the cash ceiling.")
        show_trades(robust, "the stress-aware purchase plan")

    with st.container(border=True):
        st.subheader(f"Loss from a {DECLINE:.0%} decline", icon=":material/trending_down:")
        st.caption("Only the selected company falls. Compare the dollars exposed before and after trades. "
                   "The cap check is after trades and before the fall. Minimum cash and rally protection ignore the budget.")
        companies = result.minimum_purchases.before
        names = companies["company_name"].to_dict() if "company_name" in companies else {}
        ids = companies.sort_values("exposure_usd", ascending=False, kind="stable").index
        issuer = st.selectbox("Company to stress", ids,
                              format_func=lambda key: f"{names[key]} ({key})" if key in names else key)
        losses = downside_table(result, issuer)
        losses = losses.round({key: 2 for key in losses if key.endswith("_usd")})
        st.dataframe(losses, hide_index=True,
                     column_order=["plan", "cash_ceiling_usd", "within_cap", "cash_used_usd", "sales_usd", "before_usd",
                                   "after_usd", "loss_usd", "loss_avoided_usd", "value_after_decline_usd", "feasible"],
                     column_config={"plan": "Plan", "within_cap": "Meets cap", "cash_ceiling_usd": "Budget ($)",
                                    "cash_used_usd": "Added ($)",
                                    "sales_usd": "Sold ($)", "before_usd": "Before ($)", "after_usd": "After ($)",
                                    "loss_usd": "Loss ($)", "loss_avoided_usd": "Avoided ($)",
                                    "value_after_decline_usd": "Ending value ($)"},
                     alt="Company exposure and portfolio dollar loss after a separate decline under each plan")
        st.caption("Avoided losses are relative to no trades. Negative values mean a larger loss. "
                   "Ending value includes new investment and excludes unused cash.")
        download(losses, "downside", "Download company exposure and losses (CSV)")
