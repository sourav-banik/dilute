"""Matched study pairs, with the fixed and eligible-member designs kept separate."""

import streamlit as st

from src.dashboard import download, funding_report, report
from src.data.common import DEFAULT_DATA_DIR
from src.research.pairs import menu_savings, portfolio_ranking

folder = funding_report(DEFAULT_DATA_DIR)
if folder is None or not all((folder / name).is_file() for name in ("portfolio_pairs.csv", "menu_pairs.csv")):
    st.info("Generate paired results with `python -m src.cli research funding`. "
            "Add `--available-only` to evaluate the eligible members of each list.")
    st.stop()

portfolios = report(folder / "portfolio_pairs.csv")
menus = report(folder / "menu_pairs.csv")
if menus.empty:
    st.info("The selected study has no paired decisions.")
    st.stop()
cap = st.sidebar.selectbox("Company cap", sorted(menus.company_cap.unique()), index=None,
                           placeholder="All caps", format_func=lambda value: f"{value:.1%}")
days = sorted(menus.decision_date.unique(), reverse=True)
day = st.sidebar.selectbox("Decision date", ["All dates", *days])
if day != "All dates":
    portfolios = portfolios[portfolios.decision_date == day]
    menus = menus[menus.decision_date == day]
if cap is not None:
    portfolios = portfolios[portfolios.company_cap == cap]
    menus = menus[menus.company_cap == cap]
st.caption(rf"Starting value \${menus.starting_value_usd.iloc[0]:,.2f} per case. "
           "Cash differences require two feasible plans. Infeasibility uses all evaluated pairs.")

with st.container(border=True):
    st.subheader("Does adding funds reduce the cash needed?")
    st.caption("Each pair holds the portfolio, cap and date fixed. Only larger lists count as expansions.")
    savings, dates = menu_savings(menus)
    if savings.tested.sum():
        st.caption(f"Matched expansions on {dates} of {menus.decision_date.nunique()} selected dates. "
                   "A positive reduction means fewer infeasible cases, in percentage points.")
        st.dataframe(savings.round(4), hide_index=True,
                     column_config={"smaller": "From", "larger": "To", "tested": "Tested", "finite": "Both feasible",
                                    "mean_saved_usd": "Mean saved ($)", "newly_feasible": "Newly feasible",
                                    "infeasible_reduction_pp": "Infeasibility reduction (pp)"},
                     alt="Average cash saved and reduction in infeasibility for each purchase list expansion")
    else:
        st.info("No larger purchase list could be compared for this selection.")
    if (folder / "menus.csv").is_file():
        with st.expander("Dated ETF lists and missing members"):
            inventory = report(folder / "menus.csv")
            inventory = inventory[inventory.decision_date.isin(menus.decision_date)]
            st.dataframe(inventory, hide_index=True,
                         alt="Eligible ETF symbols and missing members for each purchase list on each selected date")
            download(inventory, "purchase-lists", "Download dated lists (CSV)")
    download(menus, "menu-pairs", "Download all menu pairs (CSV)")

with st.container(border=True):
    st.subheader("Cost relative to broad market")
    menu = st.selectbox("Purchase list", ["universe", "expanded", "core"])
    pairs = portfolios[portfolios.menu == menu]
    ranking = portfolio_ranking(pairs)
    st.caption("Positive values mean more cash or more infeasible cases than IVV on the same dates. "
               "Matched cases can differ by portfolio. Infeasibility differences are in percentage points.")
    if not ranking.empty:
        st.dataframe(ranking.round(4), hide_index=True, height=290,
                     column_config={"portfolio_id": "Portfolio", "tested": "Tested", "finite": "Both feasible",
                                    "mean_extra_usd": "Mean extra ($)", "infeasible_delta_pp": "Infeasibility change (pp)"},
                     alt="Portfolio rankings by extra cash relative to IVV and change in infeasibility in percentage points")
        shared = pairs.dropna(subset=["overlap", "extra_usd"])
        if not shared.empty:
            st.subheader("Fund count and overlap", divider="gray")
            st.caption("Each point is a portfolio, date and cap. Overlap is the average share "
                       "of assets held in common across ETF pairs.")
            points = shared.assign(overlap_pct=shared.overlap * 100, funds=shared.fund_count.astype(str))
            st.scatter_chart(points, x="overlap_pct", y="extra_usd", color="funds",
                             x_label="Holdings overlap (%)", y_label="Extra cash vs. IVV (USD)",
                             alt="Extra cash compared with IVV by holdings overlap, grouped by number of ETFs")
    else:
        st.info("No evaluated portfolios share this date, cap and purchase list with IVV.")
    download(pairs, "portfolio-pairs", "Download portfolio pairs (CSV)")
