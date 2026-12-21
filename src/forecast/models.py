"""Historical baselines and fixed model specifications for one prediction date."""

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

UNIT = 10_000
# Explicit allowlist. Outcome dates, statuses and eligibility flags never enter a model.
NUMERIC = ("company_cap", "before_weight", "current_weight", "fund_count", "overlap",
           "latest_return_fraction", "previous_return_fraction")
DOLLARS = ("prior_contribution_usd", "prior_contributions_usd", "current_required_usd",
           "contribution_usd", "remaining_cash_usd")
CATEGORIES = ("menu", "current_status")
PATH = ("portfolio_id", "menu", "company_cap")


def _features(frame):
    x = frame.loc[:, [*NUMERIC, *DOLLARS, *CATEGORIES]].copy()
    x[list(DOLLARS)] = x[list(DOLLARS)].div(frame["invested_usd"], axis=0) * UNIT
    return x


def historical_baselines(train, test, *, quantile: float | None = None):
    """Prefer the path's own history, then the same menu and cap, then the full training fold."""
    result = pd.DataFrame(index=test.index)
    if quantile is None:
        result["median_per_10000"] = train["actual_per_10000"].median()
        result["historical_probability"] = train["positive"].mean()
    else:
        result["historical_per_10000"] = train["actual_per_10000"].quantile(quantile)
    result["baseline_source"] = "all"
    for keys, name in ((["menu", "company_cap"], "menu_cap"), (list(PATH), "portfolio")):
        groups = train.groupby(keys)
        if quantile is None:
            grouped = groups.agg(median_per_10000=("actual_per_10000", "median"),
                                 historical_probability=("positive", "mean"))
        else:
            grouped = groups["actual_per_10000"].quantile(quantile).to_frame("historical_per_10000")
        estimates = test[keys].join(grouped, on=keys)[grouped.columns]
        result.update(estimates)
        result.loc[estimates.notna().all(axis=1), "baseline_source"] = name
    return result


def model_inputs(train: pd.DataFrame, test: pd.DataFrame):
    """Fit all transformations on earlier reviews only."""
    numeric = make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                            StandardScaler())
    transform = ColumnTransformer([
        ("numeric", numeric, [*NUMERIC, *DOLLARS]),
        ("category", OneHotEncoder(handle_unknown="ignore"), list(CATEGORIES)),
    ])
    return transform.fit_transform(_features(train)), transform.transform(_features(test))


def predict(train: pd.DataFrame, test: pd.DataFrame) -> pd.DataFrame:
    """Predict the whole held-out date."""
    result = historical_baselines(train, test)
    x_train, x_test = model_inputs(train, test)
    ridge = Ridge(alpha=1.0).fit(x_train, train["actual_per_10000"])
    result["ridge_per_10000"] = np.maximum(ridge.predict(x_test), 0.0)

    # One-class history supports a rate, but cannot identify a logistic model.
    result["logistic_probability"] = np.nan
    if train["positive"].nunique() == 2:
        model = LogisticRegression(max_iter=1000).fit(x_train, train["positive"])
        result["logistic_probability"] = model.predict_proba(x_test)[:, 1]
    for name in ("median", "ridge"):
        result[f"{name}_usd"] = result[f"{name}_per_10000"] * test["invested_usd"] / UNIT
    return result
