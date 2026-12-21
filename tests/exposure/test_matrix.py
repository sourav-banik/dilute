import unittest
from io import StringIO

import pandas as pd
from scipy.sparse import issparse

from src.exposure import build_weight_matrix, portfolio_exposure
from src.inputs import portfolio_balances


class ExposureTests(unittest.TestCase):
    def test_overlapping_company_in_two_funds(self):
        holdings = portfolio_balances(StringIO("ticker,value_usd\nBBB,4000\nAAA,6000\n"))
        matrix = build_weight_matrix(pd.DataFrame({
            "company_id": ["shared", "shared"], "ticker": ["AAA", "BBB"], "weight_pct": [10, 5],
        }))
        self.assertEqual(matrix.tickers, ("AAA", "BBB"))
        self.assertTrue(issparse(matrix.weights))
        self.assertEqual(matrix.weights.toarray().tolist(), [[0.10, 0.05]])
        result = portfolio_exposure(matrix, holdings)
        self.assertEqual(result.loc["shared", "exposure_usd"], 800)
        self.assertEqual(result.loc["shared", "weight"], 0.08)

    def test_share_classes_unknowns_and_uninvested_funds(self):
        matrix = build_weight_matrix(pd.DataFrame({
            "ticker": ["AAA", "AAA", "AAA", "BBB", "CCC"],
            "company_id": ["X", "X", "unknown1", "unknown2", "X"],
            "company_name": ["Company", "Company", "Same name", "Same name", "Company"],
            "is_uncertain": [False, False, True, True, False],
            "weight_pct": [2, 3, 1, 2, 100],
        }))
        result = portfolio_exposure(matrix, {"AAA": 6000, "BBB": 4000})
        self.assertEqual(matrix.weights.shape, (3, 3))
        self.assertEqual(result.loc["X", "exposure_usd"], 300)
        self.assertEqual(result.loc["unknown1", "exposure_usd"], 60)
        self.assertEqual(result.loc["unknown2", "exposure_usd"], 80)
        self.assertTrue(result.loc["unknown2", "is_uncertain"])
        self.assertAlmostEqual(result["weight"].sum(), 0.044)

    def test_invalid_weights_and_unmeasured_holdings(self):
        positions = pd.DataFrame({"company_id": ["X"], "ticker": ["AAA"], "weight_pct": [50]})
        matrix = build_weight_matrix(positions)
        for value in (-1, None, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "weight_pct"):
                build_weight_matrix(positions.assign(weight_pct=value))
        for balances in ({"AAA": -1}, {"AAA": float("nan")}, {"AAA": 0}, {}):
            with self.subTest(balances=balances), self.assertRaises(ValueError):
                portfolio_exposure(matrix, balances)
        with self.assertRaisesRegex(ValueError, "BBB"):
            portfolio_exposure(matrix, {"AAA": 6000, "BBB": 4000})
