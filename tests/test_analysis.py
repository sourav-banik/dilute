"""One-call portfolio analysis, including optional forecast failure isolation."""

import unittest
from contextlib import redirect_stdout
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

from src.analysis import CashForecast, analyze_portfolio, downside_table
from src.cli import main
from src.exposure import build_weight_matrix
from tests import present
from tests.data.company_fixture import LEI, CompanyFixture
from tests.optimization.fixtures import example_matrix


class PortfolioAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.settings: dict = dict(
            analysis_date="2025-03-31", eligible_tickers=["zero", "ZERO"],
            company_cap=0.1, cash_budget=1500, data_dir=Path("local"),
        )
        self.portfolio: dict = {"held": 6000, " HELD ": Decimal("4000"), "UNUSED": 0}
        self.history = self.enterContext(patch("src.data.nport.open_history"))
        self.load = self.enterContext(patch("src.exposure.load_weight_matrix", return_value=example_matrix()))

    def test_one_call_without_forecast_uses_one_snapshot(self):
        with redirect_stdout(StringIO()) as output:
            result = analyze_portfolio(self.portfolio, **self.settings)
        self.assertEqual(output.getvalue(), "")
        self.history.assert_called_once_with(Path("local"))
        self.load.assert_called_once_with(self.history.return_value.__enter__.return_value,
                                          date(2025, 3, 31), {"HELD", "ZERO"})
        self.assertEqual(result.portfolio_value_usd, 10000)
        self.assertEqual(result.eligible_tickers, ("ZERO",))
        self.assertEqual(result.exposures.index[0], "target")
        self.assertAlmostEqual(result.exposures.at["target", "exposure_usd"], 1200)
        self.assertAlmostEqual(result.exposures.at["target", "weight"], 0.12)
        self.assertEqual(result.minimum_purchases.purchases_usd, {"ZERO": 2000})
        self.assertEqual(result.status, "insufficient_cash")
        self.assertAlmostEqual(present(result.shortfall_usd), 500)
        self.assertTrue(any("$500.00" in warning for warning in result.warnings))
        self.assertIsNone(result.forecast)
        baseline, budget = result.budget_alternatives
        self.assertEqual((baseline.cash_ceiling_usd, budget.cash_ceiling_usd), (0, 1500))
        self.assertAlmostEqual(present(baseline.minimum_concentration.max_weight), 0.12)
        self.assertAlmostEqual(present(budget.minimum_concentration.max_weight), 1200 / 11500)
        self.assertAlmostEqual(present(baseline.minimum_sales.total_sales_usd), 10000 / 6)
        self.assertAlmostEqual(budget.minimum_sales.sales_usd["HELD"], 5000 / 12)
        self.assertAlmostEqual(budget.minimum_sales.purchases_usd["ZERO"], 1500 + 5000 / 12)
        self.assertLessEqual(present(budget.minimum_sales.max_weight), 0.1 + 1e-10)

    def test_declines_use_company_dollars_and_exclude_reinvested_sales_from_nav(self):
        result = analyze_portfolio(self.portfolio, **self.settings, include_scenarios=True)
        loss = downside_table(result, "target")
        self.assertEqual(loss.iloc[0].loss_usd, 240)
        self.assertEqual(loss.iloc[1].loss_usd, 240)
        self.assertFalse(loss.iloc[0].within_cap)
        self.assertTrue(loss.iloc[1].within_cap)
        sales = loss[loss.plan == "Minimum sales"]
        self.assertEqual(len(sales), 5)
        self.assertAlmostEqual(sales.iloc[-1].after_usd, 1150)
        self.assertAlmostEqual(sales.iloc[-1].loss_usd, 230)
        self.assertAlmostEqual(sales.iloc[-1].value_after_decline_usd, 11270)
        self.assertAlmostEqual(sales.iloc[0].value_after_decline_usd, 9800)
        impossible = analyze_portfolio(self.portfolio, analysis_date="2025-03-31",
                                       eligible_tickers=["HELD"], company_cap=0.10)
        self.assertTrue(pd.isna(downside_table(impossible, "target").iloc[1].loss_usd))

    def test_forecast_is_optional_and_zero_is_a_valid_estimate(self):
        def provide(current):
            self.assertEqual(current.minimum_purchases.required_cash_usd, 2000)
            return CashForecast(0, positive_probability=0.25, reserve_usd=425)

        result = analyze_portfolio(self.portfolio, **self.settings, forecast_provider=provide)
        forecast = present(result.forecast)
        self.assertEqual(forecast.top_up_usd, 0)
        self.assertEqual(forecast.reserve_usd, 425)
        self.assertEqual(result.status, "insufficient_cash")

    def test_missing_invalid_or_failed_forecast_preserves_current_analysis(self):
        def failed(current):
            current.holdings.clear()
            current.minimum_purchases.purchases_usd.clear()
            current.exposures.loc["target", "weight"] = 0
            raise FileNotFoundError("No fitted model")

        for provider in (failed, lambda _: None, lambda _: CashForecast(float("nan"))):
            with self.subTest(provider=provider):
                result = analyze_portfolio(self.portfolio, **self.settings, forecast_provider=provider)
                self.assertIsNone(result.forecast)
                self.assertIn("forecast", result.warnings[-1].lower())
                self.assertEqual(result.portfolio_value_usd, 10000)
                self.assertEqual(result.minimum_purchases.purchases_usd, {"ZERO": 2000})
                self.assertAlmostEqual(result.exposures.at["target", "weight"], 0.12)
                self.assertTrue(present(result.minimum_sales).feasible)

    def test_zero_budget_and_infeasible_purchases_can_still_have_sales(self):
        result = analyze_portfolio({"HELD": 10000}, analysis_date=date(2025, 3, 31),
                                   eligible_tickers="ATCAP", company_cap="0.10")
        self.assertEqual(result.status, "impossible_limit")
        self.assertIsNone(result.minimum_purchases.required_cash_usd)
        self.assertIsNone(result.shortfall_usd)
        self.assertEqual(len(result.budget_alternatives), 1)
        self.assertAlmostEqual(present(result.budget_alternatives[0].minimum_sales.total_sales_usd), 10000)
        self.assertTrue(any("No finite" in warning for warning in result.warnings))

    def test_uncertainty_and_unheld_companies(self):
        self.load.return_value = build_weight_matrix(pd.DataFrame({
            "ticker": ["HELD", "ZERO"], "company_id": ["existing", "purchase_only"],
            "weight_pct": [7, 8], "is_uncertain": [True, False],
        }))
        result = analyze_portfolio(StringIO("ticker,value_usd\nheld,10000\n"), **self.settings)
        self.assertEqual(result.status, "feasible")
        self.assertEqual(result.exposures.index.tolist(), ["existing"])
        self.assertIn("purchase_only", result.minimum_purchases.before.index)
        self.assertEqual(result.minimum_purchases.required_cash_usd, 0)
        self.assertTrue(any("Uncertain" in warning for warning in result.warnings))

    def test_invalid_inputs_and_missing_holdings_are_not_forecast_failures(self):
        provider = Mock()
        for portfolio, change in (({"HELD": -1}, {}), ({}, {}), (self.portfolio, {"company_cap": 0}),
                                  (self.portfolio, {"cash_budget": -1}), (self.portfolio, {"analysis_date": "bad"})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                settings: dict = self.settings | change
                analyze_portfolio(portfolio, **settings, forecast_provider=provider)
        self.history.assert_not_called()
        self.load.side_effect = ValueError("No eligible filing")
        with self.assertRaisesRegex(ValueError, "No eligible filing"):
            analyze_portfolio(self.portfolio, **self.settings, forecast_provider=provider)
        provider.assert_not_called()


class AnalysisFilingTests(CompanyFixture):
    def test_complete_analysis_with_dated_filings_and_no_forecast_files(self):
        self.add_purchase_fund()
        with patch("src.data.nport.open_history", return_value=self.db.cursor()):
            result = analyze_portfolio({"AAA": 10000}, analysis_date="2019-12-31",
                                       eligible_tickers=["BBB"], company_cap=0.10, cash_budget=2000)
        self.assertIsNone(result.forecast)
        self.assertEqual(result.status, "feasible")
        self.assertEqual(result.exposures.at[f"LEI:{LEI}", "exposure_usd"], 1200)
        self.assertAlmostEqual(present(result.minimum_purchases.required_cash_usd), 2000)
        self.assertEqual(present(result.minimum_sales).total_sales_usd, 0)
        self.assertAlmostEqual(present(result.budget_alternatives[0].minimum_sales.total_sales_usd), 10000 / 6)

    def test_cli_prints_exposures_and_plans_from_one_call(self):
        self.add_purchase_fund()
        with patch("src.data.nport.open_history", return_value=self.db.cursor()) as opened, \
                patch("pathlib.Path.open", return_value=StringIO("ticker,value_usd\nAAA,10000\n")), \
                redirect_stdout(StringIO()) as output:
            code = main(["analyze", "--portfolio", "portfolio.csv", "--analysis-date", "2019-12-31",
                         "--eligible-tickers", "BBB", "--company-cap", "0.10", "--cash-budget", "1500"])
        self.assertEqual(code, 0)
        opened.assert_called_once()
        self.assertIn(f"LEI:{LEI}", output.getvalue())
        self.assertIn("Minimum new cash: $2,000.00", output.getvalue())
        self.assertIn("Minimum sales to meet the cap: $416.67", output.getvalue())
        self.assertIn("Warning:", output.getvalue())
