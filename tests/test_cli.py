import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from src.cli import main
from src.inputs import portfolio_balances


class CommandRoutingTests(unittest.TestCase):
    def test_root_help_lists_commands(self):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main([]), 0)
        self.assertIn("full-universe", output.getvalue())

    def test_nested_help_uses_the_invoked_command(self):
        result = subprocess.run([sys.executable, "-m", "src.cli", "data", "process", "--help"],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("python -m src.cli data process", result.stdout)
        self.assertIn("--repair", result.stdout)

    def test_data_pipeline_starts_at_requested_stage(self):
        with patch("src.data.commands.run_command", return_value=0) as run, redirect_stdout(StringIO()):
            self.assertEqual(main(["data", "all", "--from-stage", "history"]), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list], ["history", "returns"])

    def test_portfolio_and_data_validation_are_separate(self):
        with patch("src.data.validation.build", return_value=0) as validate:
            self.assertEqual(main(["data", "validate", "--period", "2022Q1", "--data-dir", "local"]), 0)
            validate.assert_called_once_with(Path("local"), "2022Q1")
        with patch("pathlib.Path.open", return_value=StringIO("ticker,value_usd\nAAA,1000\n")), \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["validate", "--portfolio", "p.csv", "--analysis-date", "2025-03-31",
                                   "--eligible-tickers", "BBB", "--company-cap", "0.1", "--cash-budget", "0"]), 0)
        self.assertIn("Portfolio total: $1,000.00", output.getvalue())

    def test_legacy_modes_still_select_the_correct_command(self):
        for name in ("exposure", "optimize", "stress", "full-universe"):
            with self.subTest(name=name), patch("src.cli._run_portfolio", return_value=0) as run:
                self.assertEqual(main(["--portfolio", "p.csv", "--" + name]), 0)
                run.assert_called_once_with(name, ["--portfolio", "p.csv"])

    def test_invalid_command_combinations_are_rejected(self):
        common = ["--portfolio", "p.csv", "--analysis-date", "2025-03-31", "--company-cap", "0.10"]
        for args in (["data", "unknown"], ["optimize", *common],
                     ["full-universe", *common, "--eligible-tickers", "AAA"],
                     ["stress", *common, "--eligible-tickers", "AAA", "--top-companies", "0"]):
            with self.subTest(args=args), redirect_stderr(StringIO()), patch("pathlib.Path.open") as opened:
                with self.assertRaises(SystemExit) as error:
                    main(args)
                self.assertEqual(error.exception.code, 2)
                opened.assert_not_called()


class PortfolioTests(unittest.TestCase):
    def test_repeated_tickers_preserve_cents(self):
        source = StringIO("ticker,value_usd\n vti ,0.10\nVTI,0.20\n")
        self.assertEqual(portfolio_balances(source), {"VTI": Decimal("0.30")})

    def test_invalid_portfolios(self):
        for csv_text, message in [
            ("ticker,price\nVTI,3000", "ticker and value_usd"),
            ("ticker,value_usd\nVTI,0", "positive position"),
            ("ticker,value_usd\n,3000", "ticker symbol"),
            ("ticker,value_usd\nVTI,NaN", "value_usd"),
            ("ticker,value_usd\nVTI,1.005", "whole number of cents"),
            ("ticker,value_usd\nVTI," + "9" * 30, "too large"),
            ("ticker,value_usd\nVTI,3,000", "number of fields"),
        ]:
            with self.subTest(csv_text=csv_text), self.assertRaisesRegex(ValueError, message):
                portfolio_balances(StringIO(csv_text))


class CliTests(unittest.TestCase):
    def validate(self, rows="VTI,3000\nVOO,7000", cap="0.10", budget="2000", date="2025-03-31"):
        csv = StringIO(f"ticker,value_usd\n{rows}\n")
        with patch("pathlib.Path.open", return_value=csv):
            return main(["validate", "--portfolio", "p.csv", "--analysis-date", date,
                         "--eligible-tickers", "VTI", "RSP", "--company-cap", cap, "--cash-budget", budget])

    def test_starting_total_excludes_budget(self):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(self.validate(), 0)
        for value in ("Portfolio total: $10,000.00", "Analysis date: 2025-03-31",
                      "Eligible purchases: VTI, RSP", "Company cap: 10%", "Cash budget: $2,000.00"):
            self.assertIn(value, output.getvalue())

    def test_invalid_inputs(self):
        for inputs, message in [
            ({"rows": "VTI,3000\nVOO,-1"}, "line 3 - value_usd cannot be negative"),
            ({"cap": "0"}, "Company cap"),
            ({"cap": "1.01"}, "Company cap"),
            ({"cap": "NaN"}, "Company cap"),
            ({"date": "2025-02-29"}, "Analysis date"),
            ({"budget": "-1"}, "Cash budget cannot be negative"),
        ]:
            with self.subTest(inputs=inputs), redirect_stderr(StringIO()) as error:
                with self.assertRaises(SystemExit) as exit_status:
                    self.validate(**inputs)
                self.assertEqual(exit_status.exception.code, 2)
                self.assertIn(message, error.getvalue())

    def test_full_cap_and_zero_budget(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(self.validate(cap="1", budget="0"), 0)
