"""Performance and dated predictions from saved forecast runs."""

from pathlib import Path

import pandas as pd
import streamlit as st

from src.dashboard import download, report, study_order
from src.data.common import DEFAULT_DATA_DIR


def show_forecasts(root: Path) -> None:
    st.caption("Saved forecasts follow the study portfolios and their changing balances. "
               "They do not estimate cash needs for an uploaded CSV.")
    folder = root / "results/forecast"
    choices = {"Top-ups and probabilities": "evaluation", "90th-percentile reserves": "reserve"}
    runs = sorted({p.parent.parent for kind in choices.values()
                   for p in folder.glob(f"*/*/{kind}/predictions.csv")}, key=study_order, reverse=True)
    if not runs:
        st.info("No saved predictions found. Run `python -m src.cli forecast build`, then "
                "`python -m src.cli forecast evaluate` or `python -m src.cli forecast reserve`.")
        return
    run = st.sidebar.selectbox("Study window and portfolio set", runs,
                               format_func=lambda p: f"{p.parent.name} · {p.name}",
                               key="forecast_run", persist_state="session")
    available = [label for label, kind in choices.items() if (run / kind / "predictions.csv").is_file()]
    view = st.sidebar.radio("Estimate", available, key="forecast_kind", persist_state="session")
    kind = choices[view]
    if len(available) == 1:
        command = "reserve" if kind == "evaluation" else "evaluate"
        st.caption(f"Only {view.lower()} are saved for this run. Generate the other report with "
                   f"`python -m src.cli forecast {command} --dataset {run / 'dataset.csv'}`.")
    selected = run / kind
    try:
        forecast_accuracy(selected)
        selection = selected / "selection.csv"
        if selection.is_file():
            choice = report(selection).iloc[0]
            st.caption(f"The full study selected the {choice['selected_method']} reserve. {choice['reason']}.")
        forecast_rows(selected)
    except (OSError, KeyError, ValueError, IndexError) as exc:
        st.error(f"Could not read the saved forecast report. {exc}")


def forecast_accuracy(folder: Path) -> None:
    """Compare held-out predictions over the full window, independent of the date picker."""
    summary = folder / "summary.csv"
    if not summary.is_file():
        return
    st.subheader("Out-of-sample performance")
    st.caption("All scored dates in the selected study. The date and portfolio filters apply only to individual estimates.")
    scores = report(summary)
    coverage = folder / "coverage.csv"
    if coverage.is_file() and st.checkbox("Only outcomes with a complete purchase list"):
        scores = report(coverage)
        scores = scores[scores.outcome_menu_coverage == "complete"]
    sample = "evaluated_rows" if folder.name == "reserve" else "amount_rows"
    if scores.empty or not scores[sample].sum():
        st.info("No matching outcomes were available for scoring.")
        return
    if folder.name == "reserve":
        scores = scores.assign(shortfall_pct=(100 * scores.shortfall_rate).round(3))
        fields = ["method", "evaluation_dates", "evaluated_rows", "shortfall_pct",
                  "mean_shortfall_per_10000", "mean_unused_per_10000", "pinball_loss_per_10000"]
        st.caption("Mean shortfall and unused cash include zeros, per $10,000 invested. "
                   "Lower quantile loss is better. It weights shortfalls nine times as heavily as unused cash.")
    else:
        fields = ["amount_evaluation_dates", "amount_rows", "median_mae_per_10000", "ridge_mae_per_10000",
                  "probability_evaluation_dates", "probability_rows", "historical_brier", "logistic_brier"]
        st.caption("Compare average absolute dollar errors per $10,000 and Brier scores for the probability "
                   "of needing cash. Lower values are better for both.")
    st.dataframe(scores, column_order=fields, hide_index=True, column_config={
        "method": "Method", "evaluation_dates": "Dates", "evaluated_rows": "Cases",
        "shortfall_pct": "Fell short (%)", "mean_shortfall_per_10000": "Shortfall ($)",
        "mean_unused_per_10000": "Unused ($)", "pinball_loss_per_10000": "Quantile loss",
        "amount_evaluation_dates": "Cash dates", "amount_rows": "Cash cases",
        "median_mae_per_10000": "Median error ($)", "ridge_mae_per_10000": "Ridge error ($)",
        "probability_evaluation_dates": "Probability dates", "probability_rows": "Probability cases",
        "historical_brier": "Historical Brier", "logistic_brier": "Logistic Brier",
    }, alt="Forecast errors and sample sizes on later dates for the historical benchmark and model")
    download(scores, f"{folder.name}-performance", "Download performance (CSV)")


def forecast_rows(folder: Path) -> None:
    data = report(folder / "predictions.csv")
    folds_path = folder / "folds.csv"
    folds = report(folds_path).set_index("prediction_date") if folds_path.is_file() else pd.DataFrame()
    days = sorted(set(data["review_date"].dropna()) | set(folds.index), reverse=True)
    if not days:
        st.info("The report has no predictions or training dates. Check input coverage and training history.")
        return
    day = st.sidebar.selectbox("Forecast review date", days, key="forecast_date", persist_state="session")
    rows = data.loc[data.review_date == day]
    if rows.empty:
        reason = folds.loc[day, "status"]
        if reason == "insufficient_history":
            st.info("Too few earlier review dates had public outcomes to train the model on this date.")
        elif reason == "no_inputs":
            st.info("No study portfolios had usable inputs on this date.")
        else:
            st.info(f"No predictions were saved for {day}. The training report lists {reason}.")
        return
    options = sorted(rows["portfolio_id"].unique())
    portfolio = st.sidebar.selectbox("Study portfolio", options, index=None, placeholder="All available portfolios",
                                     key="forecast_portfolio", persist_state="session")
    if portfolio:
        rows = rows.loc[rows.portfolio_id == portfolio]
    if rows.empty:
        st.info("No forecast matches this portfolio and date. Choose another portfolio or review date.")
        return
    target = rows["outcome_review_date"].iloc[0]
    with st.grid(4):
        st.metric("Review date", day, border=True)
        st.metric("Target date", target, border=True)
        st.metric("Portfolios", rows.portfolio_id.nunique(), border=True)
        st.metric("Estimates", len(rows), border=True)
    if day in folds.index and "latest_train_public_date" in folds:
        released = folds.loc[day, "latest_train_public_date"]
        if pd.notna(released):
            st.caption(f"Latest public release among training outcomes was {released}.")
    fields = ["portfolio_id", "menu", "company_cap", "invested_usd"]
    if folder.name == "evaluation":
        fields += ["median_usd", "ridge_usd", "historical_probability", "logistic_probability"]
        if rows["logistic_probability"].isna().any():
            st.info("Logistic probabilities are blank when training outcomes lack both zero and positive cash needs.")
    else:
        fields += ["historical_reserve_usd", "boosted_reserve_usd"]
    fields += ["review_date", "outcome_review_date"]
    fields += [field for field in ("next_top_up_usd", "historical_shortfall_usd", "boosted_shortfall_usd",
                                   "historical_unused_usd", "boosted_unused_usd") if field in rows]
    formatted = {
        "portfolio_id": "Portfolio", "menu": "Purchase list", "company_cap": "Company cap",
        "invested_usd": "Invested", "median_usd": "Historical median", "ridge_usd": "Ridge estimate",
        "historical_probability": "Historical chance of cash", "logistic_probability": "Logistic chance of cash",
        "historical_reserve_usd": "Historical reserve", "boosted_reserve_usd": "Boosted reserve",
        "review_date": "Review date", "outcome_review_date": "Target date", "next_top_up_usd": "Actual top-up",
        "historical_shortfall_usd": "Historical shortfall", "boosted_shortfall_usd": "Boosted shortfall",
        "historical_unused_usd": "Historical unused", "boosted_unused_usd": "Boosted unused",
    }
    config = {key: st.column_config.NumberColumn(label, format="dollar" if key.endswith("_usd") else "percent")
              if key.endswith(("_usd", "_probability", "_cap")) else label
              for key, label in formatted.items() if key in fields}
    with st.container(border=True):
        st.subheader("Next-quarter top-ups" if folder.name == "evaluation" else "90th-percentile reserves",
                     icon=":material/table_chart:")
        st.dataframe(rows[fields], hide_index=True, column_config=config,
                     alt="Saved estimates for the next review by study portfolio, purchase list and company cap")
        download(rows[fields], f"{folder.name}-{day}", "Download forecasts (CSV)")


show_forecasts(DEFAULT_DATA_DIR)
