# SPDX-License-Identifier: MPL-2.0
"""What the help keeps of a synopsis (section 6): the reading of the kit, and the fixture's two forms."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "conformance"))
from run import run_kit, synopsis_kept, synopsis_lost  # noqa: E402
from support import FixtureProgram  # noqa: E402

USAGE = "create [--cwd PATH] [-- PROGRAM [ARG...]]"


class HelpSynopsisTest(unittest.TestCase):
    def test_what_stays(self):
        for usage, kept in ((USAGE, [["create", "[--", "PROGRAM", "[ARG...]]"]]),
                            ("help [COMMAND_ID] | --help", [["help", "[COMMAND_ID]"], ["--help"]]),
                            ("limits TARGET [REF] [COUNT...] [--lenient|--strict] [--paired-a --paired-b]",
                             [["limits", "TARGET", "[REF]", "[COUNT...]"]]),
                            # a required option is no bracketed group, and `[--]` names no option
                            ("sign --key KEY [--] FILE", [["sign", "--key", "KEY", "[--]", "FILE"]]),
                            ("tool -- ARGS...", [["tool", "--", "ARGS..."]])):
            with self.subTest(usage=usage):
                self.assertEqual(synopsis_kept(usage), kept)

    def test_the_lines_a_help_may_and_may_not_show(self):
        for line, lost in (("create [options] [-- PROGRAM [ARG...]]", False),
                           ("create [--cwd PATH] [-- PROGRAM [ARG...]]", False),
                           ("Usage: cx create [OPTIONS] [-- PROGRAM [ARG...]]", False),
                           ("create [options]", True),
                           # nothing after `--` is an option
                           ("create [-- PROGRAM [ARG...]] [options]", True),
                           ("create [-- [ARG...] PROGRAM]", True)):
            with self.subTest(line=line):
                self.assertEqual(bool(synopsis_lost(f"USAGE\n  {line}\n\nOPERANDS\n  PROGRAM  A program.\n", USAGE)), lost)
        # each alternative on a line of its own, or all on one
        for text in ("help [COMMAND_ID] | --help\n", "help [COMMAND_ID]\n--help\n"):
            self.assertEqual(synopsis_lost(text, "help [COMMAND_ID] | --help"), [])
        self.assertEqual(synopsis_lost("help\n[COMMAND_ID]\n", "help [COMMAND_ID] | --help"), ["help [COMMAND_ID]", "--help"])

    def test_a_help_that_summarizes_its_options_passes(self):
        program = FixtureProgram()
        program.env["CONFORMANT_HELP"] = "short"
        self.assertEqual(program.run("help", "probe").stdout.splitlines()[0], "probe [options] [-- PROGRAM [ARG...]]")
        self.assertEqual(program.run("probe", "--help").stdout.splitlines()[0], "probe [options] [-- PROGRAM [ARG...]]")
        report = run_kit(program)
        self.assertTrue(report.passed, [check for check in report.checks if check["passed"] is False])
        self.assertTrue(any(check["name"].startswith("probe: --help keeps") for check in report.checks))


if __name__ == "__main__":
    unittest.main()
