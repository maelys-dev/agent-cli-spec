# SPDX-License-Identifier: MPL-2.0
"""Tests of the conformance kit: the validator, the schemas on the example
contract, the kit on a conformant fixture and on deliberately broken ones."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "conformance"))
from validate import validate  # noqa: E402
from run import run_kit  # noqa: E402
from support import FixtureProgram  # noqa: E402

KIT = ROOT / "conformance" / "run.py"
FIXTURE = ROOT / "tests" / "fixtures" / "conformant.py"
SCHEMAS = {name: json.loads((ROOT / "schemas" / f"{name}.json").read_text()) for name in ("describe", "envelope", "version", "records")}


def kit(*arguments: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(KIT), *arguments], env={**os.environ, **(env or {})}, check=False,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class ValidatorTest(unittest.TestCase):
    def test_types_and_members(self) -> None:
        schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": "integer", "minimum": 1}},
                  "patternProperties": {"^x-": {}}, "additionalProperties": False}
        self.assertEqual(validate({"a": 1, "x-extra": [1]}, schema), [])
        self.assertEqual([issue.message for issue in validate({"a": 0}, schema)], ["0 is below 1"])
        self.assertIn("missing member 'a'", repr(validate({}, schema)))
        self.assertIn("member not allowed", repr(validate({"a": 1, "b": 2}, schema)))
        self.assertIn("expected integer", repr(validate({"a": True}, schema)))

    def test_ref_enum_const_oneof(self) -> None:
        schema = {"oneOf": [{"$ref": "#/definitions/yes"}, {"$ref": "#/definitions/no"}],
                  "definitions": {"yes": {"type": "object", "properties": {"ok": {"const": True}}, "required": ["ok"]},
                                  "no": {"type": "object", "properties": {"ok": {"const": False}}, "required": ["ok"]}}}
        self.assertEqual(validate({"ok": True}, schema), [])
        self.assertTrue(validate({"ok": "maybe"}, schema))
        self.assertTrue(validate("x", {"enum": ["a", "b"]}))
        self.assertTrue(validate([1, "a"], {"type": "array", "items": {"type": "integer"}}))

    def test_example_contract_matches_the_descriptor_schema(self) -> None:
        # maelys-cli's committed contract (its docs/cli-contract.json at v0.6.5): the catalogs of two real
        # programs, held against the schema so that a rule added here is tried on declarations nobody wrote for it.
        example = json.loads((ROOT / "examples" / "maelys-cli.contract.json").read_text())
        for program in example["programs"].values():
            document = {**program, "version": "0.0.0", "framework": "example"}
            self.assertEqual(validate(document, SCHEMAS["describe"]), [], program["program"])

    def test_envelope_schema(self) -> None:
        success = {"schemaVersion": 2, "contract": "agent-cli/v2", "command": "x", "ok": True, "exitCode": 0, "data": {}}
        failure = {"schemaVersion": 2, "contract": "agent-cli/v2", "command": "x", "ok": False, "exitCode": 1,
                   "error": {"code": "NOT_FOUND", "message": "m", "hint": "h", "issues": [{"code": "c", "message": "m", "path": "a.b"}]}}
        self.assertEqual(validate(success, SCHEMAS["envelope"]), [])
        self.assertEqual(validate(failure, SCHEMAS["envelope"]), [])
        self.assertTrue(validate({**success, "ok": False}, SCHEMAS["envelope"]))
        self.assertTrue(validate({**failure, "exitCode": 0}, SCHEMAS["envelope"]))
        self.assertTrue(validate({**success, "extra": 1}, SCHEMAS["envelope"]))

    def test_filtered_summary_schema(self) -> None:
        example = json.loads((ROOT / "examples" / "maelys-cli.contract.json").read_text())
        document = {**example["programs"]["maelys"], "version": "0.0.0", "framework": "example",
                    "kind": "summary", "filter": {"kind": "command-prefix", "value": "agents"}}
        document.pop("globalOptions", None)
        document.pop("invariants", None)
        document.pop("output", None)
        document["commands"] = [
            {key: value for key, value in command.items() if key not in ("outputSchema", "exitCodes", "examples")}
            for command in document["commands"]
            if command["id"] == "agents" or command["id"].startswith("agents.")
        ]
        self.assertTrue(document["commands"], "the example must contain the agents namespace")
        self.assertEqual(validate(document, SCHEMAS["describe"]), [])
        self.assertTrue(validate({**document, "filter": {"kind": "command-prefix", "value": "agents."}},
                                 SCHEMAS["describe"]))
        self.assertTrue(validate({**document, "filter": {"kind": "command-prefix", "value": "Agents"}},
                                 SCHEMAS["describe"]))

    def test_what_a_descriptor_may_not_declare(self) -> None:
        """An identifier is segments separated by single dots and is never `unknown`; `preview`, `apply` and
        `commit` live in a transaction only; `passthrough` goes with `external`."""
        reference = json.loads((ROOT / "examples" / "reference.describe.json").read_text())
        self.assertEqual(validate(reference, SCHEMAS["describe"]), [])

        def with_first(**members) -> list:
            first = {**reference["commands"][0], **members}
            return validate({**reference, "commands": [first, *reference["commands"][1:]]}, SCHEMAS["describe"])
        for identifier in ("note.write", "a", "a-b.c2", "a.2b"):
            self.assertEqual(with_first(id=identifier), [], identifier)
        for identifier in ("unknown", "note.", "note..write", ".note", "2a", "Note", "a_b", "a.-b"):
            self.assertTrue(with_first(id=identifier), identifier)
        for effect in ("preview", "apply", "commit"):
            self.assertTrue(with_first(effect=effect), effect)
        self.assertEqual(with_first(effect={"plan": "preview", "apply": "commit"}), [])
        reading = reference["commands"][0]
        self.assertTrue(with_first(input={**reading["input"], "passthrough": True}))
        delegate = next(command for command in reference["commands"] if command["external"])
        self.assertTrue(delegate["input"]["passthrough"])

    def test_hidden_option_schema(self) -> None:
        example = json.loads((ROOT / "examples" / "maelys-cli.contract.json").read_text())
        document = {**example["programs"]["maelys"], "version": "0.0.0", "framework": "example", "kind": "catalog"}
        options = document["commands"][0]["input"]["options"]
        hidden = {"long": "--trace", "required": False, "repeatable": False, "summary": "Trace.",
                  "requires": [], "conflictsWith": [], "hidden": True}
        document["commands"][0]["input"]["options"] = [*options, hidden]
        self.assertEqual(validate(document, SCHEMAS["describe"]), [])
        document["commands"][0]["input"]["options"] = [*options, {**hidden, "hidden": "yes"}]
        self.assertTrue(validate(document, SCHEMAS["describe"]))


class CoverageTest(unittest.TestCase):
    """A member no document carries is a member no test has ever judged: hold the fixture
    to every member name and every enumerated value schemas/describe.json allows."""

    def collected(self):
        program = FixtureProgram()
        names, values = set(), set()
        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    names.add(key)
                    if isinstance(value, str):
                        values.add(value)
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        # the reference fixture, and its variant that declares a default command
        for program in (program, FixtureProgram(default="limits")):
            for arguments in (("describe",), ("describe", "--summary"), ("describe", "--summary", "--prefix", "note"),
                              ("describe", "limits")):
                body = json.loads(program.run(*arguments, "--json").stdout)
                self.assertTrue(body["ok"], arguments)
                walk(body["data"])
        return names, values

    def expected(self):
        names, values = set(), set()
        def walk(node, forbidden=False):
            if not isinstance(node, dict):
                return
            for name, child in node.get("properties", {}).items():
                names.add(name)
                walk(child, forbidden)
            for child in node.get("definitions", {}).values():
                walk(child, forbidden)
            for key in ("items", "additionalProperties", "not", "if", "then", "else"):
                if isinstance(node.get(key), dict):
                    walk(node[key], forbidden or key == "not")
            for key in ("oneOf", "anyOf", "allOf"):
                for child in node.get(key, []):
                    walk(child, forbidden)
            if forbidden:
                return  # a value the schema forbids (`unknown` as an identifier) is not one a document carries
            values.update(item for item in node.get("enum", []) if isinstance(item, str))
            if isinstance(node.get("const"), str):
                values.add(node["const"])
        walk(SCHEMAS["describe"])
        return names, values

    def test_an_operand_describes_its_value_as_an_argument_does(self) -> None:
        """The schema was narrower than the text: an operand could carry a `digest` kind and
        not the `algorithms` section 3 says that kind declares. The two definitions agree now,
        and this holds them together."""
        definitions = SCHEMAS["describe"]["definitions"]
        value = {"type", "choices", "minimum", "maximum", "algorithms", "digits", "pattern"}
        self.assertEqual(value & set(definitions["operand"]["properties"]),
                         value & set(definitions["argument"]["properties"]))

    def test_the_committed_reference_is_the_fixture_output(self) -> None:
        """examples/reference.describe.json ships in the archive; regenerate it with
        `python3 tests/fixtures/conformant.py describe --json` when the fixture changes."""
        catalog = json.loads(FixtureProgram().run("describe", "--json").stdout)["data"]
        committed = json.loads((ROOT / "examples" / "reference.describe.json").read_text())
        self.assertEqual(committed, catalog)
        self.assertEqual(validate(committed, SCHEMAS["describe"]), [])
        # examples/default-command.describe.json: the same catalog declaring a default command, regenerated with
        # `CONFORMANT_DEFAULT=limits python3 tests/fixtures/conformant.py describe --json`
        declaring = json.loads(FixtureProgram(default="limits").run("describe", "--json").stdout)["data"]
        committed = json.loads((ROOT / "examples" / "default-command.describe.json").read_text())
        self.assertEqual(committed, declaring)
        self.assertEqual(validate(committed, SCHEMAS["describe"]), [])
        self.assertEqual({key: value for key, value in committed.items() if key != "defaultCommand"}, catalog)

    def test_the_fixture_carries_every_member_the_schema_allows(self) -> None:
        present, _ = self.collected()
        missing, _ = self.expected()
        self.assertEqual(sorted(missing - present), [])

    def test_the_fixture_carries_every_enumerated_value(self) -> None:
        _, present = self.collected()
        _, missing = self.expected()
        self.assertEqual(sorted(missing - present), [])


class KitTest(unittest.TestCase):
    def test_conformant_fixture_passes(self) -> None:
        """One run of the real kit, as a user launches it: the program named by a relative path, the text on
        stdout and the report in a file. 2.7.0 lost every check after the completion scripts for
        `conformance/run.py build/bin/program`, the form the README shows: the scripts are driven from another
        directory."""
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            written = pathlib.Path(directory) / "report.json"
            completed = subprocess.run([sys.executable, str(KIT), str(FIXTURE.relative_to(ROOT)), "--report", str(written)],
                                       cwd=ROOT, check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(completed.returncode, 0, completed.stdout[-600:] + completed.stderr)
            body = json.loads(written.read_text(encoding="utf-8"))
        self.assertIn("conformance: ", completed.stdout)
        self.assertFalse([line for line in completed.stdout.splitlines() if line.startswith("FAIL ")])
        self.assertTrue(body["passed"])
        self.assertGreater(body["counts"]["passed"], 40)
        self.assertEqual(body["counts"]["failed"], 0)
        self.assertTrue(any("on a terminal writes nothing" in check["name"] and check["passed"] for check in body["checks"]))
        self.assertEqual(len(body["scope"]["skipped"]), body["counts"]["skipped"])

    def test_broken_fixtures_fail(self) -> None:
        for defect, expected in (("exit-codes", "matches schemas/describe.json"),
                                 ("extra-member", "matches schemas/describe.json"),
                                 ("delegate-stream", "matches schemas/describe.json"),
                                 ("help-runs", "version --help gives the help of version"),
                                 ("help-names-command", "the envelope names help"),
                                 ("help-lists-all", "help version names version alone"),
                                 ("help-lists-all", "version --help names version alone"),
                                 ("help-lists-hidden", "none of them hidden"),
                                 ("version-ignored", "--version after a command fails"),
                                 ("version-ignored", "--apply --version writes nothing"),
                                 ("arity-unchecked", "version with an operand fails"),
                                 ("help-checks-arity", "completion --help envelope"),
                                 ("help-jsonl-silent", "jsonl without --field is refused as it is for help"),
                                 ("unavailable-runs", "an unavailable command fails and does not run"),
                                 ("unavailable-after-rendering", "names its cause, not its rendering"),
                                 ("help-unknown-general", "help of an unknown identifier fails"),
                                 ("help-synopsis-drops-separator", "probe: help keeps the pattern"),
                                 ("help-synopsis-drops-separator", "probe: --help keeps the pattern"),
                                 ("help-options-after-separator", "probe: --help keeps the pattern"),
                                 ("issues-missing", "error.issues names UNKNOWN_COMMAND"),
                                 ("issues-unlisted-code", "error.issues names UNKNOWN_OPTION"),
                                 ("issues-path-without-dashes", "error.issues names DUPLICATE_OPTION at --json"),
                                 ("globals-before-help-ignored", "--non-interactive --version --json gives the version"),
                                 ("complete-no-version", "after global options or none, offers --version"),
                                 ("lang-missing", "catalog lists the global options"),
                                 ("lang-describe", "describe is the same in every language"),
                                 ("lang-envelope", "a failure envelope is the same in every language"),
                                 ("lang-unavailable-fails", "version is the same in every language"),
                                 ("lang-prefix", "keeps PROGRAM: [CODE] and a hint line"),
                                 ("lang-next-source", "the source that decides decides alone"),
                                 ("lang-commands", "the commands of help is the same in every language"),
                                 ("lang-case", "a tag is compared regardless of case"),
                                 ("pattern-python-reading", "a value with a final newline does not match"),
                                 ("pattern-outside-subset", "every pattern of a value is in the subset"),
                                 ("color-no-color-first", "--color always is not undone by NO_COLOR"),
                                 ("color-force-first", "--color never leaves the text plain"),
                                 ("color-no-color-over-force", "CLICOLOR_FORCE comes before NO_COLOR"),
                                 ("color-json", "nothing in JSON is colored"),
                                 ("help-prefix-refused", "help note envelope"),
                                 ("help-prefix-hidden", "a family of hidden commands only"),
                                 ("help-prefix-loose", "a string that only begins a family"),
                                 ("help-topic", "names no command, conventions"),
                                 ("help-examples-missing", "note.write: help shows its examples"),
                                 ("help-general-hidden-text", "the text of the general help names no hidden command"),
                                 ("complete-help-family", "__complete after help offers identifiers only"),
                                 ("summary-examples", "describe --summary envelope data matches schemas/describe.json"),
                                 ("help-runs", "--apply --help writes nothing"),
                                 ("example-unknown-option", "note.write: every example is an invocation"),
                                 ("example-missing-operand", "note.write: every example is an invocation"),
                                 ("example-other-command", "note.write: every example is an invocation"),
                                 ("example-bad-choice", "completion.install: every example is an invocation"),
                                 ("example-unmet-requires", "describe: every example is an invocation"),
                                 ("delegate-protocol", "matches schemas/describe.json"),
                                 ("code-drift", "INVALID_COMMAND"),
                                 ("hidden-leak", "hidden option"),
                                 ("text-on-stderr", "text success"),
                                 ("verbose-json", "--verbose writes nothing"),
                                 ("progress-json", "--progress always writes nothing"),
                                 ("header-in-pipe", "one plain line per record"),
                                 ("envelope-types", "describe envelope"),
                                 ("empty-command", "describe envelope"),
                                 ("missing-output-schema", "matches schemas/describe.json"),
                                 ("output-schema", "declared outputSchema"),
                                 ("malformed-catalog", "matches schemas/describe.json"),
                                 ("jsonl-noise", "preserves records"),
                                 ("malformed-jsonl", "records"),
                                 ("text-garbage", "one plain line per record"),
                                 ("pager-in-pipe", "never starts a pager"),
                                 ("field-silent", "does not carry"),
                                 ("delegate-format-drift", "the same in every format"),
                                 ("identifier-unavailable", "no hidden or unavailable identifier"),
                                 ("install-plan-writes", "the plan writes nothing"),
                                 ("field-after-write", "it cannot accept writes nothing (no-such-member)"),
                                 ("field-optional-after-write", "it cannot accept writes nothing (changed)"),
                                 ("expect-without-fingerprint", "outputSchema requires fingerprint"),
                                 ("expect-after-write", "of another fingerprint writes nothing"),
                                 ("fingerprint-constant", "the fingerprint changes when the file to write has changed"),
                                 ("install-plan-no-paths", "completion-install.json"),
                                 ("completion-tty-writes", "on a terminal writes nothing"),
                                 ("completion-stale-word", "offers the words of __complete"),
                                 ("completion-first-word-only", "offers the next word of its commands"),
                                 ("completion-no-choices", "offers the declared choices"),
                                 ("json-always-wins", "the last written of --json and --format"),
                                 ("dash-is-an-operand", "a word that starts with one dash"),
                                 ("completion-no-fallback", "falls back to file completion"),
                                 ("completion-static-no-version", "carries the catalog version")):
            with self.subTest(defect=defect):
                report = run_kit(FixtureProgram(defect, shells=defect.startswith("completion-")))
                self.assertFalse(report.passed)
                failed = [check["name"] for check in report.checks if check["passed"] is False]
                self.assertTrue(any(expected in name for name in failed), failed)

    def test_broken_default_commands_fail(self) -> None:
        """Each check of a default command, proved by a defect of the fixture that only it can see."""
        for default, defect, expected in (
                ("stamp", "default-unchecked", "defaultCommand names an available"),
                ("tool", "default-unchecked", "defaultCommand names an available"),
                ("offline", "default-unchecked", "defaultCommand names an available"),
                ("limits", "default-missing-in-summary", "describe --summary carries the catalog's defaultCommand"),
                ("limits", "default-help-general", "an option of the default command and --help give its help"),
                ("limits", "default-bare-absorbed", "a bare word after a first option is refused")):
            with self.subTest(default=default, defect=defect):
                report = run_kit(FixtureProgram(defect, default=default))
                failed = [check["name"] for check in report.checks if check["passed"] is False]
                self.assertTrue(any(expected in name for name in failed), failed)
        for default in ("limits", "note.write", "serve"):
            with self.subTest(default=default):
                report = run_kit(FixtureProgram(default=default))
                self.assertTrue(report.passed, [check for check in report.checks if check["passed"] is False])

    def test_completion_scripts_are_driven_in_every_installed_shell(self) -> None:
        """A shell that is installed is driven, never skipped: a harness that stops working fails here."""
        for static in (False, True):
            report = run_kit(FixtureProgram(shells=True, static=static))
            self.assertTrue(report.passed, [check for check in report.checks if check["passed"] is False])
            verdicts = {check["name"]: check["passed"] for check in report.checks}
            for shell in ("bash", "zsh", "fish"):
                with self.subTest(shell=shell, static=static):
                    installed = shutil.which(shell) is not None
                    self.assertIs(verdicts[f"completion {shell}: the script offers the words of __complete"],
                                  True if installed else None)
                    if installed:
                        self.assertTrue(verdicts[f"completion {shell}: the script falls back to file completion"
                                                 " when __complete returns nothing"])
                        self.assertEqual(f"completion {shell}: a script that carries its candidates carries the"
                                         " catalog version" in verdicts, static)
            # every bash found is driven, the system's included, and each one passes
            driven = [name for name in verdicts if name.startswith("completion bash") and "offers the words" in name]
            self.assertTrue(driven and all(verdicts[name] for name in driven), driven)

    def test_one_wrong_descriptor_does_not_end_the_run(self) -> None:
        """Until 2.14.0 a catalog with one stray member got a report of two lines. The descriptor is left out,
        said so, and the other commands are checked."""
        report = run_kit(FixtureProgram("extra-member"))
        failed = [check["name"] for check in report.checks if check["passed"] is False]
        skipped = [check["name"] for check in report.checks if check["passed"] is None]
        self.assertIn("describe catalog matches schemas/describe.json", failed)
        self.assertIn("version: the checks on this command", skipped)
        self.assertGreater(sum(check["passed"] is True for check in report.checks), 300)
        self.assertFalse([name for name in failed if "matches schemas/describe.json" not in name], failed)
        # a catalog that is wrong beyond single descriptors still ends the run, and says so
        report = run_kit(FixtureProgram("missing-output-schema"))
        self.assertIn("the checks that read the catalog", [check["name"] for check in report.checks if check["passed"] is None])

    def test_an_answer_the_kit_did_not_foresee_is_a_line_of_the_report(self) -> None:
        import run as kit_module
        from unittest.mock import patch
        with patch.object(kit_module, "check_completion_install", side_effect=KeyError("pattern")):
            report = run_kit(FixtureProgram())
        self.assertIn("the kit completes its run", [check["name"] for check in report.checks if check["passed"] is False])

    def test_a_missing_shell_is_skipped_not_failed(self) -> None:
        import run as kit_module
        from unittest.mock import patch
        real = shutil.which
        with patch.object(kit_module.shutil, "which", lambda name, *rest: None if name in ("bash", "zsh", "fish")
                          else real(name, *rest)), patch.object(kit_module, "shell_drivers", lambda shell: []):
            report = run_kit(FixtureProgram(shells=True))
        self.assertTrue(report.passed, [check for check in report.checks if check["passed"] is False])
        skipped = [check["name"] for check in report.checks if check["passed"] is None]
        self.assertEqual(len([name for name in skipped if "offers the words of __complete" in name]), 3)

    def test_unrunnable_program(self) -> None:
        self.assertEqual(kit("/nonexistent/program").returncode, 2)


if __name__ == "__main__":
    unittest.main()
