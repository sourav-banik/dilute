"""Reusable portfolio with known purchase and sale solutions."""

import pandas as pd

from src.exposure import build_weight_matrix


def example_matrix():
    # Every fund has 100% invested. The other 11 companies stay below 10%.
    rows = []
    for ticker, target in [("HELD", 12), ("ZERO", 0), ("OVERLAP", 5), ("ATCAP", 10)]:
        if target:
            rows.append((ticker, "target", target))
        rows.extend((ticker, f"other{i}", (100 - target) / 11) for i in range(11))
    return build_weight_matrix(pd.DataFrame(rows, columns=["ticker", "company_id", "weight_pct"]))
