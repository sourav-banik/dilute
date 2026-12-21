"""Shared report helpers and a two-ETF quarterly study."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from src.data.common import quarter_end
from src.exposure import build_weight_matrix
from src.research.design import BASELINE, Quarter

HELD, BUY = BASELINE["IVV"], BASELINE["IJH"]
START, Q1, Q2, Q3 = map(quarter_end, ("2019Q4", "2020Q1", "2020Q2", "2020Q3"))


def snapshot(period, name="IVV"):
    return Quarter(period, quarter_end(period).isoformat(), {HELD: name, BUY: "IJH"})


def matrix(weight, name="IVV"):
    return build_weight_matrix(pd.DataFrame({
        "ticker": [name, "IJH"], "company_id": ["X", "Y"], "weight_pct": [weight, 4],
    }))


def study_root(test):
    return Path(test.enterContext(TemporaryDirectory()))


def read_report(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))
