import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from src.cli import main
from src.exposure import build_weight_matrix
from src.optimization import minimize_concentration, minimize_sales, optimize_purchases
from tests import present
from tests.data.company_fixture import CompanyFixture
from tests.optimization.fixtures import example_matrix


class PurchaseTests(unittest.TestCase):
    def setUp(self):
        self.matrix = example_matrix()
        self.holdings = {"HELD": Decimal("10000.00")}

    def test_minimum_cash_and_final_company_weights(self):
        plan = optimize_purchases(self.matrix, self.holdings, ["ZERO", "OVERLAP"], Decimal("0.10"))
        self.assertTrue(plan.feasible)
        self.assertEqual(plan.purchases_usd, {"ZERO": 2000})
        self.assertEqual(plan.required_cash_usd, 2000)
        self.assertAlmostEqual(present(plan.required_cash_fraction), 0.20)
        self.assertAlmostEqual(plan.before.loc["target", "weight"], 0.12)
        after = present(plan.after)
        self.assertAlmostEqual(after.loc["target", "exposure_usd"], 1200)
        self.assertAlmostEqual(after.loc["target", "weight"], 0.10)
        self.assertLessEqual(after["weight"].max(), 0.10)
        self.assertEqual(self.holdings, {"HELD": Decimal("10000.00")})

    def test_only_allowed_funds_can_receive_purchases(self):
        plan = optimize_purchases(self.matrix, self.holdings, ["OVERLAP", "OVERLAP"], 0.10)
        self.assertEqual(plan.purchases_usd, {"OVERLAP": 4000})
        self.assertAlmostEqual(present(plan.after).loc["target", "exposure_usd"], 1400)

    def test_new_companies_can_force_a_split(self):
        matrix = build_weight_matrix(pd.DataFrame({
            "ticker": ["HELD", "A", "B"], "company_id": ["original", "new1", "new2"],
            "weight_pct": [12, 100, 100],
        }))
        self.assertFalse(optimize_purchases(matrix, self.holdings, ["A"], 0.10).feasible)
        plan = optimize_purchases(matrix, self.holdings, ["B", "A"], 0.10)
        self.assertAlmostEqual(present(plan.required_cash_usd), 2000)
        self.assertEqual(set(plan.purchases_usd), {"A", "B"})
        self.assertLessEqual(present(plan.after)["weight"].max(), 0.10 + 1e-10)

    def test_zero_is_distinct_from_infeasibility(self):
        for menu in ([], ["ATCAP"], ["HELD"]):
            with self.subTest(menu=menu):
                zero = optimize_purchases(self.matrix, self.holdings, menu, 0.12)
                self.assertEqual(zero.required_cash_usd, 0)
                self.assertEqual(zero.purchases_usd, {})
                pd.testing.assert_frame_equal(zero.before, present(zero.after))
                impossible = optimize_purchases(self.matrix, self.holdings, menu, 0.10)
                self.assertFalse(impossible.feasible)
                self.assertIsNone(impossible.required_cash_usd)
                self.assertIsNone(impossible.after)

    def test_invalid_inputs_and_solver_errors(self):
        for cap in (0, -1, 1.01, float("nan")):
            with self.subTest(cap=cap), self.assertRaisesRegex(ValueError, "Company cap"):
                optimize_purchases(self.matrix, self.holdings, ["ZERO"], cap)
        with self.assertRaisesRegex(ValueError, "UNKNOWN"):
            optimize_purchases(self.matrix, self.holdings, ["UNKNOWN"], 0.10)
        with self.assertRaisesRegex(ValueError, "negative"):
            optimize_purchases(self.matrix, {"HELD": -100}, ["ZERO"], 0.10)
        failure = SimpleNamespace(status=4, success=False, message="Solver error")
        with patch("src.optimization.optimizer.linprog", return_value=failure), self.assertRaisesRegex(RuntimeError, "Solver error"):
            optimize_purchases(self.matrix, self.holdings, ["ZERO"], 0.10)

    def test_cli_compares_budget_without_limiting_minimum(self):
        with patch("src.data.nport.open_history"), patch("src.exposure.load_weight_matrix", return_value=self.matrix) as load, \
                patch("pathlib.Path.open", return_value=StringIO("ticker,value_usd\nHELD,10000\n")), \
                redirect_stdout(StringIO()) as output:
            main(["optimize", "--portfolio", "portfolio.csv", "--analysis-date", "2025-03-31",
                  "--eligible-tickers", "ZERO", "--company-cap", "0.10", "--cash-budget", "1500"])
        self.assertEqual(load.call_args.args[2], {"HELD", "ZERO"})
        self.assertIn("Minimum new cash: $2,000.00", output.getvalue())
        self.assertIn("ZERO  $2,000.00", output.getvalue())
        self.assertIn("Budget shortfall: $500.00", output.getvalue())
        self.assertIn("Cash ceiling: $0.00", output.getvalue())
        self.assertIn("Minimum sales to meet the cap: $1,666.67", output.getvalue())
        self.assertIn("Minimum sales to meet the cap: $416.67", output.getvalue())


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.matrix = example_matrix()
        self.balances = {"HELD": Decimal("10000")}

    def test_more_cash_never_increases_minimum_sales(self):
        previous = float("inf")
        for budget in (0, 100, 500, 1000, 1500, 1999.99, 2000, 2500, 10000):
            with self.subTest(budget=budget):
                plan = minimize_sales(self.matrix, self.balances, ["ZERO", "OVERLAP"], 0.10, budget)
                self.assertTrue(plan.feasible)
                sales = present(plan.total_sales_usd)
                cash = present(plan.cash_used_usd)
                self.assertLessEqual(sales, previous + 1e-8)
                previous = sales
                self.assertAlmostEqual(sales, max(0, (200 - 0.1 * budget) / 0.12))
                self.assertAlmostEqual(cash, min(budget, 2000))
                self.assertLessEqual(present(plan.max_weight), 0.10 + 1e-10)
                self.assertLessEqual(set(plan.sales_usd), {"HELD"})
                self.assertLessEqual(set(plan.purchases_usd), {"ZERO", "OVERLAP"})
                self.assertAlmostEqual(sum(plan.purchases_usd.values()), cash + sales)
                self.assertAlmostEqual(present(plan.after)["exposure_usd"].sum(), 10000 + cash)

    def test_concentration_can_stop_before_the_ceiling(self):
        # At $4,400 the target and the 11 other companies tie at 1/12.
        for budget in (0, 500, 2000, 4400, 10000):
            with self.subTest(budget=budget):
                plan = minimize_concentration(self.matrix, self.balances, ["ZERO"], budget)
                self.assertEqual(plan.sales_usd, {})
                self.assertLessEqual(present(plan.cash_used_usd), budget)
                self.assertAlmostEqual(present(plan.cash_used_usd), min(budget, 4400))
                self.assertAlmostEqual(present(plan.max_weight), 1200 / (10000 + min(budget, 4400)))

    def test_sale_can_be_required_when_no_finite_buy_only_plan_exists(self):
        # ATCAP always contributes 10% to the target. The only way to reach
        # exactly 10% is to sell the entire original ETF position.
        plan = minimize_sales(self.matrix, self.balances, ["ATCAP"], 0.10, 1500)
        self.assertAlmostEqual(present(plan.cash_used_usd), 0)
        self.assertAlmostEqual(plan.sales_usd["HELD"], 10000)
        self.assertAlmostEqual(plan.purchases_usd["ATCAP"], 10000)
        self.assertAlmostEqual(present(plan.max_weight), 0.10)

    def test_zero_cash_reinvests_only_sales_from_existing_positions(self):
        matrix = build_weight_matrix(pd.DataFrame({
            "ticker": ["A", "B"], "company_id": ["first", "second"], "weight_pct": [100, 100],
        }))
        holdings = {"A": 8000, "B": 2000}
        plan = minimize_sales(matrix, holdings, ["A", "B"], 0.50)
        self.assertEqual(plan.cash_used_usd, 0)
        self.assertEqual(plan.sales_usd, {"A": 3000})
        self.assertEqual(plan.purchases_usd, {"B": 3000})
        self.assertAlmostEqual(present(plan.max_weight), 0.50)
        impossible = minimize_sales(matrix, holdings, ["A", "B"], 0.49, 10000)
        self.assertFalse(impossible.feasible)
        self.assertIsNone(impossible.total_sales_usd)
        self.assertIsNone(impossible.after)

    def test_zero_is_optional_and_unusable_cash_can_stay_unspent(self):
        balances = {"ZERO": 10000}
        plan = minimize_concentration(self.matrix, balances, ["ZERO"], 2000)
        self.assertAlmostEqual(present(plan.cash_used_usd), 0)
        already_met = minimize_sales(self.matrix, balances, ["HELD"], 0.10, 5000)
        self.assertEqual(already_met.total_sales_usd, 0)
        self.assertEqual(already_met.cash_used_usd, 0)
        self.assertFalse(minimize_sales(self.matrix, self.balances, [], 0.10).feasible)
        unchanged = minimize_concentration(self.matrix, self.balances, [], 500)
        self.assertAlmostEqual(present(unchanged.max_weight), 0.12)

    def test_invalid_cash_ceiling(self):
        for budget in (-1, float("inf"), float("nan")):
            with self.subTest(budget=budget):
                with self.assertRaisesRegex(ValueError, "Cash budget"):
                    minimize_concentration(self.matrix, self.balances, ["ZERO"], budget)
                with self.assertRaisesRegex(ValueError, "Cash budget"):
                    minimize_sales(self.matrix, self.balances, ["ZERO"], 0.1, budget)

    def test_small_purchase_fund_stake_is_included_at_the_budget_ceiling(self):
        matrix = build_weight_matrix(pd.DataFrame({
            "ticker": ["HELD", "BUY"], "company_id": ["target", "target"], "weight_pct": [12, 9e-8],
        }))
        plan = minimize_concentration(matrix, self.balances, ["BUY"], 2000)
        self.assertAlmostEqual(present(plan.cash_used_usd), 2000)
        self.assertAlmostEqual(present(plan.max_weight), (1200 + 2000 * 9e-10) / 12000, places=13)


class OptimizationFilingTests(CompanyFixture):
    def test_buy_only_cli_uses_dated_weights_for_unheld_etf(self):
        self.add_purchase_fund()
        portfolio = StringIO("ticker,value_usd\nAAA,10000\n")
        with patch("src.data.nport.open_history", return_value=self.db.cursor()), \
                patch("pathlib.Path.open", return_value=portfolio), redirect_stdout(StringIO()) as output:
            main(["optimize", "--portfolio", "portfolio.csv", "--analysis-date", "2019-12-31",
                  "--eligible-tickers", "BBB", "--company-cap", "0.10", "--cash-budget", "0"])
        self.assertIn("Minimum new cash: $2,000.00", output.getvalue())
        self.assertIn("BBB  $2,000.00", output.getvalue())
        self.assertIn("12.0000% before, 10.0000% after", output.getvalue())
        self.assertEqual(output.getvalue().count("Cash ceiling:"), 1)
        self.assertIn("Sell AAA  $1,666.67", output.getvalue())
        self.assertIn("Buy BBB  $1,666.67", output.getvalue())
