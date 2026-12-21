import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from src.cli import PROGRAM, main
from src.data.commands import build_parser


class DataCommandTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_no_command_shows_help_without_running_stages(self):
        with patch("src.data.commands.run_command") as run:
            self.assertEqual(main(["data"]), 0)
        run.assert_not_called()
        self.assertIn("collect", self.output.getvalue())

    def test_project_default_and_explicit_data_root(self):
        with chdir(Path(__file__).resolve().parent):
            parser = build_parser(f"{PROGRAM} data")
            project_data = Path(__file__).resolve().parents[2] / "data"
            self.assertEqual(parser.parse_args(["history"]).data_dir, project_data)
            override = parser.parse_args(["history", "--data-dir", "custom"])
            self.assertEqual(override.data_dir, Path("custom"))

    def test_individual_build_options(self):
        with patch("src.data.process.process", return_value=1) as convert:
            self.assertEqual(main(["data", "process", "--data-dir", "local", "--period", "2020q1", "--repair"]), 1)
            convert.assert_called_once_with(Path("local"), "2020Q1", False, True)
        with patch("src.data.returns.build", return_value=0) as build:
            self.assertEqual(main(["data", "returns", "--data-dir", "local", "--through", "2020-12-31"]), 0)
            build.assert_called_once_with(Path("local"), None, date(2020, 12, 31))

    def test_invalid_options_are_rejected_before_running(self):
        for argv in (
            ["history", "--series-id", "S1"],
            ["process", "--force", "--repair"],
            ["universe", "--period", "2020Q5"],
            ["companies", "--as-of", "2020-12-31", "--ticker", "ABC", "--series-id", "S1"],
            ["trace"],
        ):
            with self.subTest(argv=argv), redirect_stderr(StringIO()), patch("src.data.commands.run_command") as run:
                with self.assertRaises(SystemExit) as error:
                    main(["data", *argv])
                self.assertEqual(error.exception.code, 2)
                run.assert_not_called()

    def test_history_lookup_preserves_command_options(self):
        with patch("src.data.history.lookup") as lookup:
            status = main(["data", "history", "--as-of", "2019-11-27", "--series-id", "s1",
                           "--data-dir", "local data"])
        self.assertEqual(status, 0)
        lookup.assert_called_once_with(Path("local data"), date(2019, 11, 27), "S1")

    def test_full_pipeline_stage_order(self):
        with patch("src.data.commands.run_command", return_value=0) as run:
            self.assertEqual(main(["data", "all"]), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         ["collect", "process", "universe", "history", "returns"])

    def test_gap_stops_pipeline(self):
        with patch("src.data.commands.run_command", side_effect=[0, 1]) as run:
            self.assertEqual(main(["data", "all"]), 1)
        self.assertEqual([call.args[0] for call in run.call_args_list], ["collect", "process"])
        self.assertIn("Stopped at process", self.output.getvalue())
