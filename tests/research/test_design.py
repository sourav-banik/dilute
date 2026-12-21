import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO

from src.cli import main
from src.data.common import write_csv
from src.research.coverage import quarters
from src.research.design import BASELINE, REFERENCES, Quarter, combinations, portfolios, purchase_lists
from tests.research.fixtures import read_report, study_root


def eligible_funds():
    return {identity: ticker for ticker, identity in BASELINE.items()}


def cases(eligible):
    quarter = Quarter("2025Q1", "2025-03-31", eligible)
    return list(combinations(quarter, portfolios(), purchase_lists(quarter)))


class DesignTests(unittest.TestCase):
    def test_fixed_unique_portfolios(self):
        recipes = portfolios()
        self.assertEqual(recipes, portfolios())
        self.assertEqual(len(recipes), 156)
        self.assertEqual(len({p.portfolio_id for p in recipes}), 156)
        self.assertEqual(len({frozenset(p.tickers) for p in recipes}), 156)
        self.assertEqual({p.portfolio_id: p.tickers for p in recipes[:6]}, REFERENCES)
        self.assertEqual(Counter(len(p.tickers) for p in recipes[6:]), {2: 50, 3: 50, 5: 50})
        for p in recipes:
            self.assertEqual(len(set(p.tickers)), len(p.tickers))
            self.assertTrue(set(p.tickers).issubset(BASELINE))
            self.assertAlmostEqual(p.weight_per_fund * len(p.tickers), 1)

    def test_complete_grid_and_nested_purchase_lists(self):
        funds = eligible_funds()
        funds["later_series", "later_class"] = "LATER"
        menus = purchase_lists(Quarter("2025Q1", "2025-03-31", funds))
        core, expanded, universe = [set(m.tickers) for m in menus]
        self.assertTrue(core < expanded < universe)
        self.assertIn("LATER", universe)
        self.assertTrue(all("LATER" not in p.tickers for p in portfolios()))
        rows = cases(funds)
        self.assertEqual(len(rows), 1404)
        self.assertFalse(any(row["reason"] for row in rows))
        self.assertEqual({r["company_cap"] for r in rows}, {0.05, 0.075, 0.10})
        keys = {(r["portfolio_id"], r["menu"], r["company_cap"]) for r in rows}
        self.assertEqual(len(keys), 1404)

    def test_missing_purchase_is_not_silently_removed(self):
        funds = eligible_funds()
        del funds[BASELINE["IWD"]]
        rows = [r for r in cases(funds) if r["portfolio_id"] == "broad_market"]
        for r in rows:
            expected = "missing purchases IWD" if r["menu"] == "expanded" else ""
            self.assertEqual(r["reason"], expected)

    def test_rename_follows_share_class_and_reused_ticker_does_not(self):
        funds = eligible_funds()
        funds[BASELINE["IWF"]] = "RENAMED"
        funds["other_series", "other_class"] = "IWF"
        growth = [r for r in cases(funds) if r["portfolio_id"] == "growth"]
        self.assertTrue(all(r["holding_tickers"] == "RENAMED" and not r["reason"] for r in growth))
        del funds[BASELINE["IWF"]]
        growth = [r for r in cases(funds) if r["portfolio_id"] == "growth"]
        self.assertEqual(len(growth), 9)
        self.assertTrue(all("missing holdings IWF" in r["reason"] for r in growth))


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = study_root(self)
        self.folder = self.root / "processed/validation"
        self.folder.mkdir(parents=True)
        sections = [
            dict(archive_period="2019Q4", decision_date="2019-12-31", status="complete",
                 eligible_classes=332, optimization_eligible=332, gap_reason=""),
            dict(archive_period="2020Q1", decision_date="2020-03-31", status="gap",
                 eligible_classes="", optimization_eligible="", gap_reason="Missing ETF screen"),
        ]
        self.rows = [
            dict(archive_period="2019Q4", decision_date="2019-12-31", ticker=ticker, series_id=sid,
                 class_id=cid, optimization_eligible=True)
            for ticker, (sid, cid) in BASELINE.items()
        ]
        write_csv(self.folder / "summary.csv", sections[0].keys(), sections)
        write_csv(self.folder / "classes.csv", self.rows[0].keys(), self.rows)

    def run_design(self, *options):
        with redirect_stdout(StringIO()):
            status = main(["research", "design", "--data-dir", str(self.root), *options])
        self.assertEqual(status, 0)
        return self.root / "results/research/design"

    def test_cli_keeps_whole_quarter_gap_separate(self):
        output = self.run_design() / "all"
        self.assertEqual(len(read_report(output / "portfolios.csv")), 156)
        self.assertEqual(len(read_report(output / "menus.csv")), 6)
        ready = read_report(output / "available.csv")
        gaps = read_report(output / "unavailable.csv")
        self.assertEqual(len(ready), 1404)
        self.assertEqual(len(gaps), 1404)
        self.assertTrue(all(r["archive_period"] == "2019Q4" and not r["reason"] for r in ready))
        self.assertTrue(all(r["archive_period"] == "2020Q1" and r["reason"] == "Missing ETF screen"
                            for r in gaps))
        summary = read_report(output / "summary.csv")
        self.assertEqual([(s["available"], s["unavailable"]) for s in summary], [("1404", "0"), ("0", "1404")])
        subset = self.run_design("--period", "2019q4") / "2019Q4"
        self.assertEqual(read_report(subset / "available.csv"), ready)
        self.assertEqual(read_report(subset / "unavailable.csv"), [])
        self.assertEqual((output / "portfolios.csv").read_bytes(), (subset / "portfolios.csv").read_bytes())

    def test_incomplete_or_duplicate_classes_block_the_quarter(self):
        for broken in (self.rows[:-1], self.rows[:-1] + [self.rows[0]]):
            write_csv(self.folder / "classes.csv", self.rows[0].keys(), broken)
            quarter, = quarters(self.root, "2019Q4")
            self.assertTrue(quarter.gap)
            self.assertEqual(quarter.eligible, {})

    def test_excluded_class_only_blocks_affected_cells(self):
        summary = read_report(self.folder / "summary.csv")[0]
        summary["optimization_eligible"] = 331
        write_csv(self.folder / "summary.csv", summary.keys(), [summary])
        for row in self.rows:
            if row["ticker"] == "IWD":
                row["optimization_eligible"] = False
        write_csv(self.folder / "classes.csv", self.rows[0].keys(), self.rows)
        folder = self.run_design() / "all"
        ready = read_report(folder / "available.csv")
        missing = read_report(folder / "unavailable.csv")
        self.assertTrue(ready and missing)
        self.assertEqual(len(ready) + len(missing), 1404)
        self.assertEqual({r["menu"] for r in ready}, {"core", "universe"})
        self.assertTrue(all("IWD" in r["reason"] for r in missing))
        self.assertTrue(all("IWD" not in r["tickers"].split("|") for r in read_report(folder / "menus.csv")))

    def test_calendar_gap_is_counted_without_a_manifest(self):
        sections = read_report(self.folder / "summary.csv")
        sections[-1].update(archive_period="2020Q2", decision_date="2020-06-30")
        write_csv(self.folder / "summary.csv", sections[0].keys(), sections)
        first, missing, last = quarters(self.root)
        self.assertEqual([first.period, missing.period, last.period], ["2019Q4", "2020Q1", "2020Q2"])
        self.assertEqual(missing.gap, "Missing validation summary")

    def test_missing_quarter_never_uses_a_later_screen(self):
        result = self.run_design("--period", "2021Q1") / "2021Q1"
        summary, = read_report(result / "summary.csv")
        self.assertEqual(summary["unavailable"], "1404")
        self.assertEqual(summary["gap_reason"], "Missing validation summary")
