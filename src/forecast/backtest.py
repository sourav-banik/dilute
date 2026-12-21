"""Shared data validation, dated model inputs and reporting for forecast comparisons."""

from pathlib import Path

import numpy as np
import pandas as pd

from .dataset import FINITE, KNOWN
from .models import CATEGORIES, DOLLARS, NUMERIC, PATH, UNIT

OUTCOME_DATES = ("outcome_review_date", "outcome_public_date", "outcome_available_date")
INPUT_DATES = ("marked_through", "input_last_release_date", "return_public_date")
FLAGS = ("features_available", "usable_for_amount", "next_infeasible")
IDENTITY = ("row_id", "portfolio_id", "menu", "company_cap", "review_date")
DETAILS = (*IDENTITY, "invested_usd", "outcome_status", *OUTCOME_DATES, "next_top_up_usd",
           "actual_per_10000", "positive", "outcome_menu_coverage")

# The predictor receives current inputs only. Even diagnostic fields derived
# from next quarter's purchase list stay outside the model.
FEATURES = ("portfolio_id", "invested_usd", *NUMERIC, *DOLLARS, *CATEGORIES)


def find_dataset(root: Path) -> Path:
    folder = root / "results/forecast"
    files = sorted(folder.glob("*/*/dataset.csv"))
    if not files:
        raise ValueError("No forecast dataset found. Run python -m src.cli forecast build first.")
    full = [f for f in files if f.parent.name == "all"]
    candidates = full or files
    if len(candidates) != 1:
        raise ValueError("Multiple forecast datasets found. Select one with --dataset PATH.")
    return candidates[0]


def _outcome_coverage(frame: pd.DataFrame) -> pd.Series:
    """Check Step 19's links before using the following review for diagnostics."""
    coverage = pd.Series("unknown", index=frame.index)
    if "outcome_row_id" not in frame:
        return coverage
    linked = frame["outcome_row_id"].notna()
    if not linked.equals(frame["outcome_status"].ne("outside_window")):
        raise ValueError("Expected a next-review link for each outcome inside the study window.")
    earlier = frame.loc[linked]
    source_fields = [*PATH, "review_date", "current_status", "current_required_usd", "input_last_release_date"]
    if "menu_available" in frame:
        source_fields.append("menu_available")
    later = earlier[["outcome_row_id"]].join(frame.set_index("row_id")[source_fields], on="outcome_row_id")
    matches = (later[list(PATH)].eq(earlier[list(PATH)]).all(axis=1)
               & later["review_date"].eq(earlier["outcome_review_date"])
               & later["review_date"].eq(earlier["review_date"] + pd.offsets.QuarterEnd())
               & later["current_status"].eq(earlier["outcome_status"]))
    expected_amount = later["current_required_usd"].where(later["current_status"].isin(FINITE))
    expected_release = later["input_last_release_date"].where(later["current_status"].isin(KNOWN))
    matches &= (expected_amount.eq(earlier["next_top_up_usd"])
                | (expected_amount.isna() & earlier["next_top_up_usd"].isna()))
    matches &= (expected_release.eq(earlier["outcome_public_date"])
                | (expected_release.isna() & earlier["outcome_public_date"].isna()))
    if not matches.all():
        key = earlier.loc[~matches, "row_id"].iloc[0]
        raise ValueError(f"Outcome does not match the next review for {key}.")
    if "menu_available" in later:
        menu = later["menu_available"].map({True: "complete", False: "incomplete"})
        coverage.loc[linked] = menu.fillna("unknown")
    return coverage


def load_dataset(source: Path) -> pd.DataFrame:
    frame = pd.read_csv(source, dtype=dict.fromkeys((*FLAGS, "menu_available"), "boolean"))
    required = {*IDENTITY, *FLAGS, *INPUT_DATES, *OUTCOME_DATES, *NUMERIC, *DOLLARS, *CATEGORIES,
                "invested_usd", "outcome_status", "next_top_up_usd"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Missing forecast columns: {', '.join(sorted(missing))}")
    for field in ("review_date", *INPUT_DATES, *OUTCOME_DATES):
        frame[field] = pd.to_datetime(frame[field], format="%Y-%m-%d")
    for field in (*NUMERIC, *DOLLARS, "invested_usd", "next_top_up_usd"):
        frame[field] = pd.to_numeric(frame[field], errors="raise").astype(float)
    if frame.empty or frame[list(IDENTITY)].isna().any().any() or frame["row_id"].duplicated().any():
        raise ValueError("Expected unique forecast rows with complete portfolio and date keys.")
    if not frame["review_date"].dt.is_quarter_end.all():
        raise ValueError("Expected calendar quarter-end review dates.")
    if frame.duplicated(["review_date", *PATH]).any():
        raise ValueError("Duplicate portfolio, menu and cap on one review date.")

    available = frame["features_available"].fillna(False)
    inputs = frame.loc[available]
    has_returns = inputs[["latest_return_fraction", "previous_return_fraction"]].notna().any(axis=1)
    if (inputs[["marked_through", "input_last_release_date"]].isna().any().any() or
            (has_returns & inputs["return_public_date"].isna()).any() or
            inputs[list(INPUT_DATES)].gt(inputs["review_date"], axis=0).any().any()):
        raise ValueError("Forecast inputs must have been public by their review date.")
    if not (np.isfinite(inputs["invested_usd"]) & inputs["invested_usd"].gt(0)).all():
        raise ValueError("Each forecast needs a positive, finite invested value.")

    # Infeasible and unknown targets have no finite dollar amount or binary cash label.
    usable = frame["usable_for_amount"].fillna(False)
    valid = (available & frame["outcome_status"].isin(FINITE) & frame["next_infeasible"].eq(False).fillna(False)
             & frame["next_top_up_usd"].ge(0) & np.isfinite(frame["next_top_up_usd"])
             & frame[list(OUTCOME_DATES)].notna().all(axis=1)
             & frame["outcome_review_date"].eq(frame["review_date"] + pd.offsets.QuarterEnd()))
    if (usable & ~valid).any():
        raise ValueError("A usable target requires a finite next-quarter amount and all outcome dates.")
    frame["outcome_menu_coverage"] = _outcome_coverage(frame)
    frame["actual_per_10000"] = (frame["next_top_up_usd"].where(usable) / frame["invested_usd"].where(usable)) * UNIT
    frame["positive"] = frame["next_top_up_usd"].gt(0).astype(float).where(usable)
    # If even one usable label for a review date arrived late, delay the whole
    # training group. Test labels are never consulted to select prediction rows.
    ready = frame[list(OUTCOME_DATES)].max(axis=1).where(usable)
    frame["train_after"] = ready.groupby(frame["review_date"]).transform("max")
    return frame.sort_values(["review_date", "row_id"]).reset_index(drop=True)


def review_folds(frame: pd.DataFrame, min_train_dates: int):
    """Yield the audit record and eligible train/test rows for each review date."""
    if min_train_dates < 1:
        raise ValueError("--min-train-dates must be at least 1.")
    history = frame.loc[frame["actual_per_10000"].notna()]
    for day, batch in frame.groupby("review_date", sort=True):
        test = batch.loc[batch["features_available"].fillna(False)]
        train = history.loc[(history["review_date"] < day) & (history["train_after"] < day)]
        count = train["review_date"].nunique()
        if not train.empty and not train[list(OUTCOME_DATES)].lt(day).all().all():
            raise RuntimeError(f"Training cutoff failed on {day}.")
        fold = dict(prediction_date=day, status="ready", train_dates=count, train_rows=len(train),
                    latest_train_review_date=train["review_date"].max(),
                    latest_train_public_date=train["outcome_public_date"].max(),
                    latest_train_available_date=train["outcome_available_date"].max(),
                    latest_train_outcome_date=train["outcome_review_date"].max(),
                    available_inputs=len(test), train_positive_rows=int(train["positive"].sum()))
        if test.empty or count < min_train_dates:
            fold.update(status="no_inputs" if test.empty else "insufficient_history", predictions=0)
        yield fold, train, test


def backtest(frame, min_train_dates, predictor, columns, score_fold=None):
    """Join observations to forecasts only after predicting every eligible row on a date."""
    folds, forecasts = [], []
    for fold, train, test in review_folds(frame, min_train_dates):
        folds.append(fold)
        if fold["status"] != "ready":
            continue
        estimates = predictor(train[[*FEATURES, "actual_per_10000", "positive"]], test[list(FEATURES)])
        if not estimates.index.equals(test.index):
            raise RuntimeError("Forecasts do not match the held-out portfolio rows.")
        results = test[list(DETAILS)].join(estimates)
        forecasts.append(results)
        observed = int(results["actual_per_10000"].notna().sum())
        fold.update(status="evaluated" if observed else "unscored",
                    predictions=len(results), evaluated_rows=observed)
        if score_fold is not None:
            fold.update(score_fold(results))

    if forecasts:
        predictions = pd.concat(forecasts, ignore_index=True)
    else:
        predictions = frame.iloc[:0][list(DETAILS)].reindex(columns=[*DETAILS, *columns])
    return pd.DataFrame(folds), predictions


def coverage_groups(predictions):
    """Report selection effects on fixed predictions, without changing the scoring sample."""
    for label in ("complete", "incomplete", "unknown"):
        group = predictions.loc[predictions["outcome_menu_coverage"] == label]
        actual = group["actual_per_10000"]
        counts = dict(outcome_menu_coverage=label, predictions=len(group),
                      unscored_rows=int(actual.isna().sum()), zero_rows=int(actual.eq(0).sum()),
                      positive_rows=int(actual.gt(0).sum()))
        yield counts, group


def write_reports(output: Path, **reports: pd.DataFrame) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name, report in reports.items():
        pending = output / f"{name}.csv.tmp"
        report.to_csv(pending, index=False, date_format="%Y-%m-%d")
        pending.replace(output / f"{name}.csv")
