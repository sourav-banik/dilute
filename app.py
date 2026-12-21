"""Dilute navigation and session-local analysis inputs."""

import csv
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path

import streamlit as st

from src.analysis import analyze_portfolio
from src.data.common import DEFAULT_DATA_DIR
from src.research.coverage import quarters

EXAMPLES = Path(__file__).resolve().parent / "examples"
with (EXAMPLES / "scenarios.csv").open(encoding="utf-8", newline="") as source:
    scenarios = {row["scenario"]: row for row in csv.DictReader(source)}


@st.cache_data(ttl=300, show_spinner=False)
def purchase_menus(root: Path) -> dict[date, list[str]]:
    """Only the public suggestions are shared across sessions."""
    return {
        date.fromisoformat(q.decision_date): sorted(q.eligible.values())
        for q in quarters(root) if not q.gap
    }


def clear_analysis() -> None:
    st.session_state.analysis = None


def select_portfolio() -> None:
    clear_analysis()
    case = scenarios.get(st.session_state.holdings_source)
    if case:
        st.session_state.update(
            analysis_date=date.fromisoformat(case["analysis_date"]),
            company_cap=float(case["company_cap_pct"]),
            cash_budget=float(case["cash_budget_usd"]),
            eligible_tickers=case["eligible_tickers"].split(),
        )


def holdings_csv() -> bytes | None:
    """Read the example or upload through the same CSV validation path."""
    selection = st.selectbox(
        "Holdings source", ["Upload CSV", *scenarios], key="holdings_source", on_change=select_portfolio,
        help="Choose an example to load its holdings and settings.",
    )
    if selection in scenarios:
        filename = scenarios[selection]["portfolio"]
        portfolio = (EXAMPLES / filename).read_bytes()
        st.download_button(f"Download {filename}", portfolio, filename, "text/csv",
                           key="download_example", icon=":material/download:", on_click="ignore")
        return portfolio
    upload = st.file_uploader("Holdings CSV", type="csv", key="portfolio", on_change=clear_analysis,
                              help="Upload a UTF-8 CSV with ticker and value_usd columns.")
    return upload.getvalue() if upload is not None else None


st.set_page_config(layout="wide", page_icon=":material/donut_small:")
st.session_state.setdefault("analysis", None)

overview = st.Page("src/app_pages/overview.py", title="Overview", default=True, icon=":material/dashboard:",
                   help="Review your holdings, company exposures and minimum cash requirement.")
pages = {
    "Portfolio": [
        overview,
        st.Page("src/app_pages/trades.py", title="Trade plans", icon=":material/swap_horiz:",
                help="Compare purchases, sales and concentration at different cash ceilings."),
        st.Page("src/app_pages/stress.py", title="Stress tests", icon=":material/show_chart:",
                help="Compare concentration after rallies and dollar losses after separate declines."),
    ],
    "Research": [
        st.Page("src/app_pages/history.py", title="Historical funding", icon=":material/history:",
                help="Explore the funding study, quarter by quarter."),
        st.Page("src/app_pages/comparisons.py", title="Portfolio comparisons", icon=":material/compare_arrows:",
                help="Compare portfolio costs, overlap and purchase lists on matched dates."),
        st.Page("src/app_pages/strategies.py", title="Strategies", icon=":material/timeline:",
                help="Compare funding, sales and first observed breaches."),
        st.Page("src/app_pages/forecasts.py", title="Forecasts", icon=":material/query_stats:",
                help="Inspect saved next-quarter estimates and reserve forecasts."),
    ],
}
page = st.navigation(pages, position="sidebar", expanded=True)
st.set_page_config(page_title=f"{page.title} | Dilute")
study = any(item.url_path == page.url_path for item in pages["Research"])

# Keep input widgets mounted across pages so navigation preserves the analysis.
with st.sidebar:
    inputs = (st.expander("Portfolio inputs", icon=":material/tune:") if study
              else st.container(gap="xsmall"))
    with inputs:
        portfolio = holdings_csv()
        try:
            menus = purchase_menus(DEFAULT_DATA_DIR)
        except (OSError, ValueError, KeyError, csv.Error):
            menus = {}
        day = st.date_input("Analysis date", value=max(menus, default=date.today()),
                            format="YYYY-MM-DD", key="analysis_date", min_value=date(2019, 1, 1),
                            on_change=clear_analysis)
        cap = st.number_input("Company cap (%)", min_value=0.001, max_value=100.0,
                              value=10.0, step=0.5, format="%.3f", key="company_cap", on_change=clear_analysis)
        budget = st.number_input("Cash budget (USD)", min_value=0.0, value=0.0,
                                 step=100.0, format="%.2f", key="cash_budget", on_change=clear_analysis)
        menu_day = max((d for d in menus if d <= day), default=None)
        options = menus[menu_day] if menu_day else []
        eligible = st.multiselect(
            "Eligible ETFs for purchases", options, accept_new_options=True, key="eligible_tickers",
            placeholder="Select or type a ticker", on_change=clear_analysis,
            help="Press Enter to add a ticker. All tickers are checked on the analysis date.",
        )
        submitted = st.button("Analyze portfolio", type="primary", icon=":material/analytics:",
                              width="stretch", key="analyze")
        st.caption(f"{len(options):,} ETF suggestions as of {menu_day}." if menu_day
                   else "No dated suggestions available. Enter tickers manually.")

if submitted:
    clear_analysis()
    if portfolio is None:
        st.error("Upload a holdings CSV with ticker and value_usd columns.")
    elif not eligible:
        st.error("Select at least one ETF you are willing to buy.")
    else:
        try:
            with st.spinner("Checking filings and comparing trade plans…"):
                st.session_state.analysis = analyze_portfolio(
                    StringIO(portfolio.decode("utf-8-sig"), newline=""),
                    analysis_date=day, eligible_tickers=eligible,
                    company_cap=Decimal(str(cap)) / 100, cash_budget=budget,
                    include_scenarios=True,
                )
        except UnicodeDecodeError:
            st.error("Save the holdings CSV as UTF-8 and upload it again.")
        except (ValueError, OSError, RuntimeError, csv.Error) as exc:
            st.error(str(exc))
        else:
            if study:
                st.switch_page(overview)

if study:
    st.title(page.title, icon=page.icon)
else:
    result = st.session_state.analysis
    if result is None:
        st.title("Dilute", icon=":material/donut_small:")
        st.write("How much new cash would bring every company in your ETFs within your limit?")
        if page.url_path:
            st.info(f"Analyze a portfolio in the sidebar to see {page.title.lower()}.")
            st.page_link(overview, label="Portfolio setup and example")
            st.stop()
    else:
        st.title("Portfolio overview" if not page.url_path else page.title, icon=page.icon)
        st.caption(f"{result.analysis_date}  ·  {len(result.holdings)} ETF{'s' if len(result.holdings) != 1 else ''}  ·  "
                   f"{result.company_cap:.3%} cap  ·  ${result.cash_budget_usd:,.2f} budget")
page.run()
