"""Compare next-quarter reserve estimates on the same portfolios and review dates."""

from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor

from .backtest import backtest, coverage_groups, find_dataset, load_dataset, write_reports
from .models import UNIT, historical_baselines, model_inputs

QUANTILE = 0.90
METHODS = ("historical", "boosted")
MIN_EVALUATION_DATES = 8
MIN_REDUCTION = 0.05
BLOCK_DATES = 4
RESAMPLES = 5000
SEED = 21


def predict_reserves(train: pd.DataFrame, test: pd.DataFrame) -> pd.DataFrame:
    """Estimate both quantiles per $10,000, then restore the same current NAV."""
    estimates = historical_baselines(train, test, quantile=QUANTILE)
    x_train, x_test = model_inputs(train, test)
    model = GradientBoostingRegressor(
        loss="quantile", alpha=QUANTILE, n_estimators=100, learning_rate=0.05,
        max_depth=2, min_samples_leaf=10, random_state=SEED,
    )
    model.fit(x_train, train["actual_per_10000"])
    estimates["boosted_per_10000"] = np.maximum(0.0, model.predict(x_test))
    return estimates


def reserve_errors(predictions: pd.DataFrame) -> pd.DataFrame:
    """Keep unknown outcomes blank, including the indicator for falling short."""
    result = predictions.copy()
    scale = result["invested_usd"] / UNIT
    for method in METHODS:
        reserve = result[f"{method}_per_10000"]
        result[f"{method}_reserve_usd"] = reserve * scale
        gap = result["actual_per_10000"] - reserve
        # Avoid counting floating-point round trips as a missed reserve.
        gap = gap.mask(gap.abs() < 1e-10, 0.0)
        short = gap.clip(lower=0)
        unused = (-gap).clip(lower=0)
        result[f"{method}_fell_short"] = gap.gt(0).astype("boolean").where(gap.notna())
        result[f"{method}_shortfall_usd"] = short * scale
        result[f"{method}_unused_usd"] = unused * scale
        result[f"{method}_loss_per_10000"] = QUANTILE * short + (1 - QUANTILE) * unused
    return result


def _summary(scored: pd.DataFrame, method: str) -> dict:
    short = scored[f"{method}_shortfall_usd"]
    unused = scored[f"{method}_unused_usd"]
    misses = short.gt(0)
    normalizer = UNIT / scored["invested_usd"]
    return dict(method=method, quantile=QUANTILE, evaluated_rows=len(scored),
                evaluation_dates=scored["review_date"].nunique(),
                shortfall_count=int(misses.sum()), shortfall_rate=misses.mean(),
                mean_reserve_usd=scored[f"{method}_reserve_usd"].mean(),
                mean_shortfall_usd=short.mean(), mean_shortfall_when_short_usd=short[misses].mean(),
                mean_unused_usd=unused.mean(), mean_shortfall_per_10000=(short * normalizer).mean(),
                mean_unused_per_10000=(unused * normalizer).mean(),
                pinball_loss_per_10000=scored[f"{method}_loss_per_10000"].mean())


def _lower_gain(scored: pd.DataFrame) -> float:
    """Approximate a one-sided lower bound using paired blocks of consecutive scored dates."""
    # Keep every portfolio on a date together. Sum loss differences and counts
    # so unequal date sizes retain the same row weights as the headline scores.
    gain = scored["historical_loss_per_10000"] - scored["boosted_loss_per_10000"]
    daily = gain.groupby(scored["review_date"], sort=True).agg(["sum", "count"])
    n = len(daily)
    rng = np.random.default_rng(SEED)
    starts = rng.integers(n, size=(RESAMPLES, (n + BLOCK_DATES - 1) // BLOCK_DATES))
    blocks = (starts[:, :, None] + np.arange(BLOCK_DATES)) % n
    indices = blocks.reshape(RESAMPLES, -1)[:, :n]
    totals = daily["sum"].to_numpy()[indices].sum(axis=1)
    counts = daily["count"].to_numpy()[indices].sum(axis=1)
    return float(np.quantile(totals / counts, 0.05))


def compare_reserves(predictions: pd.DataFrame):
    """Select only after evaluating all dates. Keep both original forecasts for auditing."""
    paired = predictions.dropna(subset=["actual_per_10000", "historical_per_10000", "boosted_per_10000"])
    summary = pd.DataFrame([_summary(paired, method) for method in METHODS])
    historical, boosted = summary["pinball_loss_per_10000"]
    dates = int(summary.at[0, "evaluation_dates"])
    gain = historical - boosted
    reduction = gain / historical if historical > 0 else None
    lower = _lower_gain(paired) if dates >= MIN_EVALUATION_DATES else None
    selected = "historical"
    if lower is None:
        reason = "Too few distinct evaluation dates"
    elif reduction is None or reduction < MIN_REDUCTION:
        reason = "Insufficient reduction in 90th-percentile loss"
    elif lower <= 0:
        reason = "The lower bound on the improvement is not positive"
    else:
        selected = "boosted"
        reason = "Loss reduction and evidence thresholds both passed"
    decision = dict(selected_method=selected, reason=reason, evaluation_dates=dates,
                    gain_per_10000=gain, relative_loss_reduction=reduction,
                    lower_95_gain_per_10000=lower, min_evaluation_dates=MIN_EVALUATION_DATES,
                    min_relative_reduction=MIN_REDUCTION, block_dates=BLOCK_DATES,
                    resamples=RESAMPLES, seed=SEED)
    return summary, pd.DataFrame([decision])


def evaluate_reserves(frame: pd.DataFrame, min_train_dates: int = 4):
    columns = ("baseline_source", "historical_per_10000", "boosted_per_10000")
    folds, raw = backtest(frame, min_train_dates, predict_reserves, columns)
    predictions = reserve_errors(raw)
    summary, selection = compare_reserves(predictions)
    selection["min_train_dates"] = min_train_dates
    return folds, predictions, summary, selection


def run_reserve(root: Path, dataset: Path | None, min_train_dates: int) -> int:
    source = dataset if dataset is not None else find_dataset(root)
    print(f"Forecast dataset {source}", flush=True)
    folds, predictions, summary, selection = evaluate_reserves(load_dataset(source), min_train_dates)
    output = source.parent / "reserve"
    coverage = pd.DataFrame([
        dict(counts, **_summary(group.dropna(subset=["actual_per_10000"]), method))
        for counts, group in coverage_groups(predictions) for method in METHODS
    ])
    write_reports(output, folds=folds, predictions=predictions, summary=summary,
                  selection=selection, coverage=coverage)

    print(f"Matched outcomes {summary.at[0, 'evaluated_rows']:,} across "
          f"{summary.at[0, 'evaluation_dates']} distinct evaluation dates")
    if summary.at[0, "evaluated_rows"]:
        print("Method        Fell short    Mean shortfall    Mean unused    Loss per $10,000")
        for row in summary.itertuples():
            print(f"{row.method:12} {row.shortfall_rate:10.2%} {row.mean_shortfall_usd:17,.2f}"
                  f" {row.mean_unused_usd:14,.2f} {row.pinball_loss_per_10000:18,.2f}")
    print(f"Selected {selection.at[0, 'selected_method']}. {selection.at[0, 'reason']}.")
    print(f"Reserve reports saved under {output}")
    return 0
