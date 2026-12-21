import csv
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from src.cli import main
from src.data import history, returns
from src.data.catalog import Record
from src.data.collect import save_manifest
from src.data.eligibility import categories, screen
from src.data.nport import TABLES, open_history
from src.data.process import process_archive
from src.data.universe import build, evaluate, summarize


def portfolio(**overrides):
    return dict({
        "series_id": "S1", "filing_name": "Index Fund", "class_ids": ["C1"],
        "filing_date": date(2019, 11, 25), "report_date": date(2019, 9, 30),
        "net_assets": 100, "positions": 10, "missing_values": 0, "short_positions": 0,
        "unsupported_derivatives": 0, "futures_pct": 0, "direct_pct": 99, "us_pct": 98,
        "nested_pct": 0, "other_pct": 0,
    }, **overrides)


def share(**overrides):
    return dict({
        "ticker": "AAA", "series_id": "S1", "class_id": "C1",
        "series_name": "Index Fund", "class_name": "ETF Shares", "entity_name": "Trust",
    }, **overrides)


class EligibilityTests(unittest.TestCase):
    def test_strategy_and_exposure_gates(self):
        for name, changes, reason in [
            ("ProShares UltraPro QQQ", {}, "leveraged_strategy"),
            ("Daily 2X Fund", {}, "leveraged_strategy"),
            ("Daily Bear 3X ETF", {}, "inverse_or_short_strategy"),
            ("Inverse ETF", {}, "inverse_or_short_strategy"),
            ("Covered Call ETF", {}, "complex_strategy"),
            ("Global Equity", {}, "non_us_mandate"),
            ("Fund", {"positions": 0}, "missing_holdings"),
            ("Fund", {"missing_values": 1}, "missing_position_value"),
            ("Fund", {"short_positions": 1}, "short_positions"),
            ("Fund", {"unsupported_derivatives": 1}, "unmeasured_derivatives"),
            ("Fund", {"futures_pct": 3}, "material_futures"),
            ("Fund", {"nested_pct": 3}, "material_nested_funds"),
            ("Fund", {"direct_pct": 104}, "excess_equity_exposure"),
            ("Fund", {"direct_pct": 90}, "insufficient_direct_equity"),
            ("Fund", {"us_pct": 79}, "insufficient_us_equity"),
            ("Fund", {"other_pct": 6}, "material_unmeasured_exposure"),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(screen(name, portfolio(**changes)), reason)
        self.assertEqual(screen("Equity ETF", portfolio(us_pct=80, direct_pct=95, futures_pct=2)), "")
        self.assertEqual(screen("Global X U.S. Technology ETF", portfolio()), "")

    def test_tags_and_ambiguous_links(self):
        tags = categories("S&P 500 Equal Weight Small-Cap Value Technology ETF")
        self.assertTrue(all(tags.values()))
        rows = evaluate([share(), share(class_id="C2")], [portfolio()], {})
        self.assertEqual({r["reason"] for r in rows}, {"ambiguous_ticker_mapping"})
        rows = evaluate([share(class_id="C2")], [portfolio()], {})
        self.assertEqual(rows[0]["reason"], "class_not_in_filing")
        self.assertEqual(summarize(rows)["eligible_tickers"], 0)

    def test_target_never_limits_or_pads_counts(self):
        shares = [share(ticker=f"A{i}", series_id=f"S{i}", class_id=f"C{i}") for i in range(105)]
        filings = [portfolio(series_id=f"S{i}", class_ids=[f"C{i}"]) for i in range(105)]
        self.assertEqual(summarize(evaluate(shares, filings, {}))["eligible_tickers"], 105)

    def test_class_evidence_does_not_transfer_to_siblings(self):
        rows = evaluate(
            [share(), share(class_id="C2", ticker="ABC", class_name="Investor Shares")],
            [portfolio(class_ids=["C1", "C2"])], {},
        )
        self.assertEqual([r["reason"] for r in rows], ["", "unconfirmed_etf_class"])

    def test_reused_ticker_is_resolved_per_snapshot(self):
        old = evaluate([share()], [portfolio()], {})
        new = evaluate([share(series_id="S2", class_id="C2")],
                       [portfolio(series_id="S2", class_ids=["C2"])], {})
        self.assertEqual(old[0]["series_id"], "S1")
        self.assertEqual(new[0]["series_id"], "S2")
        self.assertEqual([old[0]["status"], new[0]["status"]], ["eligible", "eligible"])


class UniverseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.output = self.root / "processed/universe"
        self.archive = self.root / "sec/nport/2020Q2.zip"
        self.archive.parent.mkdir(parents=True)
        classes = self.root / "sec/series_class"
        classes.mkdir()
        for year, symbol in [(2019, "OLD"), (2020, "NEW")]:
            (classes / f"{year}.csv").write_text(
                "Entity Name,Series ID,Class ID,Class Ticker,Series Name,Class Name\n"
                f"Trust,S1,C1,{symbol},Small Cap Value Index,ETF Shares\n"
                "Trust,S1,C2,MUTUX,Small Cap Value Index,Investor Shares\n"
                "Trust,S2,C3,EXC,Example Sector ETF,Example Sector ETF\n"
                "Trust,S4,C4,BAD,Example ETF,Example ETF\n", encoding="utf-8",
            )
        tables = {table: [] for table in TABLES}
        for num, sid, cid in [(1, "S1", "C1"), (2, "S1", "C1"), (3, "S2", "C3"), (4, "S3", "C5")]:
            acc = {"ACCESSION_NUMBER": f"A{num}"}
            tables["SUBMISSION"].append(dict(
                **acc, SUB_TYPE="NPORT-P/A" if num == 2 else "NPORT-P",
                REPORT_DATE="2020-03-31", FILING_DATE=f"2020-05-0{num}",
            ))
            tables["FUND_REPORTED_INFO"].append(dict(
                **acc, NET_ASSETS="100", SERIES_ID=sid,
                SERIES_NAME="Recent ETF" if sid == "S3" else "Index Fund",
            ))
            tables["MONTHLY_TOTAL_RETURN"].append(dict(**acc, CLASS_ID=cid))
            tables["FUND_REPORTED_HOLDING"].append(dict(
                **acc, HOLDING_ID=f"H{num}", CURRENCY_CODE="USD", ASSET_CAT="EC",
                PAYOFF_PROFILE="Long", ISSUER_TYPE="CORP", ISSUER_CUSIP="000123456",
                INVESTMENT_COUNTRY="US", CURRENCY_VALUE="99" if num != 1 else "90",
            ))
        tables["MONTHLY_TOTAL_RETURN"].append(dict(ACCESSION_NUMBER="A2", CLASS_ID="C2"))
        for num in (2, 3):
            tables["FUND_REPORTED_HOLDING"].append(dict(
                ACCESSION_NUMBER=f"A{num}", HOLDING_ID=f"F{num}", CURRENCY_VALUE="0.01",
                DERIVATIVE_CAT="FUT", ASSET_CAT="DE", PAYOFF_PROFILE="N/A",
            ))
        with ZipFile(self.archive, "w") as z:
            for table, fields in TABLES.items():
                lines = ["\t".join(fields)]
                lines.extend("\t".join(row.get(c, "") for c in fields) for row in tables[table])
                z.writestr(f"{table}.tsv", "\n".join(lines) + "\n")
            z.writestr("FUT_FWD_NONFOREIGNCUR_CONTRACT.tsv",
                       "HOLDING_ID\tPAYOFF_PROFILE\tCURRENCY_CODE\tNOTIONAL_AMOUNT\n"
                       "F2\tLong\tUSD\t1\nF3\tLong\tUSD\t50\n")
        process_archive(self.archive, self.root / "processed/nport/2020Q2")

    def read(self, name):
        with (self.output / name).open(encoding="utf-8", newline="") as source:
            return list(csv.DictReader(source))

    def test_pipeline_from_local_sec_files(self):
        release = Record("nport", "2020Q2", "", "nport/2020Q2.zip",
                         "downloaded", "", self.archive.stat().st_size)
        save_manifest(self.root / "sec/manifest.csv", [release])
        with patch("src.data.collect.collect", return_value=0) as collect:
            status = main(["data", "all", "--data-dir", str(self.root), "--user-agent", "Test a@example.com"])
        self.assertEqual(status, 0, self.log.getvalue())
        self.assertEqual(collect.call_args.args[1].user_agent, "Test a@example.com")
        with (self.root / "processed/returns/coverage.csv").open(newline="") as source:
            row, = csv.DictReader(source)
        self.assertEqual(row["archive_period"], "2020Q2")
        self.assertEqual(row["eligible_classes"], "1")

    def test_dated_mapping_latest_amendment_and_futures(self):
        self.assertEqual(build(self.root), 0, self.log.getvalue())
        report, = self.read("summary.csv")
        self.assertEqual(report["snapshot_date"], "2019-07-09")
        self.assertEqual(report["eligible_tickers"], "1")
        self.assertEqual(report["excluded"], "3")
        rows = {r["ticker"]: r for r in self.read("2020Q2.csv")}
        self.assertNotIn("NEW", rows)
        self.assertNotIn("MUTUX", rows)
        self.assertEqual(rows["OLD"]["class_id"], "C1")
        self.assertEqual(rows["OLD"]["accession"], "A2")
        self.assertEqual(float(rows["OLD"]["direct_pct"]), 99)
        self.assertEqual(rows["EXC"]["reason"], "material_futures")
        self.assertEqual(rows["BAD"]["reason"], "no_filing_in_period")
        self.assertEqual(rows[""]["reason"], "no_dated_class_mapping")
        self.assertEqual(sum(int(r["count"]) for r in self.read("exclusions.csv")), 3)

    def test_release_override_prevents_private_amendment_displacing_original(self):
        path = self.root / "sec/public_releases.csv"
        for published in ("2020-07-31", ""):
            path.write_text(f"accession_number,public_release_date\nA2,{published}\n")
            self.assertEqual(build(self.root), 0)
            row = next(r for r in self.read("2020Q2.csv") if r["ticker"] == "OLD")
            self.assertEqual(row["accession"], "A1")
            self.assertEqual(row["reason"], "insufficient_direct_equity")

    def test_failed_refresh_cannot_publish_stale_eligibility(self):
        self.assertEqual(build(self.root), 0)
        self.assertEqual(history.build(self.root), 0)
        (self.root / "sec/series_class/2019.csv").rename(self.root / "old.csv")
        self.assertEqual(build(self.root, "2020Q2"), 1)
        with self.assertRaisesRegex(ValueError, "out of date"):
            self.enterContext(open_history(self.root))
        self.assertEqual(history.build(self.root), 1)
        with open_history(self.root) as db:
            self.assertEqual(db.execute("FROM eligible_as_of('2020-06-30')").fetchall(), [])
        self.assertEqual(returns.build(self.root), 1)
        self.assertIn("gap", (self.root / "processed/returns/coverage.csv").read_text())

    def test_screen_becomes_stale_after_override_changes(self):
        self.assertEqual(build(self.root), 0)
        (self.root / "sec/public_releases.csv").write_text(
            "accession_number,public_release_date\nA2,2020-07-31\n")
        self.assertEqual(history.build(self.root), 1)
        self.assertIn("inputs changed", self.log.getvalue())
        self.assertEqual(build(self.root), 0)
        self.assertEqual(history.build(self.root), 0)

    def test_missing_raw_inputs_preserve_existing_screen(self):
        self.assertEqual(build(self.root), 0)
        original = (self.output / "summary.csv").read_bytes()
        (self.root / "sec").rename(self.root / "offline")
        with self.assertRaisesRegex(ValueError, "No SEC class files"):
            build(self.root)
        self.assertEqual((self.output / "summary.csv").read_bytes(), original)

    def test_unavailable_futures_and_missing_quarter(self):
        self.archive.unlink()
        self.assertEqual(build(self.root, "2020Q2"), 0, self.log.getvalue())
        rows = {r["ticker"]: r for r in self.read("2020Q2.csv")}
        self.assertEqual(rows["OLD"]["reason"], "unmeasured_derivatives")
        self.assertEqual(build(self.root, "2020Q3"), 1)
        report, = self.read("summary-2020Q3.csv")
        self.assertEqual(report["status"], "gap")
        self.assertEqual(report["eligible_tickers"], "")
