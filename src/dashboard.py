"""Shared charts, downloads, report loading and historical funding preview."""

from pathlib import Path

import pandas as pd
import streamlit as st

from .optimization import PurchasePlan, TradePlan


def show_trades(plan: PurchasePlan | TradePlan, label: str) -> None:
    if not plan.feasible:
        st.write("No combination of these trades can meet the cap.")
        return

    sales = {}
    if isinstance(plan, TradePlan):
        sales = plan.sales_usd
        st.caption(
            rf"New cash \${plan.cash_used_usd:,.2f}  ·  Sales \${plan.total_sales_usd:,.2f}"
            f"  ·  Largest company after trades {plan.max_weight:.4%}"
        )
    elif plan.purchases_usd and plan.after is not None:
        st.caption(f"New cash equals {plan.required_cash_fraction:.4%} of starting value. "
                   f"The largest company after purchases weighs {plan.after['weight'].max():.4%}.")
    rows = [
        {"ETF": ticker, "Action": action, "Amount": amount}
        for action, trades in (("Sell", sales), ("Buy", plan.purchases_usd))
        for ticker, amount in trades.items()
    ]
    if not rows:
        st.write("No trades needed for this plan.")
        return

    st.dataframe(
        rows, hide_index=True,
        column_config={"Amount": st.column_config.NumberColumn(format="dollar")},
        alt=f"ETF trades in dollars for {label}",
    )


def download(frame: pd.DataFrame, name: str, label: str) -> None:
    st.download_button(
        label, data=frame.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"dilute-{name}.csv", mime="text/csv", on_click="ignore",
        key=f"download_{name}", icon=":material/download:",
    )


def chart(frame: pd.DataFrame, x: str, measures: dict[str, str], name: str, description: str,
          *, dollars: bool = False, bars: bool = False, cap: float | None = None) -> None:
    """Use one ordered frame for the marks, selected rows and CSV, including gaps."""
    series: list[dict] = [
        {"name": label, "type": "bar" if bars else "line", "selectedMode": "multiple",
         "encode": {"x": x, "y": field, "tooltip": [field]}, "connectNulls": False,
         "symbolSize": 8, "lineStyle": {"type": "dashed" if i == 1 else "solid"}}
        for i, (field, label) in enumerate(measures.items())
    ]
    if cap is not None:
        series[0]["markLine"] = {
            "symbol": "none", "label": {"position": "insideEndTop", "formatter": f"Cap {cap:g}%"},
            "data": [{"yAxis": cap}],
        }
    event = st.echarts_chart(
        {
            "dataset": {"source": frame}, "series": series,
            "tooltip": {"trigger": "axis", "valueFormatter": "dollar" if dollars else "%.4f%%"},
            "legend": {"type": "scroll", "bottom": 0},
            "grid": {"left": 10, "right": 24 if bars else 44, "top": 18, "bottom": 52, "containLabel": True},
            "xAxis": {"type": "category", "axisLabel": {"hideOverlap": True}},
            "yAxis": {"type": "value", "axisLabel": {"formatter": "dollar" if dollars else "{value}%"}},
        },
        height=300, key=f"chart_{name}", on_select="rerun", alt=description,
    )
    indices = sorted({i for group in event.selection.selected for i in group["data_indices"]
                      if 0 <= i < len(frame)})
    if indices:
        st.dataframe(frame.iloc[indices], hide_index=True, alt=f"Selected rows for {description}")
    st.caption("Select a value to inspect its row. The CSV includes every row, with blanks for missing values.")
    download(frame, name, "Download chart data (CSV)")


@st.cache_data(show_spinner=False, max_entries=12)
def _read(path: Path, modified: int) -> pd.DataFrame:
    """Only cache local study reports. Replacing a file changes its cache key."""
    return pd.read_csv(path)


def report(path: Path) -> pd.DataFrame:
    return _read(path, path.stat().st_mtime_ns)


def study_order(folder: Path) -> tuple[str, bool, str, str]:
    """Sort study folders by end quarter, preferring the full panel on ties."""
    window = folder.parent.name
    return window.split("-")[-1], folder.name == "all", window, folder.name


def funding_table(source: pd.DataFrame) -> pd.DataFrame:
    fields = ["decision_date", "mean_all_fraction", "mean_largest_fraction",
              "all_infeasible_share", "paired_feasible", "evaluated", "unavailable", "solver_errors"]
    data = source[fields].sort_values("decision_date").reset_index(drop=True).copy()
    for field, label in (("mean_all_fraction", "all_companies_pct"),
                         ("mean_largest_fraction", "largest_only_pct"),
                         ("all_infeasible_share", "infeasible_pct")):
        data[label] = (pd.to_numeric(data.pop(field)) * 100).round(4)
    return data


def funding_report(root: Path, *, preview: bool = False) -> Path | None:
    folder = root / "results/research/funding"
    runs = sorted((p.parent.name for p in folder.glob("*/quarterly.csv")),
                  key=lambda name: (name == "all", name == "available-all", name), reverse=True)
    if not runs:
        return None

    def label(name):
        sample = name.removeprefix("available-")
        period = "All quarters" if sample == "all" else sample
        return period + (" / eligible members" if name.startswith("available-") else " / fixed lists")

    run = runs[0]
    if not preview:
        run = st.sidebar.selectbox("Funding report", runs, key="funding_run",
                                   format_func=label, persist_state="session")
        if run.startswith("available-"):
            st.caption("Each purchase list uses only its eligible members on that date. List sizes can change.")
        else:
            st.caption("Each fixed purchase list requires all its members to be eligible on the review date.")
    return folder / run


def show_history(root: Path, *, preview: bool = False) -> None:
    folder = funding_report(root, preview=preview)
    if folder is None:
        if preview:
            with st.container(horizontal=True):
                st.page_link("src/app_pages/history.py")
                st.page_link("src/app_pages/forecasts.py")
            return
        st.info("No quarterly funding results found. Run `python -m src.cli research funding`.")
        return
    run = folder.name
    try:
        data = funding_table(report(folder / "quarterly.csv"))
    except (OSError, ValueError, KeyError) as exc:
        st.error(f"Could not read the quarterly funding report. {exc}")
        return
    if data.empty:
        st.info("This report contains no quarterly results.")
        return
    latest = data.iloc[-1]
    if preview:
        st.subheader("Historical study", icon=":material/history:")
    st.caption(f"Study portfolios as of {latest.decision_date} · "
               "Funding is the average share of starting value needed across cases feasible under both limits.")
    with st.grid(4):
        for field, label in (("all_companies_pct", "All companies"), ("largest_only_pct", "Largest only"),
                             ("infeasible_pct", "Infeasible cases"), ("evaluated", "Cases evaluated")):
            value = latest[field]
            display = f"{value:,.0f}" if field == "evaluated" else f"{value:.2f}%"
            trend = data[field] if len(data) > 1 and data[field].notna().all() else None
            st.metric(label, "Unavailable" if pd.isna(value) else display, border=True,
                      chart_data=trend, chart_type="area")
    if preview:
        st.page_link("src/app_pages/history.py", label="Explore quarterly funding")
        return
    with st.container(border=True):
        st.subheader("Quarterly funding needs", icon=":material/monitoring:")
        st.caption(f"{data.decision_date.iloc[0]} to {latest.decision_date} · "
                   "Study portfolios reset each quarter. Infeasibility uses all evaluated cases.")
        chart(data, "decision_date", {"all_companies_pct": "All companies", "largest_only_pct": "Largest only",
                                      "infeasible_pct": "Infeasible cases"}, f"funding-{run}",
              "Quarterly funding requirements and share of infeasible cases in the historical study")
    with st.expander("Quarterly values and coverage"):
        st.dataframe(data, hide_index=True, alt="Quarterly funding percentages and case counts")
