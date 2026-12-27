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

    def test_the_layout_is_the_program_s(self):
        # what follows `--` ends the alternative, not the line
        usage = "run -- PROGRAM | attach NAME"
        self.assertEqual(synopsis_lost("  prog run [options] -- PROGRAM | prog attach NAME\n", usage), [])
        self.assertEqual(synopsis_lost("  prog run -- PROGRAM [options] | prog attach NAME\n", usage), ["run -- PROGRAM"])
        # a folded line: its continuation is indented deeper, and what follows the synopsis may be too
        folded = "USAGE\n  prog create NAME LEVEL\n      [options] [-- PROGRAM\n      [ARG...]]\n\nOPTIONS\n  --cwd PATH\n"
        self.assertEqual(synopsis_lost(folded, "create NAME LEVEL [--cwd PATH] [-- PROGRAM [ARG...]]"), [])
        self.assertEqual(synopsis_lost("create NAME\n      [-- PROGRAM [ARG...]]\n  --cwd  Where.\n",
                                       "create NAME [--cwd PATH] [-- PROGRAM [ARG...]]"), [])
        # a line that is no deeper continues nothing, and a blank line ends a fold
        for text in ("  create NAME\n  [-- PROGRAM [ARG...]]\n", "  create NAME\n\n      [-- PROGRAM [ARG...]]\n"):
            self.assertEqual(synopsis_lost(text, "create NAME [-- PROGRAM [ARG...]]"), ["create NAME [-- PROGRAM [ARG...]]"])

    def test_a_help_that_summarizes_its_options_or_folds_its_line_passes(self):
        for form, lines in (("short", ["probe [options] [-- PROGRAM [ARG...]]"]),
                            ("folded", ["probe [--cwd", "      PATH] [-- PROGRAM [ARG...]]"])):
            with self.subTest(form=form):
                program = FixtureProgram()
                program.env["CONFORMANT_HELP"] = form
                self.assertEqual(program.run("help", "probe").stdout.splitlines()[:len(lines)], lines)
                self.assertEqual(program.run("probe", "--help").stdout.splitlines()[:len(lines)], lines)
                report = run_kit(program)
                self.assertTrue(report.passed, [check for check in report.checks if check["passed"] is False])
                self.assertTrue(any(check["name"].startswith("probe: --help keeps") for check in report.checks))


if __name__ == "__main__":
    unittest.main()
