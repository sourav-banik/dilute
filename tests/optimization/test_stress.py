import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pandas as pd

from src.cli import main
from src.exposure import build_weight_matrix
from src.optimization import compare_rallies, optimize_purchases, pre_rally_limit, simulate_rally
from tests import present
from tests.optimization.fixtures import example_matrix


def matrix_from(rows):
    return build_weight_matrix(pd.DataFrame(rows, columns=["ticker", "company_id", "weight_pct"]))


class RallyTests(unittest.TestCase):
    def test_limit_and_slightly_larger_weight(self):
        limit = pre_rally_limit(Decimal("0.10"))
        self.assertAlmostEqual(limit, 0.0847457627118644)
        matrix = matrix_from([("EXACT", "stock", 100 * limit), ("ABOVE", "stock", 8.475)])
        exact = simulate_rally(matrix, {"EXACT": 10000}, "stock")
        above = simulate_rally(matrix, {"ABOVE": 10000}, "stock")
        self.assertAlmostEqual(exact.max_weight, 0.10)
        self.assertGreater(above.max_weight, 0.10)

    def test_reprice_overlapping_funds_with_unmeasured_assets(self):
        matrix = matrix_from([("A", "stock", 10), ("B", "stock", 5),
                              ("A", "other", 20), ("B", "other", 10)])
        balances = {"B": 4000, "A": 6000}
        result = simulate_rally(matrix, balances, "stock")
        self.assertEqual(result.fund_values_usd.to_dict(), {"A": 6120, "B": 4040})
        self.assertAlmostEqual(result.companies.at["stock", "weight"], 960 / 10160)
        self.assertAlmostEqual(result.companies.at["other", "weight"], 1600 / 10160)
        other = simulate_rally(matrix, balances, "other")
        self.assertAlmostEqual(other.companies.at["stock", "exposure_usd"], 800)
        self.assertAlmostEqual(other.fund_values_usd.sum(), 10320)

    def test_cash_difference_and_independent_checks(self):
        result = compare_rallies(example_matrix(), {"HELD": Decimal("10000")},
                                 iter(["ZERO"]), Decimal("0.10"), top_n=1)
        self.assertEqual(list(result.starting_rallies), ["target"])
        self.assertAlmostEqual(present(result.current.required_cash_usd), 2000)
        self.assertAlmostEqual(present(result.robust.required_cash_usd), 4160)
        self.assertAlmostEqual(present(result.extra_cash_usd), 2160)
        self.assertAlmostEqual(result.current_rallies["target"].max_weight, 1440 / 12240)
        self.assertAlmostEqual(present(result.robust.after).at["target", "weight"], result.pre_rally_cap)
        rally = result.robust_rallies["target"]
        self.assertAlmostEqual(rally.fund_values_usd["ZERO"], 4160)
        self.assertAlmostEqual(rally.fund_values_usd.sum(), 14400)
        self.assertAlmostEqual(rally.max_weight, 0.10)

    def test_same_allocation_protects_both_targets(self):
        matrix = matrix_from([("HELD", "a", 10), ("HELD", "b", 10),
                              ("A", "a", 12), ("B", "b", 12), ("A", "new", 15)])
        result = compare_rallies(matrix, {"HELD": 10000}, ["A", "B"], 0.10)
        self.assertEqual(result.current.required_cash_usd, 0)
        self.assertEqual(set(result.robust_rallies), {"a", "b"})
        # Both holdings bind, so the minimum divides cash equally between A and B.
        cash = (2000 - 20000 * result.pre_rally_cap) / (2 * result.pre_rally_cap - 0.12)
        for ticker in ["A", "B"]:
            self.assertAlmostEqual(result.robust.purchases_usd[ticker], cash / 2)
        for key, rally in result.robust_rallies.items():
            self.assertAlmostEqual(rally.companies.at[key, "weight"], 0.10)
            self.assertAlmostEqual(rally.max_weight, 0.10)

    def test_new_companies_still_face_the_original_cap(self):
        matrix = matrix_from([("HELD", "a", 12), ("BUY", "new", 32)])
        result = compare_rallies(matrix, {"HELD": 10000}, ["BUY"], 0.10)
        self.assertEqual(list(result.robust_rallies), ["a"])
        new_weight = present(result.robust.after).at["new", "weight"]
        self.assertGreater(new_weight, result.pre_rally_cap)
        self.assertLess(new_weight, 0.10)
        blocked = matrix_from([("HELD", "a", 12), ("BUY", "new", 35)])
        self.assertFalse(compare_rallies(blocked, {"HELD": 10000}, ["BUY"], 0.10).robust.feasible)

    def test_infeasible_plans_are_distinct_from_zero_cash(self):
        for ticker, current_cash in [("ATCAP", 0), ("HELD", None)]:
            result = compare_rallies(example_matrix(), {ticker: 10000}, ["ATCAP"], 0.10)
            self.assertEqual(result.current.required_cash_usd, current_cash)
            self.assertFalse(result.robust.feasible)
            self.assertEqual(result.robust_rallies, {})
            self.assertIsNone(result.extra_cash_usd)
            self.assertEqual(len(result.starting_rallies), 5)

    def test_company_caps_align_by_id(self):
        matrix = example_matrix()
        caps = pd.Series(0.10, index=matrix.companies.index[::-1])
        caps.at["target"] = pre_rally_limit(0.10)
        plan = optimize_purchases(matrix, {"HELD": 10000}, ["ZERO"], caps)
        self.assertAlmostEqual(present(plan.required_cash_usd), 4160)
        with self.assertRaisesRegex(ValueError, "Company cap"):
            optimize_purchases(matrix, {"HELD": 10000}, ["ZERO"], caps.drop("target"))

    def test_tiny_purchase_fund_exposure_at_a_binding_cap(self):
        matrix = matrix_from([("HELD", "stock", 12), ("BUY", "stock", 9e-8)])
        result = compare_rallies(matrix, {"HELD": 10000}, ["BUY"], 0.10)
        limit = result.pre_rally_cap
        required = (1200 - 10000 * limit) / (limit - 9e-10)
        self.assertAlmostEqual(present(result.robust.required_cash_usd), required)
        self.assertAlmostEqual(result.robust_rallies["stock"].max_weight, 0.10, places=12)

    def test_invalid_inputs(self):
        with self.assertRaisesRegex(ValueError, "positive integer"):
            compare_rallies(example_matrix(), {"HELD": 10000}, ["ZERO"], 0.10, top_n=0)
        with self.assertRaisesRegex(ValueError, "Unknown company"):
            simulate_rally(example_matrix(), {"HELD": 10000}, "missing")
        with self.assertRaisesRegex(ValueError, "Company cap"):
            pre_rally_limit(float("nan"))

    def test_cli_compares_both_plans_with_budget(self):
        with patch("src.data.nport.open_history"), patch("src.exposure.load_weight_matrix", return_value=example_matrix()), \
                patch("pathlib.Path.open", return_value=StringIO("ticker,value_usd\nHELD,10000\n")), \
                redirect_stdout(StringIO()) as output:
            main(["stress", "--portfolio", "portfolio.csv", "--analysis-date", "2025-03-31",
                  "--eligible-tickers", "ZERO", "--company-cap", "0.10", "--top-companies", "1",
                  "--cash-budget", "3000"])
        for phrase in ("8.474576%", "$2,160.00", "Budget shortfall: $1,160.00",
                       "Current | 11.7647% | 11.7647% | Breach", "All rallies | 10.0000% | 10.0000% | Pass",
                       "HELD $10,240.00", "ZERO $4,160.00"):
            self.assertIn(phrase, output.getvalue())
