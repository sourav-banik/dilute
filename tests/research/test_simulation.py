import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from src.cli import main
from src.research.design import Portfolio, Quarter, purchase_lists
from src.research.simulation import Simulation, annotate_breaches, run_simulation
from src.research.valuation import Account, Return, public_returns
from tests.data.company_fixture import CompanyFixture
from tests.research.fixtures import BUY, HELD, Q1, Q2, Q3, START, matrix, read_report, snapshot, study_root


def start_path(cash=3000, weight=9):
    account = Account(START, {HELD: 10000}, cash)
    path = Simulation(Portfolio("broad_market", ("IVV",)), "universe", 0.1, account)
    q = snapshot("2019Q4")
    path.review(q, purchase_lists(q)[-1], matrix(weight), {})
    return path


def review(path, period, rates, weight=12, name="IVV"):
    q = snapshot(period, name)
    path.review(q, purchase_lists(q)[-1], matrix(weight, name), rates)
    return path.reviews[-1]


class SimulationTests(unittest.TestCase):
    def test_one_quarter_reconciles_and_uses_new_balances_next_quarter(self):
        path = start_path()
        first = review(path, "2020Q1", {(HELD, Q1): Return(0.10, Q1, "A")})
        self.assertEqual(first["status"], "repaired")
        self.assertAlmostEqual(first["remaining_cash_usd"], 800)
        self.assertAlmostEqual(first["after_weight"], 0.1)
        result, details = path.account.reconcile(Q1)
        self.assertAlmostEqual(result["opening_invested_usd"], 10000)
        self.assertAlmostEqual(result["portfolio_gains_usd"], 1000)
        self.assertAlmostEqual(result["new_contributions_usd"], 2200)
        self.assertAlmostEqual(result["closing_invested_usd"], 13200)
        self.assertAlmostEqual(result["difference_usd"], 0)
        self.assertEqual(len(details), 2)
        second = review(path, "2020Q2", {(HELD, Q2): Return(0.1, Q2, "B"), (BUY, Q2): Return(0, Q2, "C")})
        self.assertAlmostEqual(second["observed_invested_usd"], 14300)
        self.assertAlmostEqual(second["contribution_usd"], 220)
        self.assertAlmostEqual(second["remaining_cash_usd"], 580)
        annotate_breaches(path.reviews)
        self.assertEqual(first["next_breach_date"], Q2)
        self.assertEqual(first["quarters_to_breach"], 1)
        self.assertEqual(first["next_breach_company_id"], "X")
        self.assertAlmostEqual(first["next_breach_excess_pp"], 100 * (1452 / 14300 - 0.1))
        self.assertEqual(second["follow_up"], "censored")
        self.assertEqual([t["ticker"] for t in path.trades], ["IJH", "IJH"])

    def test_delayed_report_never_backdates_a_trade(self):
        path = start_path()
        late = {(HELD, Q1): Return(0.1, date(2020, 5, 1), "R1")}
        march = review(path, "2020Q1", late)
        self.assertEqual(march["status"], "pending_returns")
        self.assertIsNone(march["breach"])
        self.assertFalse(path.trades)
        self.assertIsNone(path.account.reconcile(Q1)[0]["portfolio_gains_usd"])
        june = review(path, "2020Q2", late)
        self.assertEqual(june["marked_through"], Q1)
        self.assertEqual(path.trades[0]["review_date"], Q2)
        self.assertEqual(path.account.reconcile(Q1)[0]["observed_on"], Q2)
        self.assertEqual(path.account.reconcile(Q1)[0]["new_contributions_usd"], 0)
        september = review(path, "2020Q3", {(HELD, Q2): Return(-0.1, Q3, "R2")}, weight=8)
        self.assertAlmostEqual(september["observed_invested_usd"], 9900 + 2200)
        june_ledger, positions = path.account.reconcile(Q2)
        self.assertAlmostEqual(june_ledger["closing_invested_usd"], 12100)
        self.assertAlmostEqual(june_ledger["portfolio_gains_usd"], -1100)
        self.assertEqual(next(p for p in positions if p["class_id"] == BUY[1])["gain_usd"], 0)
        annotate_breaches(path.reviews)
        self.assertEqual(path.reviews[0]["next_breach_date"], Q2)
        self.assertEqual(path.reviews[0]["follow_up"], "observed_after_gap")
        self.assertEqual(path.reviews[0]["quarters_to_breach"], 2)
        self.assertIsNone(march["breach"])

    def test_opening_repair_participates_in_first_return_and_missing_class_blocks_mark(self):
        path = start_path(weight=12)
        self.assertAlmostEqual(path.account.cash, 1000)
        review(path, "2020Q1", {(HELD, Q1): Return(0.1, Q1, "A")})
        self.assertEqual(path.account.marked_through, START)
        review(path, "2020Q2", {(HELD, Q1): Return(0.1, Q1, "A"), (BUY, Q1): Return(-0.2, Q2, "B")})
        row, _ = path.account.reconcile(Q1)
        self.assertAlmostEqual(row["opening_invested_usd"], 12000)
        self.assertAlmostEqual(row["portfolio_gains_usd"], 600)
        self.assertAlmostEqual(row["closing_invested_usd"], 12600)

    def test_shortfall_preserves_reserve_and_unresolved_breach_is_not_a_new_episode(self):
        path = start_path(cash=500)
        first = review(path, "2020Q1", {(HELD, Q1): Return(0, Q1, "A")})
        self.assertEqual(first["status"], "insufficient_cash")
        self.assertAlmostEqual(first["shortfall_usd"], 1500)
        self.assertFalse(path.trades)
        self.assertEqual(path.account.cash, 500)
        review(path, "2020Q2", {(HELD, Q2): Return(0, Q2, "B")})
        annotate_breaches(path.reviews)
        self.assertEqual(path.reviews[0]["next_breach_date"], Q1)
        self.assertIsNone(first["next_breach_date"])

    def test_infeasible_breach_has_no_fictitious_trade(self):
        path = start_path()
        q = Quarter("2020Q1", Q1.isoformat(), {HELD: "IVV"})
        path.review(q, purchase_lists(q)[-1], matrix(12), {(HELD, Q1): Return(0, Q1, "A")})
        self.assertEqual(path.reviews[-1]["status"], "infeasible")
        self.assertIsNone(path.reviews[-1]["required_cash_usd"])
        self.assertEqual(path.account.cash, 3000)
        self.assertFalse(path.trades)

    def test_invalid_inputs(self):
        with self.assertRaisesRegex(ValueError, "date order"):
            review(start_path(), "2019Q4", {})
        for value, cash in ((0, 1000), (10000, -1), (10000, float("nan"))):
            with self.assertRaisesRegex(ValueError, "Starting value"):
                run_simulation(Path("."), None, None, None, value, cash)

    def test_class_survives_rename_but_ticker_reuse_is_unavailable(self):
        path = start_path()
        renamed = review(path, "2020Q1", {(HELD, Q1): Return(0, Q1, "A")}, weight=9, name="NEW")
        self.assertEqual(renamed["status"], "within_cap")
        q = Quarter("2020Q2", Q2.isoformat(), {("other", "other"): "IVV", BUY: "IJH"})
        path.review(q, purchase_lists(q)[-1], matrix(9), {(HELD, Q2): Return(0, Q2, "B")})
        self.assertEqual(path.reviews[-1]["status"], "unavailable")
        self.assertIsNone(path.reviews[-1]["before_weight"])

    def test_cli_writes_ledgers_for_all_policies_without_a_future_return_filter(self):
        root = study_root(self)
        dates = [snapshot("2019Q4"), snapshot("2020Q1"), snapshot("2020Q2")]
        with patch("src.research.simulation.quarters", return_value=dates), \
                patch("src.research.simulation.load_matrix", side_effect=[matrix(9), matrix(12), matrix(12)]), \
                patch("src.research.simulation.open_history"), \
                patch("src.research.simulation.public_returns", side_effect=[{}, {(HELD, Q1): Return(0.1, Q2, "A")}]), \
                redirect_stdout(StringIO()):
            status = main(["research", "simulate", "--from-period", "2019Q4", "--through-period", "2020Q2",
                           "--portfolio-id", "broad_market", "--cash-budget", "3000", "--data-dir", str(root)])
        self.assertEqual(status, 0)
        folder = root / "results/research/simulation/2019Q4-2020Q2/broad_market"

        self.assertEqual(len(read_report(folder / "reviews.csv")), 27)
        ledger = read_report(folder / "ledger.csv")
        self.assertEqual(len(ledger), 18)
        # The 7.5% universe path bought IJH at inception. Its missing return
        # leaves that path unsettled without cancelling the earlier trade.
        self.assertEqual(len(read_report(folder / "positions.csv")), 8)
        trades = read_report(folder / "trades.csv")
        self.assertEqual([t["review_date"] for t in trades], [START.isoformat(), Q2.isoformat()])
        unresolved = [row for row in ledger if row["menu"] == "universe"
                      and row["company_cap"] == "0.075" and row["quarter_end"] == Q1.isoformat()]
        self.assertEqual(unresolved[0]["status"], "unobserved")
        self.assertTrue(all(r["closing_invested_usd"] == "" for r in ledger
                            if r["quarter_end"] == Q2.isoformat()))


class ReturnVintageTests(CompanyFixture):
    def setUp(self):
        super().setUp()
        self.db.execute("""
            ALTER TABLE monthly_total_return ADD COLUMN monthly_total_return1 DECIMAL(18,6);
            ALTER TABLE monthly_total_return ADD COLUMN monthly_total_return2 DECIMAL(18,6);
            ALTER TABLE monthly_total_return ADD COLUMN monthly_total_return3 DECIMAL(18,6);
        """)

    def test_overlapping_report_without_held_class_keeps_month_ambiguous(self):
        self.db.execute("""
            INSERT INTO monthly_total_return VALUES ('2020Q1','B','C1',10,0,0);
            INSERT INTO filing_history SELECT * REPLACE ('D' AS accession_number,
                DATE '2020-01-31' AS holdings_date, DATE '2020-04-01' AS public_release_date)
            FROM filing_history WHERE accession_number='B';
            INSERT INTO monthly_total_return VALUES ('2020Q1','D','OTHER',5,5,5);
        """)
        start = date(2019, 9, 30)
        key = ("S1", "C1")
        self.assertAlmostEqual(public_returns(self.db, start, Q1, {key})[key, START].fraction, 0.1)
        self.assertNotIn((key, START), public_returns(self.db, start, Q2, {key}))

    def test_only_public_revisions_and_exact_share_class_are_used(self):
        self.db.execute("""
            INSERT INTO filing_history SELECT * REPLACE ('C' AS accession_number,
                DATE '2020-05-01' AS public_release_date, DATE '2020-05-01' AS filing_date, true AS is_amendment)
            FROM filing_history WHERE accession_number='B';
            INSERT INTO monthly_total_return VALUES
                ('2020Q1','B','C1',10,-10,0), ('2020Q1','B','OTHER',99,99,99),
                ('2020Q1','C','C1',5,0,0), ('2020Q1','C','C2',5,NULL,0);
        """)
        key = ("S1", "C1")
        start = date(2019, 9, 30)
        self.assertFalse(public_returns(self.db, start, START, {key}))
        first = public_returns(self.db, start, Q1, {key})
        self.assertAlmostEqual(first[key, START].fraction, -0.01)
        later = public_returns(self.db, start, Q2, {key, ("S1", "C2")})
        self.assertEqual(len(later), 1)
        self.assertAlmostEqual(later[key, START].fraction, 0.05)
        account = Account(start, {key: 10000}, 0)
        account.advance(Q1, first)
        account.advance(Q2, later)
        self.assertAlmostEqual(account.positions[key], 9900)
