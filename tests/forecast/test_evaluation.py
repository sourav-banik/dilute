import unittest
from contextlib import redirect_stdout
from io import StringIO

import pandas as pd

from src.cli import main
from src.data.common import write_csv
from src.forecast.backtest import backtest
from src.forecast.evaluation import evaluate, find_dataset, load_dataset
from tests.forecast.fixtures import DATES, history, sample
from tests.research.fixtures import read_report, study_root


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.root = study_root(self)
        self.folder = self.root / "results/forecast/2020Q1-2021Q2/all"
        self.folder.mkdir(parents=True)
        self.source = self.folder / "dataset.csv"

    def data(self, rows):
        write_csv(self.source, rows[0].keys(), rows)
        return load_dataset(self.source)

    def test_strict_cutoff_delays_whole_group_and_counts_distinct_dates(self):
        rows = history()
        # The first group's second outcome was published on the third prediction date.
        rows[1]["outcome_public_date"] = DATES[2]
        folds, predictions, summary = evaluate(self.data(rows[::-1]), 1)
        self.assertEqual(list(folds["train_rows"]), [0, 0, 0, 4, 6, 8])
        self.assertEqual(list(folds["train_dates"]), [0, 0, 0, 2, 3, 4])
        active = folds.loc[folds["predictions"] > 0]
        for field in ("latest_train_review_date", "latest_train_public_date",
                      "latest_train_available_date", "latest_train_outcome_date"):
            self.assertTrue((active[field] < active["prediction_date"]).all())
        self.assertEqual(predictions.groupby("review_date").size().tolist(), [2, 2, 2])
        self.assertEqual(summary.at[0, "amount_evaluation_dates"], 3)
        self.assertEqual(summary.at[0, "probability_evaluation_dates"], 3)
        self.assertEqual(summary.at[0, "amount_rows"], 6)

    def test_cash_normalization_uses_invested_value_and_true_zeros(self):
        rows = [sample(DATES[0], "A", 0), sample(DATES[0], "B", 200, 20000),
                sample(DATES[2], "A", 500, 25000), sample(DATES[2], "B", 0)]
        _, predictions, summary = evaluate(self.data(rows), 1)
        self.assertEqual(predictions["median_per_10000"].tolist(), [0, 100])
        self.assertEqual(predictions["actual_per_10000"].tolist(), [200, 0])
        self.assertAlmostEqual(summary.at[0, "median_mae_per_10000"], 150)
        self.assertAlmostEqual(summary.at[0, "ridge_mae_per_10000"], 100)
        self.assertAlmostEqual(summary.at[0, "historical_brier"], 1)
        self.assertTrue(predictions["logistic_probability"].between(0, 1).all())
        self.assertTrue(predictions["ridge_per_10000"].ge(0).all())

    def test_future_inputs_and_current_outcomes_do_not_change_earlier_predictions(self):
        rows = history()
        _, original, _ = evaluate(self.data(rows), 1)
        rows[4]["next_top_up_usd"] = 12345
        rows[-1]["current_weight"] = 0.99
        rows[-1]["overlap"] = 0.7
        rows[-1]["menu"] = "unseen"
        _, changed, _ = evaluate(self.data(rows), 1)
        columns = ["median_per_10000", "ridge_per_10000", "historical_probability", "logistic_probability"]
        pd.testing.assert_frame_equal(original.iloc[:2][columns], changed.iloc[:2][columns])

    def test_unobserved_and_impossible_are_predicted_but_never_scored(self):
        rows = history()
        for row, status, impossible in ((rows[-2], "outside_window", None), (rows[-1], "infeasible", True)):
            row.update(usable_for_amount=False, next_top_up_usd=None, outcome_status=status,
                       next_infeasible=impossible)
        rows[-2].update(outcome_public_date=None, outcome_available_date=None)
        _, predictions, scores = evaluate(self.data(rows), 1)
        self.assertEqual(scores.at[0, "prediction_dates"], 4)
        self.assertEqual(scores.at[0, "amount_evaluation_dates"], 3)
        self.assertEqual(scores.at[0, "probability_evaluation_dates"], 3)
        self.assertTrue(predictions.tail(2)["actual_per_10000"].isna().all())
        self.assertTrue(predictions.tail(2)["positive"].isna().all())
        self.assertTrue(predictions.tail(2)["ridge_per_10000"].notna().all())

    def test_one_class_and_insufficient_history(self):
        frame = self.data([sample(day, "A", 0) for day in DATES])
        folds, predictions, summary = evaluate(frame, 2)
        self.assertEqual(folds.iloc[-1]["status"], "one_class")
        self.assertTrue(predictions["logistic_probability"].isna().all())
        self.assertEqual(summary.at[0, "probability_evaluation_dates"], 0)
        self.assertEqual(summary.at[0, "amount_evaluation_dates"], 3)
        self.assertTrue(pd.isna(summary.at[0, "historical_brier"]))
        _, empty, scores = evaluate(frame, 10)
        self.assertTrue(empty.empty)
        self.assertEqual(scores.at[0, "amount_evaluation_dates"], 0)
        self.assertTrue(pd.isna(scores.at[0, "ridge_mae_per_10000"]))

    def test_predictor_cannot_access_held_out_labels_or_later_menu_information(self):
        def predict(train, test):
            self.assertEqual(set(train) - set(test), {"actual_per_10000", "positive"})
            self.assertFalse(any(k.startswith(("outcome_", "next_", "usable_")) for k in test))
            return pd.DataFrame({"estimate": 0.0}, index=test.index)

        _, forecasts = backtest(self.data(history()), 2, predict, ["estimate"])
        self.assertEqual(len(forecasts), 6)
        self.assertIn("outcome_menu_coverage", forecasts)
        self.assertIn("actual_per_10000", forecasts)

    def test_rejects_unverified_targets_and_future_features(self):
        for field, value, message in (("outcome_public_date", None, "usable target"),
                                      ("outcome_review_date", DATES[2], "usable target"),
                                      ("input_last_release_date", DATES[2], "public"),
                                      ("return_public_date", DATES[1], "public"),
                                      ("return_public_date", None, "public"),
                                      ("invested_usd", 0, "positive")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                self.data([dict(sample(DATES[0], "A", 0), **{field: value})])

    def test_baseline_fallback_and_delayed_availability(self):
        rows = [sample(DATES[0], "A", 100), sample(DATES[0], "B", 0),
                sample(DATES[2], "C", 0), sample(DATES[3], "C", 0),
                dict(sample(DATES[3], "D", 0), menu="expanded")]
        rows[1]["outcome_available_date"] = DATES[2]
        _, predictions, _ = evaluate(self.data(rows), 1)
        self.assertEqual(predictions["baseline_source"].tolist(), ["menu_cap", "all"])
        self.assertEqual(predictions["median_per_10000"].tolist(), [50, 50])
        self.assertEqual(predictions["historical_probability"].tolist(), [0.5, 0.5])

    def test_cli_exports_predictions_scores_and_date_audit(self):
        self.data(history())
        self.assertEqual(find_dataset(self.root), self.source)
        with redirect_stdout(StringIO()) as output:
            status = main(["forecast", "evaluate", "--data-dir", str(self.root), "--min-train-dates", "2"])
        self.assertEqual(status, 0)
        self.assertIn("3 distinct evaluation dates", output.getvalue())
        reports = self.folder / "evaluation"
        self.assertEqual(len(read_report(reports / "predictions.csv")), 6)
        self.assertEqual(len(read_report(reports / "folds.csv")), 6)
        self.assertEqual(read_report(reports / "summary.csv")[0]["amount_evaluation_dates"], "3")
        with self.assertRaisesRegex(ValueError, "at least 1"):
            evaluate(self.data(history()), 0)
