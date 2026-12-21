import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import pandas as pd

from src.cli import main
from src.exposure import build_weight_matrix
from src.research.chart import render_svg
from src.research.design import BASELINE, CORE, Portfolio, Quarter
from src.research.funding import evaluate_quarter, holdings_overlap, load_matrix
from src.research.pairs import menu_savings, paired_rows, portfolio_ranking
from src.research.reports import compare_overlap, summarize
from tests import present
from tests.data.company_fixture import CompanyFixture
from tests.research.fixtures import read_report, study_root

QUARTER = Quarter("2019Q4", "2019-12-31", {BASELINE[t]: t for t in CORE})
REFERENCE = Portfolio("broad_market", ("IVV",))


def matrix():
    # The other two funds can dilute X to any positive weight. Their 8%
    # exposure to Y makes a 7.5% all-company cap impossible.
    rows = [("IVV", "X", 12), ("IVV", "Y", 11), ("IJH", "Y", 8), ("IJR", "Y", 8)]
    return build_weight_matrix(pd.DataFrame(rows, columns=["ticker", "company_id", "weight_pct"]))


def core_cases(value=10000):
    rows = evaluate_quarter(QUARTER, matrix(), (REFERENCE,), value)
    return {row["company_cap"]: row for row in rows if row["menu"] == "core"}


class FundingTests(unittest.TestCase):
    def test_single_constraint_and_full_plan_scale_with_reset_value(self):
        for value in (10000, 25000):
            result = core_cases(value)[0.10]
            self.assertEqual(result["largest_company_id"], "X")
            self.assertAlmostEqual(result["largest_cash_fraction"], 0.20)
            self.assertAlmostEqual(result["all_cash_fraction"], 0.50)
            self.assertAlmostEqual(result["extra_cash_fraction"], 0.30)
            self.assertAlmostEqual(result["all_cash_usd"], value / 2)
            self.assertIsNone(result["overlap"])

    def test_missing_impossible_and_true_zero_are_distinct(self):
        rows = evaluate_quarter(QUARTER, matrix(), (REFERENCE, Portfolio("other", ("IJH",))))
        group = [row for row in rows if row["company_cap"] == 0.075]
        largest_only, both_missing = group[0], group[1]
        self.assertEqual(largest_only["largest_status"], "feasible")
        self.assertEqual(largest_only["all_status"], "infeasible")
        self.assertIsNone(largest_only["all_cash_fraction"])
        self.assertIsNone(largest_only["extra_cash_fraction"])
        self.assertEqual(both_missing["all_status"], "unavailable")
        self.assertIsNone(both_missing["all_cash_usd"])
        self.assertIsNone(both_missing["largest_cash_fraction"])
        self.assertEqual(group[3]["largest_status"], "infeasible")
        self.assertIsNone(group[3]["largest_cash_usd"])
        stats = summarize(group)
        self.assertEqual(stats["all_infeasible_share"], 1)
        self.assertEqual(stats["largest_infeasible_share"], 0.5)
        self.assertIsNone(stats["mean_all_fraction"])
        self.assertIsNone(stats["mean_largest_fraction"])
        stats = summarize(rows)
        self.assertEqual(stats["evaluated"], 12)
        self.assertEqual(stats["unavailable"], 6)
        self.assertEqual(stats["zero_cash"], 2)
        self.assertAlmostEqual(stats["mean_all_fraction"], 0.25)
        self.assertAlmostEqual(stats["mean_largest_fraction"], 0.10)
        self.assertAlmostEqual(stats["all_infeasible_share"], 8 / 12)

    def test_overlap_uses_all_pairs_and_only_shared_dollars(self):
        m = build_weight_matrix(pd.DataFrame({
            "ticker": ["IVV", "IVV", "IJH", "IJH", "IJR"],
            "company_id": ["X", "Y", "X", "Y", "Y"],
            "weight_pct": [30, 20, 10, 50, 40],
        }))
        self.assertAlmostEqual(present(holdings_overlap(m, ("IVV", "IJH"))), 0.3)
        self.assertAlmostEqual(present(holdings_overlap(m, CORE)), (0.3 + 0.2 + 0.4) / 3)
        self.assertIsNone(holdings_overlap(m, ("IJR",)))

    def test_associations_use_matched_finite_and_tested_samples(self):
        rows = [dict(fund_count=n, overlap=o, all_cash_fraction=c,
                     all_status="feasible" if c is not None else "infeasible")
                for n, o, c in [(1, None, 0.8), (2, 0.6, 0.3), (3, 0.4, 0.2), (5, 0.1, 0), (2, 0.9, None)]]
        stats = compare_overlap(rows)
        self.assertEqual(stats["multi_fund_evaluated"], 4)
        self.assertEqual(stats["multi_fund_feasible"], 3)
        self.assertAlmostEqual(stats["fund_count_cash_spearman"], -1)
        self.assertAlmostEqual(stats["overlap_cash_spearman"], 1)
        self.assertIsNone(compare_overlap(rows[:2])["fund_count_cash_spearman"])

    def test_solver_failure_is_never_impossible_or_zero(self):
        with patch("src.research.funding.optimize_purchases", side_effect=RuntimeError("failed")):
            case = core_cases()[0.10]
        self.assertEqual(case["all_status"], "solver_error")
        self.assertIsNone(case["all_cash_fraction"])
        self.assertIsNone(summarize([case])["all_infeasible_share"])

    def test_chart_breaks_lines_and_omits_markers_for_missing_quarter(self):
        observed = summarize([core_cases()[0.10]])
        gap = summarize([dict(all_status="unavailable")])
        rows = [dict(archive_period=f"2020Q{i}", **stats)
                for i, stats in enumerate((observed, gap, observed), start=1)]
        svg = ElementTree.fromstring(render_svg(rows, "Test"))
        self.assertEqual(len(svg.findall("{*}circle")), 8)
        self.assertFalse(any("L" in path.get("d", "") for path in svg.findall("{*}path")))
        self.assertIn("2020Q2 · No observations", "".join(svg.itertext()))

    def test_eligible_members_preserve_held_class_requirements_and_empty_lists(self):
        q = Quarter("2020Q1", "2020-03-31", {BASELINE["IVV"]: "IVV", BASELINE["IJH"]: "IJH"})
        recipes = (REFERENCE, Portfolio("missing", ("IJR",)))
        fixed = evaluate_quarter(q, matrix(), recipes)
        available = evaluate_quarter(q, matrix(), recipes, available_only=True)
        self.assertEqual(fixed[2]["all_status"], "unavailable")
        self.assertEqual(available[2]["menu_size"], 2)
        self.assertEqual(available[2]["all_status"], "feasible")
        self.assertTrue(all(r["all_status"] == "unavailable" for r in available[9:]))
        empty = Quarter(q.period, q.decision_date, {BASELINE["XLK"]: "IVV"})
        rows = evaluate_quarter(empty, matrix(), (Portfolio("tech", ("XLK",)),), available_only=True)
        self.assertEqual(rows[0]["reason"], "no eligible purchases")

    def test_pairs_separate_dollars_infeasibility_and_coverage(self):
        rows = []
        for name, amounts in (("broad_market", (500, 100, 0)), ("growth", (None, 300, 0))):
            for size, (menu, amount) in enumerate(zip(("core", "expanded", "universe"), amounts, strict=True)):
                rows.append(dict(decision_date="2020-03-31", company_cap=0.1, portfolio_id=name, menu=menu,
                                 menu_size=size + 1, fund_count=1, overlap=None, starting_value_usd=10000,
                                 all_cash_usd=amount, all_status="infeasible" if amount is None else "feasible"))
        portfolios, menus = paired_rows(rows)
        self.assertEqual([p["extra_usd"] for p in portfolios], [None, 200, 0])
        self.assertEqual(portfolios[0]["infeasible_delta_pp"], 100)
        self.assertEqual([m["saved_usd"] for m in menus], [400, 500, 100, None, None, 300])
        self.assertEqual(menus[3]["infeasible_reduction_pp"], 100)
        rows[3]["all_status"] = "unavailable"
        self.assertIsNone(paired_rows(rows)[1][3]["infeasible_reduction_pp"])

    def test_summaries_only_count_comparable_cases_and_actual_expansions(self):
        menus = pd.DataFrame({
            "smaller": ["core"] * 4, "larger": ["expanded"] * 4,
            "decision_date": ["2020-03-31", "2020-03-31", "2020-06-30", "2020-09-30"],
            "smaller_size": [1, 1, 2, 1], "larger_size": [2, 2, 2, 2],
            "saved_usd": [0, None, 0, None], "infeasible_reduction_pp": [0, 100, 0, None],
        })
        summary, dates = menu_savings(menus)
        self.assertEqual(dates, 1)
        self.assertEqual(summary.tested.tolist(), [2])
        self.assertEqual(summary.finite.tolist(), [1])
        self.assertEqual(summary.mean_saved_usd.tolist(), [0])
        self.assertEqual(summary.newly_feasible.tolist(), [1])
        self.assertEqual(summary.infeasible_reduction_pp.tolist(), [50])

    def test_rankings_include_impossible_pairs_without_imputing_cash(self):
        pairs = pd.DataFrame({
            "portfolio_id": ["gap", "infeasible", "dividends", "growth", "growth"],
            "extra_usd": [None, None, -10, 100, 0],
            "infeasible_delta_pp": [None, 100, 0, 0, 0],
        })
        ranking = portfolio_ranking(pairs)
        self.assertEqual(ranking.portfolio_id.tolist(), ["growth", "dividends", "infeasible"])
        self.assertEqual(ranking.mean_extra_usd.iloc[0], 50)
        self.assertTrue(pd.isna(ranking.mean_extra_usd.iloc[-1]))

    def test_invalid_starting_value(self):
        for value in (0, -1, float("inf"), float("nan")):
            with self.assertRaisesRegex(ValueError, "Starting value"):
                evaluate_quarter(QUARTER, matrix(), (REFERENCE,), value)

    def test_cli_resets_each_quarter_and_exports_missing_cash_as_blank(self):
        root = study_root(self)
        dates = [QUARTER, Quarter("2020Q1", "2020-03-31", {}, "missing validation"),
                 Quarter("2020Q2", "2020-06-30", QUARTER.eligible)]
        with patch("src.research.funding.quarters", return_value=dates), \
                patch("src.research.funding.load_matrix", return_value=matrix()) as load, \
                redirect_stdout(StringIO()):
            status = main(["research", "funding", "--data-dir", str(root), "--starting-value", "25000"])
        self.assertEqual(status, 0)
        self.assertEqual(load.call_count, 2)
        folder = root / "results/research/funding/all"
        rows = read_report(folder / "cases.csv")
        self.assertEqual(len(rows), 3 * 1404)
        self.assertTrue(all(r["all_cash_usd"] == "" for r in rows if r["all_status"] != "feasible"))
        paired = [r for r in rows if r["portfolio_id"] == "broad_market"
                  and r["menu"] == "core" and r["company_cap"] == "0.1"]
        self.assertEqual(paired[0]["all_cash_usd"], paired[2]["all_cash_usd"])
        self.assertAlmostEqual(float(paired[0]["all_cash_usd"]), 12500)
        gap = read_report(folder / "quarterly.csv")[1]
        self.assertEqual(gap["unavailable"], "1404")
        self.assertEqual(gap["mean_all_fraction"], "")
        self.assertEqual(gap["all_infeasible_share"], "")
        self.assertEqual(len((folder / "comparisons.csv").read_text().splitlines()), 28)
        self.assertEqual((folder / "quarterly.html").read_text(encoding="utf-8").count("<option>"), 10)
        ElementTree.parse(folder / "quarterly.svg")
        self.assertEqual(len(read_report(folder / "portfolio_pairs.csv")), 3 * 155 * 9)
        self.assertEqual(len(read_report(folder / "menu_pairs.csv")), 3 * 156 * 9)
        with patch("src.research.funding.quarters", return_value=[QUARTER]), \
                patch("src.research.funding.load_matrix", return_value=matrix()), redirect_stdout(StringIO()):
            self.assertEqual(main(["research", "funding", "--data-dir", str(root), "--available-only"]), 0)
        self.assertTrue((folder.parent / "available-all/menus.csv").is_file())
        self.assertEqual(len(read_report(folder / "cases.csv")), len(rows))


class DatedFundingTests(CompanyFixture):
    def test_dated_universe_reconciles_share_classes(self):
        self.add_purchase_fund()
        q = Quarter("2019Q4", "2019-12-31", {("S1", "C1"): "AAA", ("S2", "C2"): "BBB"})
        with patch("src.research.funding.open_history", side_effect=lambda root: self.db.cursor()):
            self.assertEqual(load_matrix(Path("."), q).tickers, ("AAA", "BBB"))
            with self.assertRaisesRegex(ValueError, "classes differ"):
                load_matrix(Path("."), QUARTER)
