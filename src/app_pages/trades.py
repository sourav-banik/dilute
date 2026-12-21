"""Alternative trade plans for the current analysis."""

import pandas as pd
import streamlit as st

from src.analysis import PortfolioAnalysis
from src.dashboard import chart, show_trades


def sales_table(result: PortfolioAnalysis) -> pd.DataFrame:
    rows = []
    for option in result.budget_alternatives:
        plan = option.minimum_sales
        rows.append({
            "analysis_date": result.analysis_date.isoformat(),
            "company_cap_pct": result.company_cap_pct,
            "cash_ceiling_usd": float(option.cash_ceiling_usd),
            "minimum_sales_usd": plan.total_sales_usd, "cash_used_usd": plan.cash_used_usd,
            "feasible": plan.feasible,
        })
    amounts = {"minimum_sales_usd": 2, "cash_used_usd": 2}
    return pd.DataFrame(rows).astype(dict.fromkeys(amounts, float)).round(pd.Series(amounts))


@st.fragment
def show_sales(frame: pd.DataFrame) -> None:
    st.write("Minimum sales needed to meet the cap at each cash ceiling, with proceeds reinvested.")
    if not frame["feasible"].all():
        st.info("Blank sales amounts mean the cap is infeasible at that cash ceiling.")
    elif frame.minimum_sales_usd.eq(0).all():
        st.caption("No sales are needed at any of these cash ceilings.")
    # Use text categories so numeric cash ceilings are never treated as ordinal indices.
    frame = frame.assign(ceiling_label=frame.cash_ceiling_usd.map("${:,.2f}".format))
    chart(frame, "ceiling_label", {"minimum_sales_usd": "Minimum sales (USD)"}, "cash-sales",
          "Minimum ETF sales by available cash in dollars", dollars=True, bars=True)
    st.dataframe(frame[["cash_ceiling_usd", "minimum_sales_usd", "cash_used_usd", "feasible"]],
                 hide_index=True, alt="Sales feasibility and actual cash spent at each ceiling",
                 column_config={
                     "cash_ceiling_usd": st.column_config.NumberColumn("Cash ceiling", format="dollar"),
                     "minimum_sales_usd": st.column_config.NumberColumn("Minimum sales", format="dollar"),
                     "cash_used_usd": st.column_config.NumberColumn("Cash used", format="dollar"),
                     "feasible": "Cap achievable",
                 })


result = st.session_state.analysis
budget = result.budget_alternatives[-1]
st.write("Each plan starts from your original holdings. Trade amounts are rounded to cents for display.")

with st.grid(3, min_column_width=260):
    with st.container(border=True, height="stretch"):
        st.subheader("Minimum cash", icon=":material/payments:")
        st.caption("Meet the cap without selling, regardless of budget.")
        cash = result.minimum_purchases.required_cash_usd
        if cash is not None:
            st.markdown(f"**${cash:,.2f}** in new cash")
        show_trades(result.minimum_purchases, "minimum new cash without selling")
    with st.container(border=True, height="stretch"):
        st.subheader("Minimum sales", icon=":material/swap_horiz:")
        st.caption("Meet the cap within budget and reinvest all sale proceeds.")
        sales = budget.minimum_sales.total_sales_usd
        if sales is not None:
            st.markdown(f"**${sales:,.2f}** in sales")
        show_trades(budget.minimum_sales, "minimum sales within budget")
        if budget.cash_ceiling_usd:
            with st.expander("Compare with no new cash"):
                show_trades(result.budget_alternatives[0].minimum_sales, "minimum sales with no new cash")
    with st.container(border=True, height="stretch"):
        st.subheader("Lowest concentration", icon=":material/donut_small:")
        st.caption("Minimize the largest weight within budget without sales. It may still exceed the cap.")
        weight = budget.minimum_concentration.max_weight
        if weight is not None:
            st.markdown(f"**{weight:.4%}** largest weight")
        show_trades(budget.minimum_concentration, "lowest concentration within budget")

with st.container(border=True):
    st.subheader("Cash vs. sales", icon=":material/bar_chart:")
    show_sales(sales_table(result))
