import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import pandas as pd

from src.cli import main
from src.exposure import build_weight_matrix
from src.research.comparison import after_repairs, compare_paths, summarize
from src.research.design import Portfolio, PurchaseList, purchase_lists
from src.research.simulation import Simulation
from src.research.strategies import STRATEGIES
from src.research.valuation import Account, Return
from tests.research.fixtures import BUY, HELD, Q1, Q2, Q3, START, matrix, read_report, snapshot, study_root


def group(cash=6000, weight=12):
    recipe = Portfolio("broad_market", ("IVV",))
    paths = [Simulation(recipe, "universe", 0.1, Account(START, {HELD: 10000}, cash), strategy=s)
             for s in STRATEGIES]
    observe(paths, "2019Q4", matrix(weight), {})
    return paths


def observe(paths, period, holdings, returns):
    q = snapshot(period)
    for p in paths:
        p.review(q, purchase_lists(q)[-1], holdings, returns)


def outcomes(paths):
    return {r["strategy"]: r for r in compare_paths(paths, 10000)}


class StrategyTests(unittest.TestCase):
    def test_repairs_follow_the_next_observed_breach_on_the_same_path(self):
        rows = [
            dict(strategy="minimum", menu=menu, portfolio_id="growth", company_cap=0.1,
                 review_date=day, status=status, breach=breach, excess_pp=excess,
                 contribution_usd=100 if status == "repaired" else 0, required_cash_usd=cash)
            for menu, day, status, breach, excess, cash in (
                ("core", START, "repaired", True, 1, 100),
                ("expanded", Q1, "repaired", True, 2, 100),
                ("core", Q1, "pending_returns", None, None, None),
                ("core", Q2, "unavailable", True, 4, None),
                ("core", Q3, "insufficient_cash", True, 5, 800),
            )
        ]
        follow = after_repairs(pd.DataFrame(rows[::-1])).set_index("menu")
        self.assertEqual(follow.at["core", "next_review_date"], Q2)
        self.assertTrue(follow.at["core", "next_gap_before_breach"])
        self.assertEqual(follow.at["core", "next_excess_pp"], 4)
        self.assertTrue(pd.isna(follow.at["core", "next_required_cash_usd"]))
        self.assertTrue(pd.isna(follow.at["expanded", "next_review_date"]))

    def test_six_independent_starts_and_distinct_minimums(self):
        paths = group()
        results = outcomes(paths)
        expected = dict(do_nothing=0, equal_purchases=5000, minimum=2000,
                        buffer=10000 / 3, stress_aware=4160, buy_and_sell=2000)
        self.assertEqual(set(expected), set(results))
        for p in paths:
            r = results[p.strategy]
            self.assertTrue(r["opening_breach"])
            self.assertEqual(p.reviews[0]["observed_invested_usd"], 10000)
            self.assertAlmostEqual(r["cumulative_contributions_usd"], expected[p.strategy])
            self.assertEqual(r["cumulative_sales_usd"], 0)
            self.assertAlmostEqual(r["remaining_cash_usd"], 6000 - expected[p.strategy])
            self.assertIsNone(r["breach_frequency"])
        equal = next(p for p in paths if p.strategy == "equal_purchases")
        self.assertEqual(set(equal.account.purchases[START]), {HELD, BUY})
        for value in equal.account.purchases[START].values():
            self.assertAlmostEqual(value, 2500)

    def test_protection_before_breach_and_common_cap_for_scoring(self):
        paths = group(weight=9.5)
        for day, period, weight in [(Q1, "2020Q1", 10.5), (Q2, "2020Q2", 9)]:
            observe(paths, period, matrix(weight), {(k, day): Return(0, day, "A") for k in (HELD, BUY)})
        results = outcomes(paths)
        for p in paths:
            protected = p.strategy in ("buffer", "stress_aware")
            row = results[p.strategy]
            self.assertFalse(row["opening_breach"])
            self.assertEqual(p.reviews[0]["status"] == "protected", protected)
            self.assertEqual(row["breach_frequency"], 0 if protected else 0.5)
            self.assertEqual(row["quarters_to_first_breach"], None if protected else 1)
            self.assertEqual(row["first_breach_date"], None if protected else Q1)

    def test_sales_reinvest_proceeds_and_charge_only_external_cash(self):
        for reserve in (0, 500):
            paths = group(cash=reserve, weight=9)
            observe(paths, "2020Q1", matrix(12), {(HELD, Q1): Return(0, Q1, "A")})
            row = outcomes(paths)["buy_and_sell"]
            sold = (1200 - (10000 + reserve) * 0.1) / 0.12
            self.assertAlmostEqual(row["cumulative_sales_usd"], sold)
            self.assertAlmostEqual(row["cumulative_contributions_usd"], reserve)
            self.assertAlmostEqual(row["remaining_cash_usd"], 0)
            seller = next(p for p in paths if p.strategy == "buy_and_sell")
            ledger, _ = seller.account.reconcile(Q1)
            self.assertAlmostEqual(ledger["new_contributions_usd"], reserve)
            self.assertAlmostEqual(ledger["closing_invested_usd"], 10000 + reserve)
            observe(paths, "2020Q2", matrix(9), {(HELD, Q2): Return(0, Q2, "B"),
                                                  (BUY, Q2): Return(0.1, Q2, "C")})
            self.assertAlmostEqual(seller.account.positions[BUY], (sold + reserve) * 1.1)
            self.assertAlmostEqual(seller.account.positions[HELD], 10000 - sold)
            self.assertEqual(outcomes(paths)["minimum"]["remaining_cash_usd"], reserve)

    def test_late_loss_limits_sale_and_reinvestment_without_rewriting_order(self):
        paths = group(cash=0, weight=9)
        observe(paths, "2020Q1", matrix(12), {})
        observe(paths, "2020Q2", matrix(12), {(HELD, Q1): Return(0, Q2, "A")})
        seller = next(p for p in paths if p.strategy == "buy_and_sell")
        self.assertAlmostEqual(outcomes(paths)["buy_and_sell"]["provisional_sales_usd"], 10000 / 6)
        seller.account.advance(Q2, {(HELD, Q2): Return(-0.9, Q2, "B")})
        result = outcomes(paths)["buy_and_sell"]
        self.assertAlmostEqual(result["cumulative_sales_usd"], 1000)
        self.assertEqual(result["provisional_sales_usd"], 0)
        self.assertEqual(seller.account.observed_balances(), {BUY: 1000})
        self.assertAlmostEqual(sum(t["sale_usd"] for t in seller.trades), 10000 / 6)
        self.assertAlmostEqual(seller.account.reconcile(Q2)[0]["difference_usd"], 0)

    def test_missing_observation_excludes_date_from_paired_rates(self):
        paths = group(weight=9.5)
        observe(paths, "2020Q1", matrix(11), {(HELD, Q1): Return(0, Q1, "A")})
        observe(paths, "2020Q2", matrix(12), {(k, day): Return(0, Q2, "B")
                                               for k in (HELD, BUY) for day in (Q1, Q2)})
        rows = outcomes(paths)
        self.assertEqual(rows["do_nothing"]["observed_reviews"], 2)
        self.assertEqual(rows["buffer"]["observed_reviews"], 1)
        self.assertEqual(rows["do_nothing"]["paired_quarters_to_first_breach"], 2)
        self.assertEqual(rows["do_nothing"]["quarters_to_first_breach"], 1)
        self.assertTrue(all(r["paired_reviews"] == 1 for r in summarize(list(rows.values()))))

    def test_pending_returns_leave_rates_and_breach_times_blank(self):
        paths = group()
        observe(paths, "2020Q1", matrix(15), {})
        totals = list(summarize(list(outcomes(paths).values())))
        self.assertEqual(len(totals), 6)
        for row in totals:
            self.assertEqual(row["paths_without_observations"], 1)
            self.assertIsNone(row["breach_frequency"])
            self.assertIsNone(row["median_quarters_to_first_breach"])

    def test_missing_menu_blocks_trades_but_not_breach_observations(self):
        paths = group(weight=8)
        missing = PurchaseList("universe", ("IVV",), ("IJH",))
        for path in paths:
            path.review(snapshot("2020Q1"), missing, matrix(12), {(HELD, Q1): Return(0, Q1, "A")})
        rows = outcomes(paths)
        self.assertEqual(rows["minimum"]["blocked_reviews"], 1)
        self.assertEqual(rows["do_nothing"]["blocked_reviews"], 0)
        self.assertTrue(all(r["breach_frequency_with_menu"] is None for r in summarize(list(rows.values()))))
        observe(paths, "2020Q2", matrix(8), {(HELD, Q2): Return(0, Q2, "B")})
        for row in summarize(list(outcomes(paths).values())):
            self.assertEqual(row["paired_reviews"], 2)
            self.assertEqual(row["paired_reviews_with_menu"], 1)
            self.assertEqual(row["breach_frequency"], 0.5)
            self.assertEqual(row["breach_frequency_with_menu"], 0.0)

    def test_strategies_cannot_pair_different_calendar_dates(self):
        paths = group()
        paths[-1].reviews[0]["review_date"] = Q1
        with self.assertRaisesRegex(ValueError, "same review dates"):
            outcomes(paths)

    def test_equal_purchases_cannot_breach_another_company(self):
        paths = group(weight=8)
        holdings = build_weight_matrix(pd.DataFrame({
            "ticker": ["IVV", "IJH"], "company_id": ["X", "Y"], "weight_pct": [12, 80],
        }))
        observe(paths, "2020Q1", holdings, {(HELD, Q1): Return(0, Q1, "A")})
        equal = next(p for p in paths if p.strategy == "equal_purchases")
        self.assertEqual(equal.reviews[-1]["status"], "infeasible")
        self.assertEqual(equal.account.cash, 6000)

    def test_comparison_command_writes_matched_table_and_auditable_trades(self):
        dates = [snapshot("2019Q4"), snapshot("2020Q1")]
        rates = {(k, Q1): Return(0, Q1, "A") for k in (HELD, BUY)}
        temp = study_root(self)
        with patch("src.research.simulation.quarters", return_value=dates), \
                patch("src.research.simulation.load_matrix", side_effect=[matrix(12), matrix(13)]), \
                patch("src.research.simulation.open_history"), \
                patch("src.research.simulation.public_returns", return_value=rates), \
                redirect_stdout(StringIO()) as log:
            code = main(["research", "compare", "--portfolio-id", "broad_market",
                         "--cash-budget", "500", "--data-dir", str(temp)])
            self.assertEqual(code, 0)
            folder = temp / "results/research/strategies/2019Q4-2020Q1/broad_market"

            summary = read_report(folder / "summary.csv")
            self.assertEqual([r["strategy"] for r in summary], list(STRATEGIES))
            self.assertTrue(all(r["paths"] == "3" for r in summary))
            comparisons = read_report(folder / "comparison.csv")
            self.assertEqual(len(comparisons), 54)
            skipped = [r for r in comparisons if r["included"] == "False"]
            self.assertEqual(len(skipped), 36)
            self.assertTrue(all(r["exclusion_reason"] == "Incomplete opening purchase list" for r in skipped))
            self.assertEqual(len(read_report(folder / "reviews.csv")), 108)
            self.assertTrue(any(float(r["sale_usd"]) > 0 for r in read_report(folder / "trades.csv")))
            self.assertIn("buy_and_sell", log.getvalue())
