import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from unittest.mock import patch

import pandas as pd

from src.cli import main
from src.data.common import write_csv
from src.exposure import build_weight_matrix
from src.exposure.filings import DatedMatrix, Filing
from src.forecast.backtest import load_dataset
from src.research.design import Quarter
from src.research.valuation import Return
from tests.research.fixtures import BUY, HELD, Q1, Q2, Q3, START, read_report, snapshot, study_root


def holdings(weight, published, other=0, menu_date=None):
    frame = pd.DataFrame([
        ("IVV", "X", weight), ("IVV", "Y", 1), ("IJH", "X", other), ("IJH", "Y", 2),
    ], columns=["ticker", "company_id", "weight_pct"])
    matrix = build_weight_matrix(frame)
    return DatedMatrix(matrix.weights, matrix.companies, matrix.tickers, {
        "IVV": Filing(f"held-{published}", published, published),
        "IJH": Filing(f"buy-{published}", published, menu_date or published),
    })


def rates(day, held=0.0, buy=0.0, released=None):
    return {(HELD, day): Return(held, released or day, "H|H|H"),
            (BUY, day): Return(buy, released or day, "B|B|B")}


class ForecastTests(unittest.TestCase):
    def build(self, matrices, returns, dates=None):
        root = study_root(self)
        if dates is None:
            dates = [snapshot(p) for p in ("2019Q4", "2020Q1", "2020Q2", "2020Q3")[:len(matrices)]]
        with patch("src.research.simulation.quarters", return_value=dates), \
                patch("src.research.simulation.load_matrix", side_effect=matrices), \
                patch("src.research.simulation.open_history"), \
                patch("src.research.simulation.public_returns", side_effect=returns), \
                redirect_stdout(StringIO()):
            result = main(["forecast", "build", "--data-dir", str(root), "--portfolio-id", "broad_market",
                           "--cash-budget", "3000", "--from-period", dates[0].period,
                           "--through-period", dates[-1].period])
        self.assertEqual(result, 0)
        self.folder = root / "results/forecast" / f"{dates[0].period}-{dates[-1].period}" / "broad_market"
        rows = read_report(self.folder / "dataset.csv")
        self.assertEqual(len(rows), 9 * len(dates))
        self.assertEqual(len(set(r["row_id"] for r in rows)), len(rows))
        return [r for r in rows if r["menu"] == "universe" and r["company_cap"] == "0.1"]

    def test_post_review_trace_and_unaffordable_minimum(self):
        start, now, later = self.build(
            [holdings(12, START), holdings(12, Q1), holdings(15, Q2)],
            [rates(Q1, held=0.1), rates(Q2)])
        self.assertAlmostEqual(float(now["prior_contribution_usd"]), 2000)
        self.assertAlmostEqual(float(now["prior_contributions_usd"]), 2000)
        self.assertAlmostEqual(float(now["contribution_usd"]), 200)
        self.assertAlmostEqual(float(now["remaining_cash_usd"]), 800)
        self.assertAlmostEqual(float(now["latest_return_fraction"]), 1000 / 12000)
        self.assertAlmostEqual(float(now["current_weight"]), 0.1)
        self.assertAlmostEqual(float(now["overlap"]), 0.01)
        self.assertAlmostEqual(float(now["invested_usd"]), 13200)
        self.assertEqual(now["outcome_status"], "insufficient_cash")
        self.assertAlmostEqual(float(now["next_top_up_usd"]), 3300)
        self.assertEqual(now["next_infeasible"], "False")
        self.assertEqual(now["usable_for_amount"], "True")
        self.assertEqual(now["outcome_row_id"], later["row_id"])
        self.assertEqual(now["next_top_up_usd"], later["current_required_usd"])
        self.assertEqual(later["contribution_usd"], "0.0")
        self.assertEqual(later["previous_return_fraction"], now["latest_return_fraction"])
        self.assertEqual(later["outcome_status"], "outside_window")
        self.assertEqual(later["next_infeasible"], "")
        self.assertEqual(start["latest_return_fraction"], "")
        self.assertEqual(start["prior_contribution_usd"], "")
        funds = [r for r in read_report(self.folder / "positions.csv") if r["row_id"] == now["row_id"]]
        self.assertAlmostEqual(sum(float(r["value_usd"]) for r in funds), 13200)
        self.assertEqual({r["monthly_accessions"] for r in funds}, {"H|H|H", "B|B|B"})
        filings = read_report(self.folder / "filings.csv")
        self.assertEqual(len(filings), 6)
        self.assertTrue(any(r["class_id"] == HELD[1] and r["accession_number"] == "held-2020-03-31"
                            for r in filings))

    def test_impossible_has_label_and_public_date_but_no_amount(self):
        row, _ = self.build([holdings(9, START), holdings(12, Q1, other=11)], [rates(Q1)])
        self.assertEqual(row["outcome_status"], "infeasible")
        self.assertEqual(row["outcome_public_date"], Q1.isoformat())
        self.assertEqual(row["next_infeasible"], "True")
        self.assertEqual(row["next_top_up_usd"], "")
        self.assertEqual(row["usable_for_feasibility"], "True")
        self.assertEqual(row["usable_for_amount"], "False")

    def test_pending_returns_do_not_skip_a_quarter_or_leak_future_inputs(self):
        may = date(2020, 5, 20)
        august = date(2020, 8, 5)
        september = date(2020, 9, 11)
        start, march, june, _ = self.build(
            [holdings(9, START), holdings(9, Q1), holdings(9, may), holdings(12, august, menu_date=september)],
            [{}, rates(Q1, held=0.1, released=may), rates(Q2, held=-0.1, released=august)])
        self.assertEqual(start["outcome_review_date"], Q1.isoformat())
        self.assertEqual(start["outcome_status"], "pending_returns")
        for key in ("next_infeasible", "next_top_up_usd", "outcome_public_date", "outcome_available_date"):
            self.assertEqual(start[key], "")
        self.assertEqual(march["latest_return_fraction"], "")
        self.assertEqual(march["next_top_up_usd"], "0.0")
        self.assertEqual(march["usable_for_amount"], "False")
        self.assertEqual(june["marked_through"], Q1.isoformat())
        self.assertEqual(june["return_public_date"], may.isoformat())
        self.assertAlmostEqual(float(june["latest_return_fraction"]), 0.1)
        self.assertEqual(june["outcome_public_date"], september.isoformat())
        self.assertEqual(june["outcome_available_date"], Q3.isoformat())

    def test_zero_and_unavailable_are_distinct(self):
        dates = [snapshot("2019Q4"), snapshot("2020Q1"), Quarter("2020Q2", Q2.isoformat(), {}, "gap")]
        first, second, last = self.build([holdings(8, START), holdings(8, Q1)], [rates(Q1), rates(Q2)], dates)
        self.assertEqual(first["next_top_up_usd"], "0.0")
        self.assertEqual(first["usable_for_amount"], "True")
        self.assertEqual(first["overlap"], "")
        self.assertEqual(second["outcome_status"], "unavailable")
        self.assertEqual(second["next_infeasible"], "")
        self.assertEqual(second["next_top_up_usd"], "")
        self.assertEqual(last["features_available"], "False")

    def test_future_holdings_source_rejected(self):
        with redirect_stdout(StringIO()), patch("sys.stderr", new_callable=StringIO) as errors:
            with self.assertRaises(SystemExit):
                self.build([holdings(8, Q1), holdings(8, Q1)], [rates(Q1)])
        self.assertIn("Invalid filing dates", errors.getvalue())

    def test_rejects_cross_portfolio_links_or_changed_labels(self):
        self.build([holdings(8, START), holdings(8, Q1)], [rates(Q1)])
        source = self.folder / "dataset.csv"
        rows = read_report(source)
        # Exercise both an unavailable review and a verified zero.
        known = next(i for i, r in enumerate(rows) if r["usable_for_amount"] == "True"
                     and r["next_top_up_usd"] == "0.0")
        for index, column, value in ((0, "outcome_row_id", rows[1]["outcome_row_id"]),
                                     (0, "next_top_up_usd", 0), (known, "next_top_up_usd", 1250),
                                     (known, "outcome_public_date", "2020-01-01")):
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, "next review"):
                updated = rows.copy()
                updated[index] = dict(rows[index], **{column: value})
                write_csv(source, rows[0].keys(), updated)
                load_dataset(source)

    def test_both_evaluations_report_coverage_from_the_outcome_date(self):
        self.build([holdings(8, d) for d in (START, Q1, Q2, Q3)], [rates(Q1), rates(Q2), rates(Q3)])
        source = self.folder / "dataset.csv"
        data = read_report(source)
        # The universe is available in June but incomplete at the September outcome.
        for row in data:
            if row["review_date"] == Q3.isoformat() and row["company_cap"] == "0.1":
                row["menu_available"] = False
        write_csv(source, data[0].keys(), data)
        for command in ("evaluate", "reserve"):
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["forecast", command, "--dataset", str(source),
                                       "--min-train-dates", "1"]), 0)
            output = self.folder / ("evaluation" if command == "evaluate" else "reserve")
            predictions = read_report(output / "predictions.csv")
            coverage = read_report(output / "coverage.csv")
            if command == "reserve":
                coverage = [r for r in coverage if r["method"] == "historical"]
            self.assertEqual(sum(int(r["predictions"]) for r in coverage), len(predictions))
            self.assertEqual({r["outcome_menu_coverage"] for r in coverage},
                             {"complete", "incomplete", "unknown"})
            june = next(r for r in predictions if r["row_id"] == "2020Q2/broad_market/universe/0.1")
            self.assertEqual(june["outcome_menu_coverage"], "incomplete")
            self.assertEqual(june["actual_per_10000"], "0.0")
            unknown = next(r for r in coverage if r["outcome_menu_coverage"] == "unknown")
            self.assertEqual(unknown["unscored_rows"], unknown["predictions"])
