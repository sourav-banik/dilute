import unittest
from contextlib import redirect_stdout
from io import StringIO

import numpy as np
import pandas as pd

from src.cli import main
from src.data.common import write_csv
from src.forecast.evaluation import load_dataset
from src.forecast.reserve import compare_reserves, evaluate_reserves, reserve_errors
from tests.forecast.fixtures import DATES, history, sample
from tests.research.fixtures import read_report, study_root


def scored(actual, historical, boosted):
    return reserve_errors(pd.DataFrame({
        "review_date": pd.date_range("2020-03-31", periods=len(actual), freq="QE"),
        "invested_usd": 10000.0, "actual_per_10000": actual,
        "historical_per_10000": historical, "boosted_per_10000": boosted,
    }))


class ReserveTests(unittest.TestCase):
    def setUp(self):
        self.source = study_root(self) / "dataset.csv"

    def data(self, rows):
        write_csv(self.source, rows[0].keys(), rows)
        return load_dataset(self.source)

    def test_dollar_shortfalls_unused_cash_and_equal_reserves(self):
        rows = reserve_errors(pd.DataFrame({
            "review_date": DATES[:4], "invested_usd": [10000, 20000, 5000, 10000],
            "actual_per_10000": [0, 200, 100, np.nan],
            "historical_per_10000": [100, 100, 100, 100],
            "boosted_per_10000": [0, 250, 80, 100],
        }))
        self.assertEqual(rows["historical_reserve_usd"].tolist(), [100, 200, 50, 100])
        self.assertEqual(rows["boosted_reserve_usd"].tolist(), [0, 500, 40, 100])
        self.assertFalse(rows.loc[2, "historical_fell_short"])
        for field in ("historical_fell_short", "historical_shortfall_usd", "boosted_unused_usd"):
            self.assertTrue(pd.isna(rows.loc[3, field]))
        summary, selection = compare_reserves(rows)
        base, boosted = summary.to_dict("records")
        self.assertEqual(base["evaluated_rows"], 3)
        self.assertAlmostEqual(base["shortfall_rate"], 1 / 3)
        self.assertAlmostEqual(base["mean_shortfall_usd"], 200 / 3)
        self.assertAlmostEqual(base["mean_shortfall_when_short_usd"], 200)
        self.assertAlmostEqual(base["mean_unused_usd"], 100 / 3)
        self.assertAlmostEqual(base["pinball_loss_per_10000"], 100 / 3)
        self.assertAlmostEqual(boosted["mean_shortfall_usd"], 10 / 3)
        self.assertAlmostEqual(boosted["mean_unused_usd"], 100 / 3)
        self.assertEqual(selection.at[0, "selected_method"], "historical")

    def test_historical_quantile_and_chronological_cutoff(self):
        rows = [sample(DATES[0], "A", 0), sample(DATES[1], "A", 200, 20000),
                sample(DATES[2], "A", 5000), sample(DATES[3], "A", 0, 30000)]
        folds, forecasts, _, _ = evaluate_reserves(self.data(rows), 2)
        self.assertEqual(folds["train_rows"].tolist(), [0, 0, 1, 2])
        self.assertAlmostEqual(forecasts.at[0, "historical_per_10000"], 90)
        self.assertAlmostEqual(forecasts.at[0, "historical_reserve_usd"], 270)
        self.assertAlmostEqual(forecasts.at[0, "boosted_reserve_usd"],
                               3 * forecasts.at[0, "boosted_per_10000"])
        rows[1]["outcome_public_date"] = DATES[3]
        _, empty, summary, decision = evaluate_reserves(self.data(rows), 2)
        self.assertTrue(empty.empty)
        self.assertEqual(summary.at[0, "evaluated_rows"], 0)
        self.assertTrue(pd.isna(summary.at[0, "shortfall_rate"]))
        self.assertEqual(decision.at[0, "selected_method"], "historical")

    def test_unknown_and_infeasible_labels_stay_unscored(self):
        rows = history()
        rows[-2].update(usable_for_amount=False, next_top_up_usd=None, outcome_status="infeasible",
                        next_infeasible=True)
        rows[-1].update(usable_for_amount=False, next_top_up_usd=None, outcome_status="outside_window",
                        outcome_available_date=None, outcome_public_date=None, next_infeasible=None)
        folds, predictions, summary, _ = evaluate_reserves(self.data(rows), 2)
        self.assertEqual(folds.iloc[-1]["status"], "unscored")
        self.assertTrue(predictions.tail(2)["boosted_reserve_usd"].notna().all())
        self.assertTrue(predictions.tail(2)["historical_shortfall_usd"].isna().all())
        self.assertEqual(summary["evaluation_dates"].tolist(), [2, 2])
        self.assertEqual(summary["evaluated_rows"].tolist(), [4, 4])

    def test_decision_prefers_simple_method_on_ties_small_or_isolated_gains(self):
        for boosted in ([0] * 12, [1] * 12, [100] + [0] * 11):
            with self.subTest(boosted=boosted):
                _, selection = compare_reserves(scored([100] * 12, [0] * 12, boosted))
                self.assertEqual(selection.at[0, "selected_method"], "historical")
        _, strong = compare_reserves(scored([100] * 12, [0] * 12, [80] * 12))
        self.assertEqual(strong.at[0, "selected_method"], "boosted")
        self.assertGreater(strong.at[0, "lower_95_gain_per_10000"], 0)

    def test_many_paths_on_one_date_are_one_observation_for_selection(self):
        rows = scored([100] * 100, [0] * 100, [100] * 100)
        rows["review_date"] = DATES[0]
        _, decision = compare_reserves(rows)
        self.assertEqual(decision.at[0, "evaluation_dates"], 1)
        self.assertEqual(decision.at[0, "selected_method"], "historical")

    def test_cli_and_zero_history(self):
        self.data([sample(day, "A", 0) for day in DATES])
        with redirect_stdout(StringIO()) as log:
            code = main(["forecast", "reserve", "--dataset", str(self.source), "--min-train-dates", "2"])
        self.assertEqual(code, 0)
        self.assertIn("Selected historical", log.getvalue())
        folder = self.source.parent / "reserve"
        self.assertEqual(len(read_report(folder / "folds.csv")), 6)
        self.assertEqual(len(read_report(folder / "predictions.csv")), 3)
        self.assertEqual(len(read_report(folder / "selection.csv")), 1)
        for row in read_report(folder / "summary.csv"):
            self.assertEqual(float(row["mean_shortfall_usd"]), 0)
            self.assertEqual(float(row["mean_unused_usd"]), 0)
            self.assertEqual(row["mean_shortfall_when_short_usd"], "")
