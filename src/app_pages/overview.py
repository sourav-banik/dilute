"""Overview of the submitted portfolio, with a study preview before upload."""

import pandas as pd
import streamlit as st

from src.analysis import PortfolioAnalysis
from src.dashboard import download, show_history, show_trades
from src.data.common import DEFAULT_DATA_DIR


def show_filings(result: PortfolioAnalysis) -> None:
    if not result.filings:
        st.caption("Filing dates are unavailable for this snapshot.")
        return
    rows = pd.DataFrame([
        {"ticker": ticker, "analysis_date": result.analysis_date.isoformat(),
         "holdings_date": filing.holdings_date.isoformat(),
         "public_release_date": filing.released.isoformat(), "accession": filing.accession}
        for ticker, filing in sorted(result.filings.items())
    ])
    with st.expander(f"Source filings · latest public release {rows['public_release_date'].max()}"):
        st.dataframe(rows, hide_index=True, alt="Holdings and public release dates for each ETF filing")
        download(rows, "filings", "Download filing dates (CSV)")


result = st.session_state.analysis
if result is None:
    with st.container(border=True):
        instructions, sample = st.columns([3, 2], gap="large")
        with instructions:
            st.subheader("Analyze your ETFs", icon=":material/account_balance_wallet:")
            st.markdown(
                "1. Upload a **holdings CSV** or choose an example under **Holdings source**.\n"
                "2. Set your date, company cap and cash budget.\n"
                "3. Choose ETFs you’re willing to buy and select **Analyze portfolio**."
            )
        with sample:
            st.markdown("**Try a budget comparison**")
            st.write("Start with **Budget shortfall**, then try **Enough cash**. "
                     "Both use the same holdings and cap. Only the cash budget changes.")
            st.caption("For your own CSV, use ticker and value_usd as the column headers.")
    show_history(DEFAULT_DATA_DIR, preview=True)
else:
    minimum = result.minimum_purchases
    cash = minimum.required_cash_usd
    current = result.exposures
    with st.grid(4):
        st.metric("Cash needed without sales",
                  "Infeasible" if cash is None else f"${cash:,.2f}", border=True)
        st.metric("Starting value", f"${result.portfolio_value_usd:,.2f}", border=True)
        st.metric("Largest company now", f"{current['weight'].max():.4%}", border=True)
        st.metric("Companies over cap", int((current["weight"] > float(result.company_cap) + 1e-14).sum()),
                  border=True)

    if cash == 0:
        st.success("Every modeled company is already within the cap.")
    elif result.status == "feasible":
        st.success("The purchase plan fits your cash budget.")
    for warning in result.warnings:
        st.warning(warning)

    with st.container(border=True):
        st.subheader("Minimum purchases", icon=":material/shopping_cart:")
        show_trades(minimum, "minimum new cash without selling")
        with st.container(horizontal=True):
            st.page_link("src/app_pages/trades.py", label="Compare trade plans")
            st.page_link("src/app_pages/stress.py", label="Explore stress tests")

    st.subheader("Current company exposures", icon=":material/domain:")
    st.caption(f"{len(current):,} companies across your ETFs on {result.analysis_date}. "
               "Weights use the full invested balance, excluding your cash budget.")
    st.dataframe(
        current.reset_index(), hide_index=True,
        column_order=["company_name", "weight", "exposure_usd", "company_id", "is_uncertain"],
        column_config={
            "company_name": "Company",
            "weight": st.column_config.ProgressColumn(
                "Weight", format="percent", min_value=0, max_value=float(current["weight"].max()),
                help="Bars are scaled to the largest current company weight."
            ),
            "exposure_usd": st.column_config.NumberColumn("Exposure", format="dollar"),
            "company_id": "Company ID",
            "is_uncertain": "Uncertain match",
        },
        alt="Current dollar exposure and portfolio weight by company, largest first",
    )
    download(current.reset_index().assign(analysis_date=result.analysis_date.isoformat()),
             "exposures", "Download company exposures (CSV)")
    show_filings(result)
    st.subheader("Forecast for these holdings", icon=":material/query_stats:")
    if result.forecast is None:
        st.info("No forecast provider is configured for uploaded holdings. "
                "The Forecasts page shows estimates for the study portfolios.")
    else:
        forecast = result.forecast
        st.metric("Next-quarter top-up", f"${forecast.top_up_usd:,.2f}")
        if forecast.positive_probability is not None:
            st.metric("Chance of needing cash", f"{forecast.positive_probability:.2%}")
        if forecast.reserve_usd is not None:
            st.metric("Estimated reserve", f"${forecast.reserve_usd:,.2f}")
