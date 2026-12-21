"""Exercise the Streamlit inputs and compare the rendered plans to the Python API."""

from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.analysis import analyze_portfolio
from tests.data.company_fixture import CompanyFixture

APP = Path(__file__).resolve().parents[1] / "app.py"
PORTFOLIO = "ticker,value_usd\nAAA,3000\naaa,7000\n"
DAY = date(2019, 12, 31)


def chart_and_csv(app, buttons, name):
    widget = app.echarts_chart(key=f"chart_{name}")
    frame = widget.datasets[widget.spec["dataset"]["source"]["name"]]
    content = next(call.kwargs["data"] for call in buttons.call_args_list
                   if call.kwargs["key"] == f"download_{name}")
    return frame, pd.read_csv(BytesIO(content))


def navigate(app, name):
    app.switch_page(f"src/app_pages/{name}.py").run()
    if app.exception:
        raise AssertionError(app.exception[0].message)
    return app


class AppTests(CompanyFixture):
    def setUp(self):
        super().setUp()
        self.add_purchase_fund()
        self.opened = self.enterContext(patch("src.data.nport.open_history",
                                              side_effect=lambda root: self.db.cursor()))
        # No local research reports are needed for manual ticker entry.
        self.enterContext(patch("src.data.common.DEFAULT_DATA_DIR", Path("missing-reports")))
        self.app = AppTest.from_file(str(APP), default_timeout=15).run()
        self.assertFalse(self.app.exception)

    def submit(self, portfolio=PORTFOLIO, cap=10.0, budget=1500.0, ticker="BBB"):
        app = self.app
        app.file_uploader[0].upload("portfolio.csv", portfolio.encode("utf-8-sig"))
        app.date_input[0].set_value(DAY)
        app.multiselect[0].set_value([ticker])
        app.number_input(key="company_cap").set_value(cap)
        app.number_input(key="cash_budget").set_value(budget)
        app.button(key="analyze").click().run()
        self.assertFalse(app.exception)
        return app

    def test_example_loads_settings_and_uses_the_upload_validator(self):
        app = self.app
        app.selectbox(key="holdings_source").select("Budget shortfall").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.date_input(key="analysis_date").value, date(2025, 3, 31))
        self.assertEqual(app.multiselect(key="eligible_tickers").value, ["SCHM", "SPMD"])
        self.assertEqual(app.number_input(key="company_cap").value, 6)
        self.assertEqual(app.number_input(key="cash_budget").value, 2000)
        app.selectbox(key="holdings_source").select("Negative holding").run()
        app.button(key="analyze").click().run()
        self.assertIn("value_usd cannot be negative", app.error[0].value)
        self.opened.assert_not_called()
        app.selectbox(key="holdings_source").select("Upload CSV").run()
        self.assertEqual(len(app.file_uploader), 1)

    def test_cash_trades_and_exposures_match_one_direct_call(self):
        app = self.submit()
        self.assertFalse(app.error)
        self.opened.assert_called_once()
        result = analyze_portfolio(StringIO(PORTFOLIO), analysis_date=DAY, eligible_tickers=["BBB"],
                                   company_cap="0.10", cash_budget=1500)
        minimum = result.minimum_purchases
        self.assertEqual(app.metric[0].value, f"${minimum.required_cash_usd:,.2f}")
        self.assertEqual(app.metric[1].value, "$10,000.00")
        self.assertEqual([alert.value for alert in app.warning], list(result.warnings))
        exposures = next(item.value for item in app.dataframe if "exposure_usd" in item.value)
        pd.testing.assert_frame_equal(exposures, result.exposures.reset_index(), check_dtype=False)
        navigate(app, "trades")
        baseline, budget = result.budget_alternatives
        plans = [minimum, budget.minimum_sales, baseline.minimum_sales, budget.minimum_concentration]
        trades = [item.value for item in app.dataframe if "Action" in item.value]
        for rows, plan in zip(trades, plans, strict=True):
            for side, trades in [("Sell", getattr(plan, "sales_usd", {})), ("Buy", plan.purchases_usd)]:
                displayed = rows[rows["Action"] == side].set_index("ETF")["Amount"].to_dict()
                self.assertEqual(displayed, trades)
        navigate(app, "overview")
        app.number_input(key="cash_budget").set_value(0.0).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.metric)
        self.assertFalse(app.dataframe)
        navigate(app, "stress")
        self.assertFalse(app.echarts_chart)
        self.assertTrue(any("Analyze a portfolio" in item.value for item in app.info))

    def test_zero_cash_and_infeasible_are_distinct(self):
        app = self.submit(cap=12.5, budget=0.0)
        self.assertEqual(app.metric[0].value, "$0.00")
        self.assertTrue(app.success)
        app.number_input(key="company_cap").set_value(7.5)
        app.button(key="analyze").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[0].value, "Infeasible")
        self.assertTrue(any("No finite" in item.value for item in app.warning))
        self.assertFalse(any("Action" in item.value for item in app.dataframe))
        self.assertTrue(any("exposure_usd" in item.value for item in app.dataframe))

    def test_bad_upload_stops_before_reading_filings(self):
        app = self.submit(portfolio="ticker,value_usd\nAAA,-1\n")
        self.assertIn("cannot be negative", app.error[0].value)
        self.assertFalse(app.metric)
        self.opened.assert_not_called()

    def test_sales_and_rallies_use_the_same_filings_and_exported_rows(self):
        buttons = self.enterContext(patch("streamlit.download_button", wraps=st.download_button))
        app = self.submit()
        self.assertFalse(app.tabs)
        self.assertTrue(any("uploaded holdings" in item.value for item in app.info))
        files = next(item.value for item in app.dataframe if "accession" in item.value)
        self.assertEqual(set(files.holdings_date), {"2019-09-30"})
        self.assertEqual(set(files.public_release_date), {"2019-11-27"})
        self.assertEqual(set(files.analysis_date), {"2019-12-31"})
        navigate(app, "trades")
        curve, downloaded = chart_and_csv(app, buttons, "cash-sales")
        self.assertEqual(list(curve.cash_ceiling_usd), [0, 375, 750, 1125, 1500])
        self.assertTrue(curve.minimum_sales_usd.is_monotonic_decreasing)
        self.assertEqual(curve.minimum_sales_usd.iloc[-1], 416.67)
        pd.testing.assert_frame_equal(curve, downloaded, check_dtype=False)
        navigate(app, "stress")
        downside = next(item.value for item in app.dataframe if "loss_usd" in item.value)
        self.assertEqual(downside.iloc[0].loss_usd, 240)
        self.assertEqual(downside.iloc[-1].loss_avoided_usd, 10)
        self.assertTrue(pd.isna(downside.loc[downside.plan == "Rally protection", "loss_usd"].iloc[0]))
        stress, downloaded = chart_and_csv(app, buttons, "stress")
        self.assertEqual(len(stress), 5)
        self.assertGreater(stress.minimum_cash_pct.iloc[0], 10)
        self.assertTrue(stress.stress_aware_pct.isna().all())
        pd.testing.assert_frame_equal(stress, downloaded, check_dtype=False)
        navigate(app, "forecasts")
        self.assertTrue(any("No saved predictions" in item.value for item in app.info))
        navigate(app, "overview")
        self.assertEqual(app.metric[0].value, "$2,000.00")
        self.assertEqual(app.file_uploader[0].value.name, "portfolio.csv")
        self.assertEqual(app.sidebar.multiselect[0].value, ["BBB"])
        self.opened.assert_called_once()

    def test_downside_csv_keeps_the_exact_company_cap(self):
        app = self.submit(cap=7.125)
        with patch("streamlit.download_button", wraps=st.download_button) as buttons:
            navigate(app, "stress")
        content = next(call.kwargs["data"] for call in buttons.call_args_list
                       if call.kwargs["key"] == "download_downside")
        rows = pd.read_csv(BytesIO(content))
        self.assertTrue(rows.company_cap_pct.eq(7.125).all())
        self.assertTrue(rows.loc[~rows.feasible, "loss_usd"].isna().all())

    def test_ineligible_fund_shows_the_analysis_error(self):
        app = self.submit(ticker="MISSING")
        self.assertIn("No eligible filing on 2019-12-31 for: MISSING", app.error[0].value)
        self.assertFalse(app.metric)


class StudyViewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("src.data.common.DEFAULT_DATA_DIR", self.root))

    def test_quarterly_point_matches_download_in_percentage_points_and_gaps_stay_blank(self):
        folder = self.root / "results/research/funding/all"
        folder.mkdir(parents=True)
        (folder / "quarterly.csv").write_text(
            "decision_date,mean_all_fraction,mean_largest_fraction,all_infeasible_share,"
            "paired_feasible,evaluated,unavailable,solver_errors\n"
            "2025-06-30,,,1,0,3,2,0\n2025-03-31,0.12345,0,0.25,3,4,1,0\n", encoding="utf-8")
        # AppTest exposes the real chart's data but has no click setter for ECharts.
        render = st.echarts_chart

        def select_first_point(*args, **kwargs):
            render(*args, **kwargs)
            return SimpleNamespace(selection=SimpleNamespace(selected=[{"data_indices": [0]}]))

        with patch("streamlit.echarts_chart", side_effect=select_first_point), \
                patch("streamlit.download_button", wraps=st.download_button) as buttons:
            app = navigate(AppTest.from_file(str(APP)).run(), "history")
        self.assertFalse(app.exception)
        chart, rows = chart_and_csv(app, buttons, "funding-all")
        self.assertEqual(chart.decision_date.iloc[0], "2025-03-31")
        self.assertAlmostEqual(chart.all_companies_pct.iloc[0], 12.345)
        self.assertEqual(chart.all_companies_pct.iloc[0], rows.all_companies_pct.iloc[0])
        selected = next(item.value for item in app.dataframe if len(item.value) == 1)
        pd.testing.assert_frame_equal(selected, rows.iloc[[0]], check_dtype=False)
        self.assertEqual(rows.largest_only_pct.iloc[0], 0)
        self.assertTrue(pd.isna(rows.all_companies_pct.iloc[1]))
        self.assertEqual(rows.infeasible_pct.iloc[1], 100)

    def test_portfolio_and_menu_views_keep_infeasibility_separate_from_cash(self):
        folder = self.root / "results/research/funding/available-all"
        folder.mkdir(parents=True)
        (folder / "quarterly.csv").write_text(
            "decision_date,mean_all_fraction,mean_largest_fraction,all_infeasible_share,"
            "paired_feasible,evaluated,unavailable,solver_errors\n2025-03-31,0,0,0,1,1,0,0\n")
        (folder / "menu_pairs.csv").write_text(
            "decision_date,company_cap,starting_value_usd,smaller,larger,smaller_size,larger_size,"
            "saved_usd,infeasible_reduction_pp\n2025-03-31,0.1,10000,core,expanded,1,4,,100\n")
        (folder / "portfolio_pairs.csv").write_text(
            "decision_date,company_cap,portfolio_id,menu,fund_count,overlap,extra_usd,infeasible_delta_pp\n"
            "2025-03-31,0.1,growth,universe,2,0.4,150,0\n")
        app = navigate(AppTest.from_file(str(APP)).run(), "comparisons")
        self.assertEqual(app.dataframe[0].value.iloc[0].newly_feasible, 1)
        self.assertTrue(pd.isna(app.dataframe[0].value.iloc[0].mean_saved_usd))
        self.assertEqual(app.dataframe[1].value.iloc[0].mean_extra_usd, 150)

    def test_dated_forecasts_and_insufficient_history(self):
        folder = self.root / "results/forecast/2024Q4-2025Q1/all/evaluation"
        folder.mkdir(parents=True)
        (folder / "predictions.csv").write_text(
            "portfolio_id,menu,company_cap,invested_usd,review_date,outcome_review_date,"
            "median_usd,ridge_usd,historical_probability,logistic_probability\n"
            "growth,core,0.10,11000,2025-03-31,2025-06-30,0,123.4,0.2,\n", encoding="utf-8")
        (folder / "folds.csv").write_text(
            "prediction_date,status,latest_train_public_date\n2024-12-31,insufficient_history,\n"
            "2025-03-31,unscored,2025-02-01\n", encoding="utf-8")
        app = navigate(AppTest.from_file(str(APP)).run(), "forecasts")
        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[0].value.ridge_usd.iloc[0], 123.4)
        self.assertTrue(any("Logistic probabilities" in item.value for item in app.info))
        app.selectbox(key="forecast_date").select("2024-12-31").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Too few earlier" in item.value for item in app.info))
        self.assertFalse(app.dataframe)
        self.assertFalse(app.download_button)

    def test_reserve_only_run_shows_both_methods_and_explains_the_choice(self):
        folder = self.root / "results/forecast/2024Q4-2025Q1/all/reserve"
        folder.mkdir(parents=True)
        (folder / "predictions.csv").write_text(
            "portfolio_id,menu,company_cap,invested_usd,review_date,outcome_review_date,"
            "historical_reserve_usd,boosted_reserve_usd\n"
            "growth,core,0.10,11000,2025-03-31,2025-06-30,100,250\n", encoding="utf-8")
        (folder / "summary.csv").write_text(
            "method,evaluation_dates,evaluated_rows,shortfall_rate,mean_shortfall_per_10000,"
            "mean_unused_per_10000,pinball_loss_per_10000\nhistorical,5,10,0.1,10,80,17\n")
        (folder / "selection.csv").write_text(
            "selected_method,reason\nhistorical,Insufficient evaluation dates\n", encoding="utf-8")
        app = navigate(AppTest.from_file(str(APP)).run(), "forecasts")
        self.assertFalse(app.exception)
        self.assertTrue(any("Insufficient evaluation dates" in item.value for item in app.caption))
        self.assertEqual(app.dataframe[0].value.shortfall_pct.iloc[0], 10)
        self.assertEqual(app.dataframe[1].value.historical_reserve_usd.iloc[0], 100)
        self.assertEqual(app.dataframe[1].value.boosted_reserve_usd.iloc[0], 250)
