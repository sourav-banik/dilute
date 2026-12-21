"""Evaluate next-quarter contribution amounts and positive top-up probabilities."""

from pathlib import Path

import pandas as pd

from .backtest import backtest, coverage_groups, find_dataset, load_dataset, write_reports
from .models import predict

PREDICTIONS = ("baseline_source", "median_per_10000", "ridge_per_10000", "median_usd",
               "ridge_usd", "historical_probability", "logistic_probability")


def _scores(predictions):
    labeled = predictions.dropna(subset=["actual_per_10000"])
    paired = labeled.dropna(subset=["logistic_probability"])
    return dict(
        amount_rows=len(labeled), amount_evaluation_dates=labeled["review_date"].nunique(),
        median_mae_per_10000=(labeled["median_per_10000"] - labeled["actual_per_10000"]).abs().mean(),
        ridge_mae_per_10000=(labeled["ridge_per_10000"] - labeled["actual_per_10000"]).abs().mean(),
        probability_rows=len(paired), probability_evaluation_dates=paired["review_date"].nunique(),
        historical_brier=((paired["historical_probability"] - paired["positive"]) ** 2).mean(),
        logistic_brier=((paired["logistic_probability"] - paired["positive"]) ** 2).mean(),
    )


def _fold_scores(results):
    scores = _scores(results)
    if results["logistic_probability"].isna().all():
        scores["status"] = "one_class"
    return scores


def evaluate(frame: pd.DataFrame, min_train_dates: int = 4):
    """Score both model comparisons on the same held-out dates as the reserve study."""
    folds, predictions = backtest(frame, min_train_dates, predict, PREDICTIONS, _fold_scores)
    summary = dict(min_train_dates=min_train_dates, prediction_dates=predictions["review_date"].nunique(),
                   predictions=len(predictions), **_scores(predictions))
    return folds, predictions, pd.DataFrame([summary])


def run_evaluation(root: Path, dataset: Path | None, min_train_dates: int) -> int:
    source = dataset if dataset is not None else find_dataset(root)
    print(f"Forecast dataset {source}")
    folds, predictions, summary = evaluate(load_dataset(source), min_train_dates)
    output = source.parent / "evaluation"
    coverage = pd.DataFrame([dict(counts, **_scores(group)) for counts, group in coverage_groups(predictions)])
    write_reports(output, folds=folds, predictions=predictions, summary=summary, coverage=coverage)

    scores = summary.iloc[0]
    print(f"Cash MAE per $10,000 across {int(scores['amount_evaluation_dates'])} distinct evaluation dates")
    if scores["amount_rows"]:
        print(f"  Historical median ${scores['median_mae_per_10000']:,.2f}    Ridge ${scores['ridge_mae_per_10000']:,.2f}")
    else:
        print("  Insufficient history or no observed cash targets.")
    print(f"Positive top-up Brier score across {int(scores['probability_evaluation_dates'])} distinct evaluation dates")
    if scores["probability_rows"]:
        print(f"  Historical rate {scores['historical_brier']:.5f}    Logistic {scores['logistic_brier']:.5f}")
    else:
        print("  Insufficient paired observations with both training classes.")
    print(f"Evaluation reports saved under {output}")
    return 0
