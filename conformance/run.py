#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Conformance of a program to agent-cli/v2, checked from the outside.

    conformance/run.py PROGRAM [ARG...] [--report FILE] [--json] [--timeout SECONDS]

PROGRAM is the executable (or a command line whose first word is; pass
`node dist/cli.js` as two arguments). The kit drives it through describe,
version, help, the failures the contract prescribes, the rendering options
and the completion, validates every answer against the schemas next to this
file, and prints one line per check. Exit 0 when every check passes, 1
otherwise, 2 when the program could not be run at all. Nothing is written
by the program: only read commands and refused invocations are used.
"""
from __future__ import annotations

import json
import math
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from patterns import PatternError, compile_value_pattern, over_budget, problem as pattern_problem  # noqa: E402
from validate import json_equal, unsupported_keywords, validate  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
SCHEMAS = {name: json.loads((HERE.parent / "schemas" / f"{name}.json").read_text(encoding="utf-8"))
           for name in ("describe", "envelope", "version", "records", "completion-install")}
SHELLS = ("bash", "zsh", "fish")
GLOBAL_OPTIONS = {
    "--format": {"name": "VALUE", "type": "choice", "choices": ["text", "json", "jsonl"]},
    "--json": None, "--compact": None, "--pretty": None, "--non-interactive": None, "--verbose": None,
    "--progress": {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]},
    "--pager": {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]},
    "--field": {"name": "NAME", "type": "string"},
    "--color": {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]},
    "--help": None,
    "--lang": {"name": "TAG", "type": "string", "pattern": "^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?$"},
}
BUILT_INS = {"help": ["help"], "version": ["version"], "describe": ["describe"], "completion": ["completion"],
             "complete.candidates": ["__complete"]}
EXIT_CODES = {"0": "command completed", "1": "execution failed", "2": "valid report with violations"}
GLOBAL_DEFAULTS = {"--format": "text", "--color": "auto", "--progress": "auto", "--pager": "auto"}


class Program:
    def __init__(self, command: list[str], timeout: float = 10) -> None:
        self.command = command
        self.timeout = timeout
        self.failures: list[str] = []
        # section 5: the language of the human text is the canonical one, whatever the machine running the kit
        self.env = {**os.environ, "NO_COLOR": "1", "LC_ALL": "C.UTF-8", "LC_MESSAGES": "", "LANG": ""}
        self.env.pop("MAELYS_CLI_FORMAT", None)
        self.env.pop("MAELYS_CLI_LANG", None)

    def run(self, *arguments: str, env: dict | None = None) -> subprocess.CompletedProcess:
        argv = [*self.command, *arguments]
        def result(code, stdout, stderr):
            completed = subprocess.CompletedProcess(argv, code, stdout, stderr)
            completed.request_arguments = arguments
            return completed
        with subprocess.Popen(argv, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=os.name == "posix") as process:
            try:
                stdout, stderr = process.communicate(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                try:
                    process.communicate(timeout=self.timeout)
                except subprocess.TimeoutExpired:
                    # a grandchild that left the session may hold the pipes: stop reading, reap the child
                    process.stdout.close()
                    process.stderr.close()
                    process.wait()
                message = f"{shlex.join(arguments)}: timed out after {self.timeout:g}s"
                self.failures.append(message)
                return result(-1, "", message)
        try:
            return result(process.returncode, stdout.decode("utf-8"), stderr.decode("utf-8"))
        except UnicodeDecodeError:
            message = f"{shlex.join(arguments)}: output is not UTF-8"
            self.failures.append(message)
            return result(-1, "", message)


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.output_schemas: dict[str, dict] = {}
        self.output_modes: dict[str, str] = {}
        self.patterns = dict(BUILT_INS)
        self.verbatim: set[str] = set()

    def add(self, name: str, passed: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "passed": passed, "detail": detail})
        return passed

    @property
    def passed(self) -> bool:
        return all(check["passed"] is not False for check in self.checks)

    def skip(self, name: str, detail: str) -> None:
        self.checks.append({"name": name, "passed": None, "detail": detail})


def parse_json(text: str):
    def reject_constant(value):
        raise ValueError(f"not a JSON number: {value}")
    return json.loads(text, parse_constant=reject_constant)


def issues_text(issues: list) -> str:
    return "; ".join(map(repr, issues[:6])) + (" ..." if len(issues) > 6 else "")


def envelope(report: Report, name: str, completed: subprocess.CompletedProcess, expect_ok: bool,
             judge_data: bool = True) -> dict | None:
    """Parse and validate an envelope; on failure, stdout must be empty."""
    stream, other = (completed.stdout, completed.stderr) if expect_ok else (completed.stderr, completed.stdout)
    try:
        body = parse_json(stream)
    except (ValueError, RecursionError):
        report.add(name, False, f"no JSON envelope on {'stdout' if expect_ok else 'stderr'}: {stream[:120]!r}")
        return None
    issues = validate(body, SCHEMAS["envelope"])
    if issues:
        report.add(name, False, issues_text(issues))
        return None
    if body["ok"] != expect_ok:
        report.add(name, False, f"ok is {body['ok']}")
        return None
    if body["exitCode"] != completed.returncode:
        report.add(name, False, f"envelope says exit {body['exitCode']}, process exited {completed.returncode}")
        return None
    if other:
        report.add(name, False, f"the other stream is not empty: {other[:120]!r}")
        return None
    arguments = getattr(completed, "request_arguments", None)
    if arguments:
        matches = [(len(pattern), identifier) for identifier, pattern in report.patterns.items()
                   if list(arguments[:len(pattern)]) == pattern]
        expected = max(matches)[1] if matches else {"--help": "help", "--version": "version"}.get(arguments[0], "unknown")
        before = list(arguments[:list(arguments).index("--")]) if "--" in arguments else list(arguments)
        if expect_ok and matches and "--help" in before and expected not in report.verbatim:
            expected = "help"  # section 6: the help a command line gives is named help; its failure, the command
        expected = getattr(completed, "expected_command", None) or expected
        if not report.add(f"{name}: envelope identifies the invoked command", body["command"] == expected,
                          f"command {body['command']!r}, expected {expected!r}"):
            return None
    if expect_ok:
        identifier = body["command"]
        schema_name = {"describe": "describe", "version": "version", "complete.candidates": "records"}.get(identifier)
        if report.output_modes.get(identifier) == "json-records":
            schema_name = "records"
        if schema_name and judge_data:
            issues = validate(body["data"], SCHEMAS[schema_name])
            if not report.add(f"{name} data matches schemas/{schema_name}.json", not issues, issues_text(issues)):
                return None
        if schema_name == "records":
            data = body["data"]
            valid = data["count"] == len(data["records"])
            if identifier == "complete.candidates":
                valid = valid and all(isinstance(item.get("word"), str) for item in data["records"])
            if not report.add(f"{name}: count and completion words are valid", valid):
                return None
        if identifier == "help":
            data = body["data"]
            valid = isinstance(data.get("text"), str) and isinstance(data.get("commands"), list) \
                and all(isinstance(item, str) for item in data["commands"])
            if not report.add(f"{name}: help data has text and command identifiers", valid):
                return None
        if identifier in report.output_schemas:
            try:
                issues = validate(body["data"], report.output_schemas[identifier])
            except (ValueError, LookupError, TypeError, AttributeError, RecursionError, re.error) as error:
                report.add(f"{name}: declared outputSchema can be evaluated", False, str(error))
                return None
            if not report.add(f"{name}: data matches declared outputSchema", not issues, issues_text(issues)):
                return None
    return body


def check_jsonl(report: Report, name: str, completed: subprocess.CompletedProcess, expected: list[dict]) -> None:
    try:
        lines = completed.stdout.split("\n")
        if lines[-1] == "":
            lines.pop()
        records = [parse_json(line) for line in lines]
    except (ValueError, RecursionError):
        report.add(name, False, f"invalid JSONL: {completed.stdout[:120]!r}")
        return
    report.add(name, completed.returncode == 0 and completed.stderr == "" and json_equal(records, expected),
               f"exit {completed.returncode}, stdout {completed.stdout[:80]!r}, stderr {completed.stderr[:80]!r}")


def cell(value) -> str:
    """One field of the section 7 pipe form: a string unquoted and escaped, anything else compact JSON."""
    if isinstance(value, str):
        escapes = {"\\": "\\\\", "\t": "\\t", "\r": "\\r", "\n": "\\n"}
        return "".join(escapes.get(char, f"\\u{ord(char):04x}") if ord(char) < 32 or char == "\\"
                       or ord(char) == 127 else char for char in value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def text_records(records: list[dict]) -> str:
    """The section 7 pipe form; column order never depends on schema serialization."""
    columns = sorted({key for record in records for key in record})
    return "".join("\t".join(cell(record[key]) if key in record else "" for key in columns) + "\n" for record in records)


def field_text(value) -> str:
    """Section 5: the pipe rendering of one member of data, whatever its shape."""
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            return text_records(value)
        return "".join(cell(item) + "\n" for item in value)
    if isinstance(value, dict):
        return text_records([value])
    return cell(value) + "\n"


def field_jsonl(value) -> str:
    """Section 5: an array gives one compact JSON value per line, any other member exactly one line."""
    items = value if isinstance(value, list) else [value]
    return "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n" for item in items)


def check_field(report: Report, program: Program, catalog: dict) -> None:
    """--field renders one member of data, and refuses what the contract refuses."""
    shapes = {}
    for name in sorted(catalog):
        value = catalog[name]
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            shapes.setdefault("array of objects", name)
        elif isinstance(value, list):
            shapes.setdefault("array", name)
        elif isinstance(value, dict):
            shapes.setdefault("object", name)
        else:
            shapes.setdefault("scalar", name)
    for shape, name in shapes.items():
        text = program.run("describe", "--field", name, "--format", "text", "--non-interactive")
        report.add(f"--field {name} renders the {shape} member by the section 7 rules",
                   text.returncode == 0 and text.stderr == "" and text.stdout == field_text(catalog[name]),
                   f"exit {text.returncode}, stdout {text.stdout[:80]!r}, stderr {text.stderr[:80]!r}")
        lines = program.run("describe", "--field", name, "--format", "jsonl", "--non-interactive")
        report.add(f"--field {name} in jsonl gives one compact value per line",
                   lines.returncode == 0 and lines.stderr == "" and lines.stdout == field_jsonl(catalog[name]),
                   f"exit {lines.returncode}, stdout {lines.stdout[:80]!r}, stderr {lines.stderr[:80]!r}")
    some = next(iter(shapes.values()), "kind")
    check_failure(report, "--field with --format json fails with VALIDATION_FAILED",
                  program.run("describe", "--field", some, "--json"), "VALIDATION_FAILED")
    # the json refusal is an option conflict and wins over any check inside the command, so jsonl carries this one
    check_failure(report, "--field of a member data does not carry fails with VALIDATION_FAILED",
                  program.run("describe", "--field", "no-such-member", "--format", "jsonl"),
                  "VALIDATION_FAILED")


def check_pager_in_pipe(report: Report, program: Program) -> None:
    """An identity pager alone cannot prove that no process was started.

    The sentinel is named by PAGER; a program that hard-codes its pager and ignores PAGER escapes it."""
    with tempfile.TemporaryDirectory(prefix="agent-cli-pager-") as directory:
        marker = pathlib.Path(directory) / "started"
        script = pathlib.Path(directory) / "pager.py"
        script.write_text("import pathlib, sys\n" + f"pathlib.Path({str(marker)!r}).touch()\n"
                          + "sys.stdout.write(sys.stdin.read())\n", encoding="utf-8")
        env = {"PAGER": shlex.join([sys.executable, str(script)])}
        for mode, words in (("text", ("version",)), ("json", ("version",)),
                            ("jsonl", ("__complete",))):
            tail = ("--", "") if mode == "jsonl" else ()
            reference = program.run(*words, "--format", mode, "--pager", "never", *tail)
            for selection in ("auto", "always", "never"):
                marker.unlink(missing_ok=True)
                completed = program.run(*words, "--format", mode, "--pager", selection, *tail, env=env)
                report.add(f"--pager {selection} never starts a pager in a {mode} pipe",
                           not marker.exists() and completed.returncode == reference.returncode == 0
                           and completed.stdout == reference.stdout and completed.stderr == reference.stderr == "",
                           f"pager started: {marker.exists()}, exit {completed.returncode}")


def check_failure(report: Report, name: str, completed: subprocess.CompletedProcess, code: str,
                  command: str | None = None) -> None:
    """A failure with this code; `command` when the envelope must name another command than the line's own."""
    if command is not None:
        completed.expected_command = command
    if completed.returncode != 1:
        report.add(name, False, f"exit {completed.returncode}, expected 1")
        return
    body = envelope(report, name, completed, expect_ok=False)
    if body is None:
        return
    got = body["error"]["code"]
    report.add(name, got == code, "" if got == code else f"code {got}, expected {code}")


WIDTHS = {"sha1": 40, "sha256": 64, "sha384": 96, "sha512": 128}
LIMIT = 2 ** 64 - 1


def value_problem(declaration: dict, value: str) -> str:
    """Why a value is not of the kind its declaration gives, by the grammars of section 3, or "". A digit is
    `0` to `9`: Python's `\\d` also takes the digits of other scripts, which no kind accepts."""
    kind = declaration.get("type")
    if value == "" and kind not in (None, "string"):
        return "an empty value"  # any text is a string, the empty one included; no other kind has an empty value
    if declaration.get("choices") and value not in declaration["choices"]:
        return f"{value!r} is not among {declaration['choices']}"
    if kind == "boolean" and value not in ("true", "false"):
        return f"{value!r} is not true or false"
    number = None
    if kind in ("integer", "unsigned"):
        if re.fullmatch(r"[0-9]+" if kind == "unsigned" else r"-?[0-9]+", value) is None:
            return f"{value!r} is not {'an unsigned' if kind == 'unsigned' else 'an'} integer in decimal"
        number = int(value)
        if not (0 if kind == "unsigned" else -2 ** 63) <= number <= (LIMIT if kind == "unsigned" else 2 ** 63 - 1):
            return f"{value} does not fit 64 bits"
    if kind == "size":
        match = re.fullmatch(r"([0-9]+)([KMGT]?)", value)
        if match is None:
            return f"{value!r} is not digits and at most one suffix among K, M, G, T, in upper case"
        number = int(match.group(1)) * 1024 ** " KMGT".index(match.group(2) or " ")
        if number > LIMIT:
            return f"{value} does not fit 64 bits"
    if kind == "duration":
        match = re.fullmatch(r"([0-9]+)(ms|s|m|h|d)", value)
        if match is None:
            return f"{value!r} is not digits and one unit among ms, s, m, h, d"
        if int(match.group(1)) * {"ms": 1, "s": 1000, "m": 60000, "h": 3600000, "d": 86400000}[match.group(2)] > LIMIT:
            return f"{value} does not fit 64 bits of milliseconds"
    if number is not None:
        for bound, beyond in (("minimum", number < declaration.get("minimum", number)),
                              ("maximum", number > declaration.get("maximum", number))):
            if beyond:
                return f"{value} is beyond the {bound} {declaration[bound]}"
    if kind == "absolute-path" and not value.startswith("/"):
        return f"{value!r} is not an absolute path"
    widths = declaration.get("digits")
    widths = [widths] if isinstance(widths, int) else widths
    if kind == "sha256" and re.fullmatch(r"[0-9a-f]{64}", value) is None:
        return f"{value!r} is not 64 lower-case hexadecimal digits"
    if kind == "hex" and (re.fullmatch(r"[0-9a-f]+", value) is None or (widths and len(value) not in widths)):
        return f"{value!r} is not lower-case hexadecimal digits" + (f", {widths} of them" if widths else "")
    if kind == "digest":
        algorithm, colon, digits = value.partition(":")
        if not colon or algorithm not in declaration.get("algorithms", [algorithm]) \
                or re.fullmatch(r"[0-9a-f]+", digits) is None or (widths and len(digits) not in widths) \
                or len(digits) != WIDTHS.get(algorithm, len(digits)):
            return f"{value!r} is not a digest of {declaration.get('algorithms')}, in lower case and of its algorithm's width"
    if kind in ("string", "path") and isinstance(declaration.get("pattern"), str):
        try:
            # section 3: `.` is no line terminator, `$` the end of the value, a match anywhere in it
            if compile_value_pattern(declaration["pattern"]).search(value) is None:
                return f"{value!r} does not match {declaration['pattern']}"
        except PatternError:
            pass  # a pattern outside the subset is a failure of the catalog, reported once by check_patterns
    return ""


def example_issues(command: dict, global_options: list[dict], words: list[str]) -> list[str]:
    """Section 2: why an example is not an invocation the command accepts, read from the catalog alone.
    Nothing is run. After a delegate's or a passthrough pattern the words are not the catalog's to check."""
    pattern = command["pattern"]
    if words[:len(pattern)] != pattern:
        return [f"does not start with the pattern {' '.join(pattern)!r}"]
    if command.get("external") or command["input"].get("passthrough"):
        return []
    own = {item["long"]: item for item in command["input"]["options"]}
    declared = {**{item["long"]: item for item in global_options}, **own}
    issues: list[str] = []
    given: dict[str, int] = {}
    operands: list[str] = []
    rest = words[len(pattern):]
    index = 0
    while index < len(rest):
        word = rest[index]
        index += 1
        if word == "--":
            operands += rest[index:]
            break
        if not word.startswith("--"):
            if word.startswith("-") and word != "-":
                issues.append(f"--: {word} starts with one dash and is neither an option nor an operand")
            else:
                operands.append(word)
            continue
        name, equals, value = word.partition("=")
        option = declared.get(name)
        if option is None:
            issues.append(f"{name} is not an option of the command")
            continue
        if option.get("hidden") is True:
            issues.append(f"{name} is hidden")
        argument = option.get("argument")
        if not argument and equals and value == "false":
            continue  # section 2: `--flag=false` is accepted, and a flag set to false is a flag not given
        given[name] = given.get(name, 0) + 1
        if argument:
            if not equals:
                if index >= len(rest):
                    issues.append(f"{name} has no value")
                    continue
                value = rest[index]
                index += 1
            problem = value_problem(argument, value)
            if problem:
                issues.append(f"{name}: {problem}")
        elif equals and value not in ("true", "false"):
            issues.append(f"{name} is a flag and takes true or false")
    for name, count in given.items():
        option = declared[name]
        if count > 1 and not option.get("repeatable"):
            issues.append(f"{name} is given {count} times and is not repeatable")
        issues += [f"{name} requires {entry}" for entry in option.get("requires", []) if entry not in given]
    positions = {item["name"]: place for place, item in enumerate(command["input"]["operands"])}
    for name in given:
        for entry in declared[name].get("conflictsWith", []):
            if entry in given if entry.startswith("--") else positions.get(entry, len(operands)) < len(operands):
                issues.append(f"{name} conflicts with {entry}")
    issues += [f"{name} is required" for name, option in own.items() if option.get("required") and name not in given]
    groups: dict[str, list[str]] = {}
    for name, option in own.items():
        if option.get("group"):
            groups.setdefault(option["group"], []).append(name)
    rules = [{"kind": "all-or-none", "options": names} for names in groups.values()] + command["input"]["constraints"]
    for rule in rules:
        names, present = rule["options"], [name for name in rule["options"] if name in given]
        broken = {"requires": names[:1] == present[:1] and len(present) < len(names),
                  "at-most-one": len(present) > 1, "exactly-one": len(present) != 1,
                  "all-or-none": 0 < len(present) < len(names)}.get(rule["kind"], False)
        if broken:
            issues.append(f"{rule['kind']} of {names} does not hold with {present}")
    expected = command["input"]["operands"]
    needed = sum(1 for item in expected if item.get("required"))
    variadic = bool(expected) and expected[-1].get("variadic") is True
    if len(operands) < needed:
        issues.append(f"{len(operands)} operands where {needed} are required")
    if len(operands) > len(expected) and not variadic:
        issues.append(f"{len(operands)} operands where at most {len(expected)} are accepted")
    for place, value in enumerate(operands):
        if expected and (place < len(expected) or variadic):
            item = expected[min(place, len(expected) - 1)]
            problem = value_problem(item, value)
            if problem:
                issues.append(f"{item['name']}: {problem}")
    return sorted(set(issues))


def hidden_option_invocation(item: dict) -> list[str] | None:
    """The words that pass a hidden option with a valid value, or None when the kit cannot choose one."""
    long = item.get("long")
    argument = item.get("argument")
    if not argument:
        return [long]
    kind = argument.get("type")
    if argument.get("choices"):
        return [f"{long}={argument['choices'][0]}"]
    if kind in ("string", "path"):
        return [f"{long}=x"]
    if kind in ("integer", "unsigned"):
        return [f"{long}={argument.get('minimum', 1)}"]
    return None


def check_hidden_options(report: Report, program: Program, command: dict) -> None:
    """A hidden option is listed by describe, never offered to humans, and accepted."""
    identifier = command["id"]
    options = command.get("input", {}).get("options", [])
    operands = command.get("input", {}).get("operands", [])
    hidden = [item for item in options if item.get("hidden") is True]
    if not hidden:
        return
    for item in hidden:
        long = item.get("long")
        report.add(f"{identifier}: hidden option {long} is absent from usage and input.synopsis",
                   long not in str(command.get("usage", "")) and long not in str(command.get("input", {}).get("synopsis", "")))
        help_one = program.run("help", identifier, "--format", "json", "--non-interactive")
        help_body = envelope(report, f"{identifier}: help {identifier} envelope", help_one, expect_ok=True)
        if help_body is not None:
            report.add(f"{identifier}: hidden option {long} is absent from the help text",
                       long not in str(help_body["data"].get("text", "")))
    complete = program.run("__complete", "--format", "json", "--non-interactive", "--", *command.get("pattern", []), "--")
    complete_body = envelope(report, f"{identifier}: __complete after the pattern", complete, expect_ok=True)
    if complete_body is not None:
        offered = {record.get("word") for record in complete_body["data"].get("records", [])}
        for item in hidden:
            report.add(f"{identifier}: hidden option {item.get('long')} is not a completion candidate",
                       item.get("long") not in offered, f"offered {sorted(offered)}")
        visible = {item.get("long") for item in options if not item.get("hidden")}
        if visible and command.get("available"):
            report.add(f"{identifier}: __complete offers a visible option where it hides the hidden ones",
                       bool(visible & offered), f"offered {sorted(offered)}, visible {sorted(visible)}")
    if not command.get("available") or command.get("effect") != "read" or any(item.get("required") for item in options) \
            or any(item.get("required") for item in operands):
        return
    for item in hidden:
        words = hidden_option_invocation(item)
        constrained = item.get("requires") or item.get("group") or any(
            item["long"] in rule["options"] and rule["kind"] in ("requires", "all-or-none")
            for rule in command["input"]["constraints"])
        if words is None or constrained:
            continue
        accepted = program.run(*command.get("pattern", []), *words, "--format", "json", "--non-interactive")
        code = ""
        accepted_body = envelope(report, f"{identifier}: hidden option {item.get('long')} envelope", accepted,
                                 expect_ok=accepted.returncode in (0, 2))
        if accepted_body is None:
            continue
        if not accepted_body["ok"]:
            code = accepted_body["error"]["code"]
        report.add(f"{identifier}: hidden option {item.get('long')} is accepted",
                   accepted_body["ok"] or code != "VALIDATION_FAILED", f"exit {accepted.returncode} {code}")


# ---- completion scripts, driven in their own shell ----
# The oracle is `__complete`; a script is a rendering of it (section 6). Each shell is driven without a
# terminal of the user's: bash by calling the completion function, fish through `complete --do-complete`,
# zsh through its own pseudo-terminal module. A shell that is not installed is skipped, never failed.

BASH_HARNESS = r"""
source "$1" || exit 3
compopt() { :; }
program=$2
spec=$(complete -p "$program" 2>/dev/null) || exit 4
case "$spec" in *" -F "*) ;; *) exit 4 ;; esac
fn=${spec##* -F }
fn=${fn%% *}
printf '<<SPEC>>%s\n' "$spec"
run() {
    COMP_WORDS=("${words[@]}")
    COMP_CWORD=$(( ${#words[@]} - 1 ))
    COMP_LINE="${words[*]}"
    COMP_POINT=${#COMP_LINE}
    COMP_TYPE=9
    COMP_KEY=9
    COMPREPLY=()
    "$fn" "$program" "${words[COMP_CWORD]}" "${words[COMP_CWORD-1]}"
    printf '<<KIT>>\n'
    for reply in "${COMPREPLY[@]}"; do printf '%s\n' "$reply"; done
    printf '<<END>>\n'
}
words=("$program")
while IFS= read -r line || [ -n "$line" ]; do
    if [ "$line" = "<<RUN>>" ]; then
        run
        words=("$program")
    else
        words[${#words[@]}]="${line#=}"
    fi
done < "$3"
"""

ZSH_HARNESS = r"""
zmodload zsh/zpty || exit 3
script=$1 program=$2 cases=$3
zpty z 'TERM=dumb zsh -f -i' || exit 3
zpty -w z 'PS1=""; unsetopt zle_bracketed_paste 2>/dev/null; autoload -Uz compinit; compinit -u -D; source '"${(q)script}"
zpty -w z 'compadd() { local a; for a in "$@"; do case $a in (-[OAD]*) builtin compadd "$@"; return ;; (--) break ;; esac; done; local -a __one; builtin compadd -O __one "$@"; local r=$?; __kit+=("${__one[@]}"); return r }'
zpty -w z '_kit() { typeset -ga __kit; __kit=(); _main_complete; print -r -- "<<KI""T>>"; print -rl -- $__kit; print -r -- "<<EN""D>>" }'
zpty -w z 'zle -C _kitw complete-word _kit; bindkey "^B" _kitw; bindkey "^U" kill-whole-line'
zpty -w z 'print REA""DY'
zpty -r z out '*READY*'
while IFS= read -r line; do
    zpty -n -w z "$program $line"$'\C-B'
    zpty -r z out '*<<END>>*'
    print -r -- "<<CASE>>"
    print -r -- "$out"
    zpty -n -w z $'\C-U'
done < $cases
zpty -d z
"""

FISH_COMMAND = "source $argv[1]; complete --do-complete=$argv[2]"


def run_harness(argv: list[str], env: dict, cwd: str, timeout: float) -> subprocess.CompletedProcess | None:
    """Run a shell harness; None when it does not answer in time."""
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=os.name == "posix") as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.stdout.close()
                process.stderr.close()
                process.wait()
            return None
    return subprocess.CompletedProcess(argv, process.returncode, stdout.decode("utf-8", "replace"),
                                       stderr.decode("utf-8", "replace"))


def between(text: str, start: str, end: str) -> list[list[str]]:
    """The non-empty lines of every `start` ... `end` section of a harness output."""
    sections = []
    for chunk in text.split(start)[1:]:
        body = chunk.split(end)[0]
        sections.append([line.strip("\r") for line in body.splitlines() if line.strip("\r") != ""])
    return sections


def shell_drivers(shell: str) -> list[tuple[str, str]]:
    """The executables to drive a script with, as (label, path). bash may be installed twice: the one on the
    PATH and the system's, which on macOS is 3.2 and is the one a user of the system shell has."""
    found = shutil.which(shell)
    drivers = [(shell, found)] if found else []
    if shell == "bash" and os.path.exists("/bin/bash") and (
            not found or os.path.realpath(found) != os.path.realpath("/bin/bash")):
        try:
            version = subprocess.run(["/bin/bash", "-c", "printf %s \"$BASH_VERSION\""], capture_output=True, text=True,
                                     timeout=10, check=False).stdout.split("(")[0]
        except (OSError, subprocess.TimeoutExpired):
            version = ""
        drivers.append((f"bash {version} at /bin/bash".replace("  ", " ") if found else "bash", "/bin/bash"))
    return drivers


def shell_candidates(shell: str, script: str, name: str, cases: list[list[str]], env: dict, work: pathlib.Path,
                     timeout: float, executable: str) -> tuple[list[list[str]] | None, str]:
    """What the script offers for each word list, and a note: the bash spec, or why the shell was not driven."""
    path = work / f"completion.{shell}"
    path.write_text(script, encoding="utf-8")
    lines = [" ".join(words) for words in cases]
    cwd = str(work / "files")
    if shell == "bash":
        (work / "bash.cases").write_text("".join("".join(f"={word}\n" for word in words) + "<<RUN>>\n" for words in cases),
                                         encoding="utf-8")
        (work / "harness.bash").write_text(BASH_HARNESS, encoding="utf-8")
        done = run_harness([executable, "--noprofile", "--norc", str(work / "harness.bash"), str(path), name,
                            str(work / "bash.cases")], env, cwd, timeout)
        if done is None:
            return None, "the bash harness did not answer"
        if done.returncode == 4:
            return None, "the script registers no `complete -F` function for the program, the one shape the kit drives"
        if done.returncode != 0:
            return None, f"the script could not be sourced by bash --norc: {done.stderr.strip()[:160]}"
        return between(done.stdout, "<<KIT>>\n", "<<END>>"), done.stdout.split("<<SPEC>>", 1)[-1].split("\n", 1)[0]
    if shell == "zsh":
        (work / "zsh.cases").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        (work / "harness.zsh").write_text(ZSH_HARNESS, encoding="utf-8")
        done = run_harness([executable, "-f", str(work / "harness.zsh"), str(path), name, str(work / "zsh.cases")],
                           env, cwd, timeout)
        if done is None:
            return None, "the zsh harness did not answer"
        if done.returncode != 0:
            return None, f"zsh could not be driven through zsh/zpty: {done.stderr.strip()[:160]}"
        sections = []
        for chunk in done.stdout.split("<<CASE>>")[1:]:
            found = between(chunk, "<<KIT>>", "<<END>>")
            sections.append(found[-1] if found else [])
        return sections, ""
    answers = []
    for line in lines:
        done = run_harness([executable, "--no-config", "-c", FISH_COMMAND, str(path), f"{name} {line}"], env, cwd, timeout)
        if done is None:
            return None, "fish did not answer"
        if done.returncode != 0 and not done.stdout:
            return None, f"fish could not be driven: {done.stderr.strip()[:160]}"
        answers.append([entry.split("\t", 1)[0] for entry in done.stdout.splitlines() if entry])
    return answers, ""


def run_on_terminal(argv: list[str], env: dict, cwd: str, timeout: float) -> tuple[int, str] | None:
    """Run with stdout on a pseudo-terminal; None where there is none, or when the program does not finish.

    The terminal is asked to pass output through untouched, so what is read is what the program wrote, byte
    for byte as into a pipe. Translating the newlines back afterwards is not enough: past 4096 bytes macOS
    turns a newline into two carriage returns and a line feed."""
    if os.name != "posix":
        return None
    import pty
    import select
    import termios
    master, slave = pty.openpty()
    chunks: list[bytes] = []
    try:
        try:
            attributes = termios.tcgetattr(slave)
            attributes[1] &= ~termios.OPOST
            termios.tcsetattr(slave, termios.TCSANOW, attributes)
        except termios.error:
            return None
        with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=slave,
                              stderr=subprocess.DEVNULL, start_new_session=True) as process:
            deadline = time.monotonic() + timeout
            while True:
                if select.select([master], [], [], 0.05)[0]:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        break
                    if not data:
                        break
                    chunks.append(data)
                elif process.poll() is not None:
                    break
                elif time.monotonic() > deadline:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                    return None
        return process.returncode, b"".join(chunks).decode("utf-8", "replace")
    finally:
        os.close(slave)
        os.close(master)


def tree(root: pathlib.Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def check_completion_scripts(report: Report, program: Program, catalog: dict, commands: list[dict],
                             scripts: dict[str, str]) -> None:
    """Section 6: a script offers the words `__complete` returns, falls back to files, writes nothing."""
    name = str(catalog.get("program", ""))
    command = getattr(program, "command", None)
    if os.name != "posix" or not command or not name or "/" in name:
        for shell in scripts:
            report.skip(f"completion {shell}: the script is driven in its shell",
                        "the kit drives completion scripts on POSIX, for a program it can launch by its name")
        return
    timeout = float(getattr(program, "timeout", 10))
    plain = [item for item in commands if item["available"] and not item["hidden"] and not item["external"]]
    cases = [[""]] + [[*item["pattern"], ""] for item in plain[:6]] + [["help", ""], ["describe", ""]]
    if plain:
        cases += [[plain[0]["pattern"][0][:2]], [*plain[0]["pattern"], "zz-kit-"]]
    # the first words of a command of several words, where a script must offer the next one
    longer = [item["pattern"] for item in plain if len(item["pattern"]) > 1][:3]
    cases += [[*pattern[:-1], ""] for pattern in longer] + [[*pattern[:-1], pattern[-1][:1]] for pattern in longer]
    # where a choice is expected: after an option that has some, and where an operand that has some begins
    chosen = [(item, option) for item in plain for option in item["input"]["options"] + catalog["globalOptions"]
              if option.get("argument", {}).get("choices") and not option.get("hidden")][:2]
    cases += [[*item["pattern"], option["long"], ""] for item, option in chosen]
    cases += [[*item["pattern"], ""] for item in plain
              if item["input"]["operands"] and item["input"]["operands"][0].get("choices")][:2]
    cases = [words for index, words in enumerate(cases) if words not in cases[:index]]
    oracle = []
    for words in cases:
        answer = program.run("__complete", "--format", "json", "--non-interactive", "--", *words)
        try:
            oracle.append([str(record["word"]) for record in parse_json(answer.stdout)["data"]["records"]])
        except (ValueError, KeyError, TypeError, RecursionError):
            oracle.append(None)
    with tempfile.TemporaryDirectory(prefix="agent-cli-completion-") as directory:
        work = pathlib.Path(directory)
        for part in ("bin", "files", "home"):
            (work / part).mkdir()
        fallback = ["zz-kit-alpha.txt", "zz-kit-beta.txt"]
        for entry in fallback:
            (work / "files" / entry).write_text("", encoding="utf-8")
        log = work / "launches.log"
        # The scripts are driven from another directory: a program named by a relative path is made absolute.
        first = shutil.which(command[0]) or command[0]
        resolved = [os.path.abspath(first) if os.path.exists(first) else first] + [
            str(pathlib.Path(word).resolve()) if not word.startswith("-") and pathlib.Path(word).exists() else word
            for word in command[1:]]
        wrapper = work / "bin" / name
        wrapper.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\nexec {shlex.join(resolved)} \"$@\"\n",
                           encoding="utf-8")
        wrapper.chmod(0o755)
        base = {**os.environ, **getattr(program, "env", {})}
        env = {**base, "PATH": str(work / "bin") + os.pathsep + base.get("PATH", ""), "HOME": str(work / "home"),
               "XDG_CONFIG_HOME": str(work / "home" / ".config"), "XDG_DATA_HOME": str(work / "home" / ".local" / "share"),
               "ZDOTDIR": str(work / "home"), "TERM": "dumb"}
        for shell, script in scripts.items():
            # ---- a terminal never changes an effect (section 4) ----
            home = work / f"terminal-home-{shell}"
            home.mkdir()
            before = tree(home)
            terminal_env = {**env, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
                            "XDG_DATA_HOME": str(home / ".local" / "share"), "ZDOTDIR": str(home)}
            piped = program.run("completion", shell, "--pager", "never")
            try:
                shown = run_on_terminal([*resolved, "completion", shell, "--pager", "never"], terminal_env,
                                        str(work / "files"), timeout)
            except OSError:
                shown = None
            if shown is None:
                report.skip(f"completion {shell} on a terminal writes nothing",
                            "the program could not be run to its end on a pseudo-terminal")
            else:
                written = sorted(tree(home) - before)
                report.add(f"completion {shell} on a terminal writes nothing", not written, f"wrote {written[:4]}")
                report.add(f"completion {shell} on a terminal prints the script it prints into a pipe",
                           shown[0] == 0 and shown[1] == piped.stdout, f"exit {shown[0]}, {shown[1][:80]!r}")
            # ---- the script in its shell ----
            drivers = shell_drivers(shell)
            if not drivers:
                report.skip(f"completion {shell}: the script offers the words of __complete", f"{shell} is not installed")
            for label, executable in drivers:
                check = f"completion {label}: the script offers the words of __complete"
                launched = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
                answers, note = shell_candidates(shell, script, name, cases, env, work,
                                                 max(30.0, timeout * (len(cases) + 2)), executable)
                if answers is None or len(answers) != len(cases):
                    report.skip(check, note or f"the {shell} harness answered {len(answers or [])} of {len(cases)} cases")
                    continue
                launches = (len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0) - launched
                differing, compared, unanswered = [], 0, []
                for words, expected, offered in zip(cases, oracle, answers):
                    if expected is None:
                        continue
                    if expected:
                        compared += 1
                        if set(offered) != set(expected):
                            differing.append(f"{' '.join(words)!r}: only the script {sorted(set(offered) - set(expected))[:4]},"
                                             f" only __complete {sorted(set(expected) - set(offered))[:4]}")
                    elif not (set(fallback) <= set(offered) or shell == "bash" and not offered
                              and re.search(r" -o (default|bashdefault) ", note + " ")):
                        unanswered.append(f"{' '.join(words)!r}: script {sorted(offered)[:6]}")
                report.add(check, not differing and compared > 0,
                           "; ".join(differing[:3]) or f"{compared} word lists compared, {launches} launches of the program")
                if any(expected == [] for expected in oracle):
                    report.add(f"completion {label}: the script falls back to file completion when __complete returns nothing",
                               not unanswered, "; ".join(unanswered[:3]))
                if not differing and compared > 0 and launches == 0:
                    version = str(catalog.get("version", ""))
                    carried = version != "" and re.search(
                        r"(?<![0-9A-Za-z.])" + re.escape(version) + r"(?![0-9A-Za-z]|\.[0-9])", script) is not None
                    report.add(f"completion {label}: a script that carries its candidates carries the catalog version",
                               carried, "" if carried else f"version {catalog.get('version')!r} is not in the script")


SECTION_6 = {"help", "version", "describe", "completion", "complete.candidates", "completion.install"}


def shows_words(text: str, words: list[str]) -> bool:
    """Whether the words of an example appear in a text in their order; a word a shell would quote is left out,
    its spelling being the program's choice."""
    place = 0
    for word in words:
        if not re.fullmatch(r"[A-Za-z0-9_./:=@+,%-]+", word):
            continue
        place = text.find(word, place)
        if place < 0:
            return False
        place += len(word)
    return True


def synopsis_kept(usage: str) -> list[list[str]]:
    """Section 6: what the help of a command keeps of its synopsis, the words of each alternative. A bracketed group
    whose first word is an option may be summarized and is left out; everything else stays, `--` and what follows
    it included, which is no option."""
    alternatives, kept, unit, depth = [], [], "", 0
    for char in usage + " ":
        if char == " " and depth == 0:
            if unit == "|":
                alternatives.append(kept)
                kept = []
            elif unit and re.match(r"\[--[A-Za-z0-9]", unit) is None:
                kept.extend(unit.split())
            unit = ""
            continue
        depth += 1 if char == "[" else -1 if char == "]" and depth > 0 else 0
        unit += char
    return [words for words in alternatives + [kept] if words]


def synopsis_lost(text: str, usage: str) -> list[str]:
    """The alternatives of a synopsis a text does not show with their kept words in their order, `--` and what
    follows it ending the alternative: nothing after it is an option, a word that stands for the options least of
    all. The layout is the program's: an alternative ends at ` | ` or with its line, and a line may be folded, the
    lines that continue it indented deeper than it."""
    raw = text.splitlines()
    depth = [len(line) - len(line.lstrip()) if line.strip() else -1 for line in raw]
    spans = []
    for start, first in enumerate(raw):
        if depth[start] < 0:
            continue
        words = first.split()
        folded = [words]
        for index in range(start + 1, len(raw)):
            if depth[index] <= depth[start]:
                break
            words = words + raw[index].split()
            folded.append(words)  # the line with one more of those that continue it: where a fold ends is not told
        for words in folded:
            span = []
            for word in words + ["|"]:
                if word == "|":
                    spans.append(span)
                    span = []
                else:
                    span.append(word)

    def shown(words: list[str], span: list[str]) -> bool:
        end = next((index for index, word in enumerate(words) if word in ("--", "[--")), len(words))
        tail = words[end:]
        if tail and span[-len(tail):] != tail:
            return False
        rest = iter(span[:len(span) - len(tail)])
        return all(word in rest for word in words[:end])
    return [" ".join(words) for words in synopsis_kept(usage) if not any(shown(words, span) for span in spans)]


def check_help_synopsis(report: Report, program: Program, commands: list[dict], honours_help: bool) -> None:
    """Section 6: the help of a command shows its synopsis, whole or with its optional options summarized; the
    pattern, the operands, the required options and `--` with what follows it stay, for `help COMMAND_ID` as for
    `--help` after the words of the command."""
    for command in commands:
        usage = command.get("usage")
        if not isinstance(usage, str):
            continue
        answer = program.run("help", command["id"], "--format", "json", "--non-interactive")
        body = envelope(report, f"{command['id']}: help envelope", answer, expect_ok=True)
        if body is not None:
            lost = synopsis_lost(str(body["data"].get("text", "")), usage)
            report.add(f"{command['id']}: help keeps the pattern, the operands, the required options and -- of the synopsis",
                       not lost, f"no line shows: {lost[:2]}")
    asked = [command for command in commands if isinstance(command.get("usage"), str) and command.get("available", True)
             and not command.get("external") and not command.get("input", {}).get("passthrough")]
    # a line after `--` first, then operands: what a summary of the options is most likely to take with them
    asked.sort(key=lambda command: (not {"--", "[--"} & set(command["usage"].split()),
                                    not command.get("input", {}).get("operands")))
    if not honours_help:
        report.skip("--help after a command keeps the synopsis", "the program does not give the help of a command for --help")
        return
    for command in asked[:3]:
        answer = program.run(*command["pattern"], "--help", "--format", "json", "--non-interactive")
        body = envelope(report, f"{command['id']}: --help envelope", answer, expect_ok=True)
        if body is not None:
            lost = synopsis_lost(str(body["data"].get("text", "")), command["usage"])
            report.add(f"{command['id']}: --help keeps the pattern, the operands, the required options and -- of the synopsis",
                       not lost, f"no line shows: {lost[:2]}")


def check_colors(report: Report, program: Program) -> None:
    """Section 5, Colors: --color on the line, then CLICOLOR_FORCE, then NO_COLOR, then TERM=dumb; nothing in JSON
    is colored. A program may color nothing: what is checked is an order, read from what the program does."""
    escape = "\x1b["
    unset = {"NO_COLOR": "", "CLICOLOR_FORCE": "", "TERM": "xterm-256color"}
    forced = {**unset, "CLICOLOR_FORCE": "1"}
    painted = []
    for words in (("version", "--json"), ("help", "--json"), ("kit-no-such-command", "--json")):
        answer = program.run(*words, "--color", "always", env=forced)
        # an escape written raw, or inside a JSON string, where it reads \u001b
        if any(mark in answer.stdout + answer.stderr for mark in (escape, "\\u001b[", "\\u001B[")):
            painted.append(" ".join(words))
    report.add("nothing in JSON is colored, under --color always and CLICOLOR_FORCE", not painted, f"colored: {painted}")
    never = [program.run(*words, "--color", "never", env={**forced, "NO_COLOR": ""})
             for words in (("help",), ("kit-no-such-command",))]
    report.add("--color never leaves the text plain, CLICOLOR_FORCE set",
               all(escape not in answer.stdout + answer.stderr for answer in never),
               f"stdout {never[0].stdout[:40]!r}")
    always = program.run("help", "--color", "always", env=unset)
    report.add("--color always is not undone by NO_COLOR or TERM=dumb",
               program.run("help", "--color", "always", env={**unset, "NO_COLOR": "1", "TERM": "dumb"}).stdout
               == always.stdout, f"--color always alone: {always.stdout[:40]!r}")
    plain = program.run("help", env=unset)
    force = program.run("help", env=forced)
    if force.stdout == plain.stdout:
        report.skip("CLICOLOR_FORCE comes before NO_COLOR and TERM=dumb", "the program does not honor CLICOLOR_FORCE, which it MAY")
    else:
        both = program.run("help", env={**forced, "NO_COLOR": "1", "TERM": "dumb"})
        report.add("CLICOLOR_FORCE comes before NO_COLOR and TERM=dumb", both.stdout == force.stdout,
                   f"with NO_COLOR and TERM=dumb: {both.stdout[:40]!r}")


def declared_patterns(catalog: dict, commands: list[dict]) -> list[tuple[str, str]]:
    """Every `pattern` of a `string` or `path` value: where it is declared, and the pattern."""
    found = []
    for command in commands:
        for item in command.get("input", {}).get("options", []):
            argument = item.get("argument") or {}
            if argument.get("type") in ("string", "path") and isinstance(argument.get("pattern"), str):
                found.append((f"{command['id']}: {item.get('long')}", argument["pattern"]))
        for operand in command.get("input", {}).get("operands", []):
            if operand.get("type") in ("string", "path") and isinstance(operand.get("pattern"), str):
                found.append((f"{command['id']}: operand {operand.get('name')}", operand["pattern"]))
    for item in catalog.get("globalOptions", []):
        argument = item.get("argument") or {}
        if argument.get("type") in ("string", "path") and isinstance(argument.get("pattern"), str):
            found.append((f"global option {item.get('long')}", argument["pattern"]))
    return found


def check_language(report: Report, program: Program, catalog: dict) -> None:
    """Section 5, Language: --lang, a variable and the locale change the human text and nothing else; a tag the
    program has no language for gives the canonical one; a malformed one is refused; a failure in text keeps
    `PROGRAM: [CODE] ` and a hint line `Label: hint` in every language."""
    def answer(*words: str, env: dict | None = None):
        done = program.run(*words, env=env)
        try:
            return parse_json(done.stdout if done.returncode == 0 else done.stderr)
        except (ValueError, RecursionError):
            return None
    version = answer("version", "--json")
    canonical = version.get("data", {}).get("lang") if isinstance(version, dict) else None
    if not isinstance(canonical, str):
        report.skip("the checks of --lang", "version names no canonical language")
        return
    french = {"LC_ALL": "fr_FR.UTF-8"}
    languages = [(["--lang", tag], None) for tag in (canonical, canonical.upper(), "fr", "de-CH", "zz")] \
        + [([], french), ([], {"LC_ALL": "", "LC_MESSAGES": "fr_FR.UTF-8"}), ([], {"LC_ALL": "", "LANG": "de_DE.UTF-8"})]
    # the language options go before the `--` of __complete, after which every word is one to complete
    for name, words, after in (("describe", ("describe", "--json"), ()), ("version", ("version", "--json"), ()),
                               ("a failure envelope", ("kit-no-such-command", "--json"), ()),
                               ("the commands of help", ("help", "--json"), ()),
                               ("the words of __complete", ("__complete", "--json"), ("--", ""))):
        base = answer(*words, *after)
        if name == "the commands of help":
            pick = lambda body: body.get("data", {}).get("commands") if isinstance(body, dict) else None  # noqa: E731
        else:
            pick = lambda body: body  # noqa: E731
        differ = [" ".join(extra) or ",".join(f"{key}={value}" for key, value in (env or {}).items() if value)
                  for extra, env in languages if pick(answer(*words, *extra, *after, env=env)) != pick(base)]
        report.add(f"{name} is the same in every language", base is not None and not differ, f"differs under {differ[:3]}")
    plain = program.run("help", "--non-interactive")
    for words, env, name in ((["--lang", "zz"], None, "a tag the program has no language for gives the canonical text"),
                             (["--lang", "zz"], french, "the source that decides decides alone: --lang zz under a "
                                                       "French locale gives the canonical text")):
        done = program.run("help", "--non-interactive", *words, env=env)
        report.add(name, done.returncode == 0 and done.stdout == plain.stdout, f"exit {done.returncode}, {done.stdout[:60]!r}")
    lower = program.run("help", "--non-interactive", "--lang", "fr")
    upper = program.run("help", "--non-interactive", "--lang", "FR")
    report.add("a tag is compared regardless of case", lower.returncode == 0 and lower.stdout == upper.stdout,
               f"--lang FR: {upper.stdout[:60]!r}")
    for tag in ("en_US", "e", "english"):
        check_failure(report, f"--lang {tag}, a malformed tag, fails with VALIDATION_FAILED",
                      program.run("version", "--lang", tag, "--json"), "VALIDATION_FAILED")
    lead = f"{catalog.get('program')}: [INVALID_COMMAND] "
    kept = []
    for extra, env in languages:
        lines = program.run("kit-no-such-command", *extra, env=env).stderr.splitlines()
        if not lines or not lines[0].startswith(lead) or \
                (len(lines) > 1 and re.fullmatch(r"[^:]+: \S.*", lines[1]) is None):
            kept.append(" ".join(extra) or str(env))
    report.add("a failure in text keeps PROGRAM: [CODE] and a hint line Label: hint in every language", not kept,
               f"not under {kept[:3]}")


def check_globals_before_help(report: Report, program: Program, catalog: dict) -> None:
    """Section 6: global options only, then --help or --version, read as if that word came first. The global
    options apply; a value is a value; a malformed or repeated option fails at step 2 in the name of help."""
    def answer(*words: str) -> dict:
        done = program.run(*words)
        try:
            body = parse_json(done.stdout if done.returncode == 0 else done.stderr)
            return body if isinstance(body, dict) else {}
        except (ValueError, RecursionError):
            return {}
    whole = program.run("--help", "--non-interactive")
    leading = program.run("--non-interactive", "--help")
    report.add("global options then --help give the help of the program, as --help first does",
               leading.returncode == 0 and leading.stdout == whole.stdout, f"exit {leading.returncode}, "
               f"{leading.stdout[:50]!r}")
    asked = answer("--non-interactive", "--help", "--json")
    plain = answer("help", "--json")
    report.add("global options then --help: the envelope of help, global options applied",
               asked.get("command") == "help" and asked.get("ok") is True
               and asked.get("data", {}).get("commands") == plain.get("data", {}).get("commands"),
               f"command {asked.get('command')!r}, ok {asked.get('ok')!r}")
    for words in (("--non-interactive", "--version", "--json"), ("--color", "never", "--format", "json", "--version")):
        body = answer(*words)
        report.add(f"{' '.join(words)} gives the version", body.get("command") == "version" and body.get("ok") is True
                   and isinstance(body.get("data", {}).get("version"), str), f"command {body.get('command')!r}")
    product = [item for item in catalog.get("globalOptions", []) if item.get("long") not in GLOBAL_OPTIONS
               and item.get("hidden") is not True and item.get("long") != "--version"
               and (not item.get("argument") or item["argument"].get("choices"))]
    if product:
        item = product[0]
        words = [item["long"]] + ([item["argument"]["choices"][0]] if item.get("argument") else [])
        done = program.run(*words, "--non-interactive", "--help")
        report.add(f"a global option of the program's own ({item['long']}) then --help gives the help of the program",
                   done.returncode == 0 and done.stdout == whole.stdout, f"exit {done.returncode}, {done.stdout[:50]!r}")
    else:
        report.skip("a global option of the program's own then --help", "globalOptions has none beyond the trunk to "
                    "write without a value")
    body = answer("--field", "--help", "--json")
    report.add("a word an option takes as its value is no --help: --field --help asks no help",
               not (body.get("command") == "help" and body.get("ok") is True), f"command {body.get('command')!r}")
    for words, what in ((("--lang", "en_US", "--help", "--json"), "a malformed global option"),
                        (("--json", "--json", "--help"), "a repeated global option")):
        check_failure(report, f"{what} before --help fails with VALIDATION_FAILED, in the name of help",
                      program.run(*words), "VALIDATION_FAILED", command="help")
    body = answer("--json", "--version", "--help")
    report.add("--json --version --help gives the help of version",
               body.get("command") == "help" and body.get("ok") is True
               and body.get("data", {}).get("commands") == ["version"], f"command {body.get('command')!r}")
    check_failure(report, "global options, --version and an operand fail with VALIDATION_FAILED, in the name of version",
                  program.run("--lang", "fr", "--version", "kit-extra-operand", "--json"), "VALIDATION_FAILED",
                  command="version")
    completed = program.run("__complete", "--format", "json", "--non-interactive", "--", "--non-interactive", "--v")
    try:
        words = {str(record.get("word")) for record in parse_json(completed.stdout)["data"]["records"]}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        words = set()
    bare = program.run("__complete", "--format", "json", "--non-interactive", "--", "--v")
    try:
        words |= {"" if "--version" in {str(record.get("word")) for record in parse_json(bare.stdout)["data"]["records"]}
                  else "kit-missing-at-the-bare-root"}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        words.add("kit-missing-at-the-bare-root")
    report.add("__complete at the root, after global options or none, offers --version",
               "--version" in words and "kit-missing-at-the-bare-root" not in words, f"offered {sorted(words)[:6]}")


def check_issue(report: Report, name: str, completed: subprocess.CompletedProcess, code: str, issue: str, path: str,
                command: str | None = None) -> None:
    """Section 8, What a refusal names: the refusal, then exactly one entry in error.issues with its code and path."""
    check_failure(report, name, completed, code, command=command)
    try:
        body = parse_json(completed.stderr)
        entries = body["error"].get("issues")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        entries = None
    report.add(f"{name}: error.issues names {issue} at {path}",
               isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict)
               and entries[0].get("code") == issue and entries[0].get("path") == path,
               f"issues {str(entries)[:160]}")


def check_refusal_issues(report: Report, program: Program, commands: list[dict]) -> None:
    """Section 8: each reserved code on a line that runs nothing of the product, one cause per line."""
    for words, issue, path, name in (
            (("kit-no-such-command", "--json"), "UNKNOWN_COMMAND", "kit-no-such-command", "an unknown command"),
            (("version", "--kit-no-such-option", "--json"), "UNKNOWN_OPTION", "--kit-no-such-option", "an unknown option"),
            (("help", "--version", "--json"), "UNKNOWN_OPTION", "--version", "--version after a command"),
            (("help", "-x", "--json"), "NOT_AN_OPTION", "-x", "a word with one dash"),
            (("version", "--json", "--json"), "DUPLICATE_OPTION", "--json", "a repeated option"),
            (("version", "--json", "--format"), "MISSING_VALUE", "--format", "an option without its value"),
            (("version", "--json", "--verbose=maybe"), "VALUE_KIND", "--verbose", "a flag written with another value"),
            (("version", "--color=kit-no-such-choice", "--json"), "VALUE_CHOICE", "--color", "a value outside its choices"),
            (("version", "--lang", "1234", "--json"), "VALUE_PATTERN", "--lang", "a value outside its pattern"),
            (("version", "kit-extra-operand", "--json"), "EXTRA_OPERAND", "operands", "an operand too many"),
            (("version", "--format", "jsonl"), "RENDERING", "--format", "jsonl without records"),
            (("describe", "--field", "kind", "--json"), "RENDERING", "--field", "--field with json")):
        check_issue(report, f"{name} names its cause", program.run(*words),
                    "INVALID_COMMAND" if issue == "UNKNOWN_COMMAND" else "VALIDATION_FAILED", issue, path)
    by_id = {command["id"]: command for command in commands}
    shell = next((item for item in by_id.get("completion", {}).get("input", {}).get("operands", []) if item.get("required")),
                 None)
    if shell is not None:
        check_issue(report, "a required operand absent names its cause", program.run("completion", "--json"),
                    "VALIDATION_FAILED", "MISSING_OPERAND", shell["name"])
    prefix = next((item for item in by_id.get("describe", {}).get("input", {}).get("options", [])
                   if item.get("long") == "--prefix"), None)
    if prefix is not None:
        check_issue(report, "an option without one it requires names its cause",
                    program.run("describe", "--prefix", "kit", "--json"), "VALIDATION_FAILED", "REQUIRES", "--prefix")
        check_issue(report, "an option with an operand it conflicts with names its cause",
                    program.run("describe", "version", "--prefix", "kit", "--summary", "--json"), "VALIDATION_FAILED",
                    "CONFLICTS", "--prefix")
    transaction = next((command for command in commands if isinstance(command.get("effect"), dict)
                        and command.get("available") and not command.get("hidden")), None)
    if transaction is not None:
        check_issue(report, f"{transaction['id']}: --dry-run on a transaction names its cause",
                    program.run(*transaction["pattern"], "--dry-run", "--json"), "VALIDATION_FAILED", "UNKNOWN_OPTION",
                    "--dry-run")
    report.skip("REQUIRED_OPTION, ALL_OR_NONE, AT_MOST_ONE, EXACTLY_ONE, VALUE_RANGE",
                "no built-in command declares what would refuse them; a product's own commands are not run")


def check_patterns(report: Report, program: Program, catalog: dict, commands: list[dict]) -> None:
    """Section 3: every pattern of a value is in the subset, and within the budget every implementation accepts;
    a value with a final newline does not match a pattern that ends in `$`."""
    found = declared_patterns(catalog, commands)
    outside = [f"{where}: {pattern} ({pattern_problem(pattern)})" for where, pattern in found if pattern_problem(pattern)]
    report.add("every pattern of a value is in the subset of section 3", not outside, "; ".join(outside[:3]))
    beyond = [f"{where}: {over_budget(pattern)}" for where, pattern in found
              if not pattern_problem(pattern) and over_budget(pattern)]
    if beyond:
        report.skip("every pattern is within the budget of section 3", "; ".join(beyond[:3]) + ": an implementation "
                    "MAY refuse it")
    check_failure(report, "a value with a final newline does not match a pattern that ends in $",
                  program.run("describe", "--summary", "--prefix", "note\n", "--json"),
                  "VALIDATION_FAILED")


def check_help_words(report: Report, program: Program, commands: list[dict]) -> None:
    """Section 6: what `help` answers for a word. An identifier is its command; a prefix of commands a human is
    shown is their family; any other word fails with INVALID_COMMAND, a topic of the program's own included.
    Section 2: `help COMMAND_ID` shows the command's examples."""
    identifiers = [command["id"] for command in commands]
    shown = [command["id"] for command in commands if not command.get("hidden")]
    prefixes = [identifier.rsplit(".", 1)[0] for identifier in shown if "." in identifier]
    prefixes = [prefix for index, prefix in enumerate(prefixes) if prefix not in identifiers and prefix not in prefixes[:index]]
    if prefixes:
        prefix = prefixes[0]
        family = [identifier for identifier in shown if identifier.startswith(prefix + ".")]
        answer = program.run("help", prefix, "--format", "json", "--non-interactive")
        body = envelope(report, f"help {prefix} envelope", answer, expect_ok=True)
        if body is not None:
            report.add(f"help {prefix} lists the commands of the family {prefix}, in catalog order",
                       body["data"].get("commands") == family, f"commands {str(body['data'].get('commands'))[:160]}")
        begun = prefix[:-1]
        if begun and begun not in identifiers and not any(identifier.startswith(begun + ".") for identifier in identifiers):
            check_failure(report, f"help {begun}, a string that only begins a family, fails with INVALID_COMMAND",
                          program.run("help", begun, "--json"), "INVALID_COMMAND")
    else:
        report.skip("help of a family", "no command of several segments has a prefix that is not itself a command")
    concealed = [identifier.rsplit(".", 1)[0] for identifier in identifiers if "." in identifier
                 and identifier not in shown]
    concealed = [prefix for prefix in concealed if prefix not in identifiers
                 and not any(identifier.startswith(prefix + ".") for identifier in shown)]
    if concealed:
        check_failure(report, f"help {concealed[0]}, a family of hidden commands only, fails with INVALID_COMMAND",
                      program.run("help", concealed[0], "--json"), "INVALID_COMMAND")
    if "conventions" not in identifiers and not any(identifier.startswith("conventions.") for identifier in identifiers):
        check_failure(report, "help of a word that names no command, conventions, fails with INVALID_COMMAND",
                      program.run("help", "conventions", "--json"), "INVALID_COMMAND")
    exemplified = [command for command in commands if command.get("examples") and not command.get("hidden")][:3]
    if not exemplified:
        report.skip("help COMMAND_ID shows the examples", "no command declares examples")
    for command in exemplified:
        answer = program.run("help", command["id"], "--format", "json", "--non-interactive")
        body = envelope(report, f"{command['id']}: help envelope", answer, expect_ok=True)
        if body is not None:
            text = str(body["data"].get("text", ""))
            missing = [" ".join(example["words"]) for example in command["examples"]
                       if not shows_words(text, example["words"])]
            report.add(f"{command['id']}: help shows its examples", not missing, f"not shown: {missing[:2]}")


def check_default_command(report: Report, program: Program, catalog: dict, by_id: dict, honours_help: bool) -> None:
    """Sections 1 and 8: what a catalog may name as its default command, and how a line that names no command is
    read. The kit never runs the default command of a program: every line it sends carries `--help`, and only to
    a program that has shown it honours `--help` after a command. That a line selecting the default and the same
    line after its pattern give the same answer is tried on the reference fixture, by this repository's tests."""
    default = catalog.get("defaultCommand")
    if default is None:
        return
    command = by_id.get(default)
    why = "names no command of the catalog" if command is None \
        else "names a command this build cannot run" if command.get("available") is False \
        else "names a hidden command" if command.get("hidden") is True \
        else "names a command of section 6" if default in SECTION_6 \
        else "names a delegate" if command.get("external") or command["input"].get("passthrough") \
        else "names an execute command" if command.get("effect") == "execute" else ""
    report.add("defaultCommand names an available, visible command of the program's own that reads, streams or plans",
               not why, f"{default!r} {why}")
    if why:
        return
    if not honours_help:
        report.skip("the checks of a line that names no command",
                    "the program has not shown that it honours --help after a command, and every such line would "
                    "run the default command")
        return
    # an option of the default command in first place selects it: its help, the same as after its pattern, and not
    # the general one; global options only before --help are the general help (section 6)
    whole = program.run("--help", "--non-interactive")
    first = next(([item["long"]] if not item.get("argument") else [item["long"], item["argument"]["choices"][0]]
                  for item in command["input"]["options"] if item.get("hidden") is not True
                  and (not item.get("argument") or item["argument"].get("choices"))), None)
    if first is None:
        report.skip("an option of the default command and --help give its help",
                    "the default command has no visible flag nor option with choices to write without a value")
    else:
        implicit = program.run(*first, "--non-interactive", "--help")
        explicit = program.run(*command["pattern"], *first, "--non-interactive", "--help")
        report.add("an option of the default command and --help give its help, as its pattern and --help do",
                   implicit.returncode == 0 and implicit.stdout != "" and implicit.stdout == explicit.stdout
                   and implicit.stdout != whole.stdout,
                   f"{' '.join(first)}: exit {implicit.returncode}, {implicit.stdout[:50]!r}; after the pattern "
                   f"{explicit.stdout[:50]!r}")
    leading = program.run("--non-interactive", "--help")
    report.add("global options then --help give the general help, the default command notwithstanding",
               leading.returncode == 0 and leading.stdout == whole.stdout, f"exit {leading.returncode}, "
               f"{leading.stdout[:50]!r}")
    # --help as the first word stays the general help
    general = program.run("--help", "--json", "--non-interactive")
    try:
        listed = parse_json(general.stdout)["data"]["commands"] if general.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        listed = None
    report.add("--help as the first word gives the general help, not the default command's",
               isinstance(listed, list) and listed != [default], f"commands {str(listed)[:120]}")
    # no word further on is a command, nor an operand of the default before --; a word with one dash is refused
    for words, what, issue, path in (
            (["--json", "kit-bare-word", "--help"], "a bare word after a first option is refused", "UNEXPECTED_OPERAND",
             "operands"),
            (["-x", "--help", "--json"], "a word with one dash in first place is refused", "NOT_AN_OPTION", "-x")):
        refused = program.run(*words, "--non-interactive")
        check_issue(report, f"{what}, in the name of the default command", refused, "VALIDATION_FAILED", issue, path,
                    command=default)
    # an unknown first word is never the default command
    check_failure(report, "an unknown first word fails with INVALID_COMMAND, the default command notwithstanding",
                  program.run("kit-no-such-command", "--help", "--json"), "INVALID_COMMAND")

    def offered(*words: str) -> set:
        answer = program.run("__complete", "--format", "json", "--non-interactive", "--", *words)
        try:
            return {record["word"] for record in parse_json(answer.stdout)["data"]["records"]}
        except (ValueError, KeyError, TypeError):
            return set()
    # completion reads the words as the line is read
    own = {item["long"] for item in command["input"]["options"] if item.get("hidden") is not True}
    root = offered("--")
    report.add("__complete at the root offers the default command's options to a word that starts with a dash",
               own <= root, f"missing {sorted(own - root)[:6]}")
    after = offered("--non-interactive", "")
    explicit = offered(*command["pattern"], "--non-interactive", "")
    report.add("__complete after a first option completes the default command's words",
               after == explicit, f"after the option {sorted(after)[:6]}, after the pattern {sorted(explicit)[:6]}")


def check_delegate_completion(report: Report, program: Program, catalog: dict, commands: list[dict]) -> None:
    """Section 9: after a delegate's pattern the words are the delegate's, the same in every format. That
    the program adds none of its own cannot be told from names: a delegate built on the same trunk has the
    same global options, and an option after its pattern is its own."""
    for command in commands:
        if not command["external"] or not command["available"]:
            continue
        identifier = command["id"]
        answer = program.run("__complete", "--format", "json", "--non-interactive", "--", *command["pattern"], "")
        body = envelope(report, f"{identifier}: __complete after a delegate's pattern", answer, expect_ok=True)
        if body is None:
            continue
        records = body["data"]["records"]
        words = {record.get("word") for record in records}
        text = program.run("__complete", "--format", "text", "--non-interactive", "--", *command["pattern"], "")
        report.add(f"{identifier}: __complete after a delegate's pattern is the same in every format",
                   text.returncode == 0 and text.stdout == text_records(records),
                   f"text {text.stdout[:80]!r}, json {sorted(words)[:6]}")


def plan_fingerprint(completed: subprocess.CompletedProcess):
    """The fingerprint a plan carries, or None when the run gave no plan."""
    try:
        return parse_json(completed.stdout)["data"]["fingerprint"] if completed.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def check_completion_install(report: Report, program: Program, by_id: dict) -> None:
    """Section 6: the reserved installation, where a catalog declares it. The plan is run; --apply is run only
    with a --field (section 5) or an --expect (section 4) the program must refuse before it writes, in a home
    the kit made. An installation that would succeed is never run."""
    command = by_id.get("completion.install")
    if command is None:
        return
    effect = command["effect"] if isinstance(command["effect"], dict) else {}
    report.add("completion.install has the reserved shape",
               command["pattern"] == ["completion", "install"] and effect.get("plan") == "preview"
               and effect.get("apply") == "apply" and command["outputMode"] == "json-envelope",
               f"pattern {command['pattern']}, effect {command['effect']}, outputMode {command['outputMode']}")
    with tempfile.TemporaryDirectory(prefix="agent-cli-install-") as directory:
        for shell in SHELLS:
            home = pathlib.Path(directory) / shell
            home.mkdir()
            env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
                   "XDG_DATA_HOME": str(home / ".local" / "share"), "ZDOTDIR": str(home)}
            plan = program.run("completion", "install", shell, "--format", "json", "--non-interactive", env=env)
            body = envelope(report, f"completion install {shell}: the plan", plan, expect_ok=True)
            written = sorted(tree(home))
            report.add(f"completion install {shell}: the plan writes nothing", not written, f"wrote {written[:4]}")
            if body is None:
                continue
            issues = validate(body["data"], SCHEMAS["completion-install"])
            report.add(f"completion install {shell}: the plan matches schemas/completion-install.json",
                       not issues and body["data"].get("mode") == "plan" and body["data"].get("shell") == shell,
                       issues_text(issues) or f"mode {body['data'].get('mode')!r}, shell {body['data'].get('shell')!r}")
            # ---- a refusal to render never follows a write (section 5) ----
            schema = command.get("outputSchema") if isinstance(command.get("outputSchema"), dict) else {}
            required = [name for name in schema.get("required", []) if isinstance(name, str)]
            declared = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            optional = sorted(name for name in declared if name not in required)
            base = ["completion", "install", shell, "--format", "jsonl", "--non-interactive"]
            plain = ["completion", "install", shell, "--format", "json", "--non-interactive"]
            if required and required[0] in body["data"]:
                shown = program.run(*base, "--field", required[0], env=env)
                report.add(f"completion install {shell}: --field of a member outputSchema requires is rendered",
                           shown.returncode == 0 and shown.stdout == field_jsonl(body["data"][required[0]]),
                           f"--field {required[0]}: exit {shown.returncode}, stdout {shown.stdout[:80]!r}, "
                           f"stderr {shown.stderr[:120]!r}")
            else:
                report.skip(f"completion install {shell}: --field of a member outputSchema requires is rendered",
                            "outputSchema requires no member, so the command accepts no --field")
            root = os.path.realpath(home)
            paths = [entry.get("path") for entry in body["data"].get("files", []) if isinstance(entry, dict)]
            binds = any(item.get("long") == "--expect" for item in command["input"]["options"])
            fingerprint = body["data"].get("fingerprint")
            if binds:
                # ---- the plan is bound to its application (section 4): what needs no --apply ----
                second = plan_fingerprint(program.run(*plain, env=env))
                report.add(f"completion install {shell}: two plans on the same state carry the same fingerprint",
                           isinstance(fingerprint, str) and second == fingerprint,
                           f"first {fingerprint!r}, second {second!r}")
                check_failure(report, f"completion install {shell}: --expect without --apply fails with VALIDATION_FAILED",
                              program.run(*plain, "--expect", "sha256:" + "0" * 64, env=env), "VALIDATION_FAILED")
            if issues or not paths or not all(isinstance(path, str) and os.path.realpath(path).startswith(root + os.sep)
                                              for path in paths):
                report.skip(f"completion install {shell}: --apply with a --field it cannot accept writes nothing",
                            "the plan names no path, or one outside the home the kit made: --apply is not run")
                continue
            # ---- asking how a command is used never performs it (section 6) ----
            program.run("completion", "install", shell, "--apply", "--help", "--non-interactive", env=env)
            written = sorted(tree(home))
            report.add(f"completion install {shell}: --apply --help writes nothing", not written, f"wrote {written[:4]}")
            if written:
                shutil.rmtree(home)
                home.mkdir()
            versioned = program.run("completion", "install", shell, "--apply", "--version", "--format", "json", env=env)
            written = sorted(tree(home))
            check_failure(report, f"completion install {shell}: --apply --version fails with VALIDATION_FAILED",
                          versioned, "VALIDATION_FAILED")
            report.add(f"completion install {shell}: --apply --version writes nothing", not written,
                       f"wrote {written[:4]}")
            if written:
                shutil.rmtree(home)
                home.mkdir()
            for name in ["no-such-member"] + optional[:1]:
                kind = "optional in" if name in declared else "absent from"
                refused = program.run(*base, "--apply", "--field", name, env=env)
                written = sorted(tree(home))
                check_failure(report, f"completion install {shell}: --apply with --field {name}, {kind} outputSchema, "
                              "fails with VALIDATION_FAILED", refused, "VALIDATION_FAILED")
                report.add(f"completion install {shell}: --apply with a --field it cannot accept writes nothing "
                           f"({name})", not written, f"wrote {written[:4]}")
                if written:
                    shutil.rmtree(home)
                    home.mkdir()
            if not binds or not isinstance(fingerprint, str) or len(fingerprint) < 2:
                continue
            # ---- a plan that is not the reviewed one is refused before anything is written (section 4) ----
            other = fingerprint[:-1] + ("0" if fingerprint[-1] != "0" else "1")
            stale = program.run(*plain, "--apply", "--expect", other, env=env)
            written = sorted(tree(home))
            check_failure(report, f"completion install {shell}: --apply with --expect of another fingerprint fails "
                          "with PRECONDITION_FAILED", stale, "PRECONDITION_FAILED")
            report.add(f"completion install {shell}: --apply with --expect of another fingerprint writes nothing",
                       not written, f"wrote {written[:4]}")
            if written:
                shutil.rmtree(home)
                home.mkdir()
            script = next((entry["path"] for entry in body["data"]["files"] if entry.get("kind") == "script"), None)
            if script is None:
                continue
            pathlib.Path(script).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(script).write_text("# written by the agent-cli conformance kit\n", encoding="utf-8")
            third = plan_fingerprint(program.run(*plain, env=env))
            report.add(f"completion install {shell}: the fingerprint changes when the file to write has changed",
                       isinstance(third, str) and third != fingerprint, f"before {fingerprint!r}, after {third!r}")


def trunk_shape(item: dict, expected: dict | None) -> bool:
    """An option has a trunk option's shape: a flag, or the same value type and choices; never repeatable."""
    if item.get("repeatable") is not False:
        return False
    argument = item.get("argument")
    if expected is None:
        return argument is None
    return isinstance(argument, dict) and argument.get("type") == expected["type"] \
        and set(argument.get("choices", [])) == set(expected.get("choices", [])) \
        and argument.get("pattern") == expected.get("pattern")


def option_shape(option: dict) -> dict:
    argument = {key: value for key, value in option.get("argument", {}).items()
                if key != "name" and not key.startswith("x-")}
    if "choices" in argument:
        argument["choices"] = sorted(argument["choices"])
    return {"argument": argument, "repeatable": option["repeatable"]}


def run_kit(program: Program) -> Report:
    report = Report()
    try:
        _run_kit(program, report)
    except OSError as error:
        report.add("program can be run", False, str(error))
    except Exception as error:  # noqa: BLE001 - an answer the kit did not foresee must not end as a traceback
        report.add("the kit completes its run", False,
                   f"{type(error).__name__}: {error}; the checks after this one were not run. An answer of the "
                   "program the kit did not foresee, or a defect of the kit: report it with the program's catalog")
    for failure in getattr(program, "failures", []):
        report.add("invocation completes within the timeout with UTF-8 output", False, failure)
    return report


def _run_kit(program: Program, report: Report) -> Report:
    # ---- describe: the catalog, the summary, each command ----
    catalog_run = program.run("describe", "--format", "json", "--non-interactive")
    if catalog_run.returncode != 0 and not catalog_run.stdout:
        report.add("describe answers", False, f"exit {catalog_run.returncode}: {catalog_run.stderr[:200]!r}")
        return report
    # the catalog is judged just below, descriptor by descriptor, so that one of them does not end the run
    body = envelope(report, "describe envelope", catalog_run, expect_ok=True, judge_data=False)
    if body is None:
        return report
    catalog = answered = body["data"]
    issues = validate(catalog, SCHEMAS["describe"])
    report.add("describe catalog matches schemas/describe.json", not issues, issues_text(issues))
    listed = catalog.get("commands") if isinstance(catalog, dict) and isinstance(catalog.get("commands"), list) else []
    every = [command["id"] for command in listed if isinstance(command, dict) and isinstance(command.get("id"), str)]
    if issues:
        # A descriptor that does not match the schema is left out and the run goes on with the others, when
        # nothing else is wrong with the catalog: one stray member must not hide every other check.
        wrong = {int(match.group(1)) for issue in issues
                 for match in [re.match(r"commands\[(\d+)\]", issue.path)] if match}
        beyond = [issue for issue in issues if not re.match(r"commands\[\d+\]", issue.path)]
        kept = [command for index, command in enumerate(listed) if index not in wrong]
        if beyond or not kept or validate({**catalog, "commands": kept}, SCHEMAS["describe"]):
            report.skip("the checks that read the catalog",
                        "the catalog does not match its schema beyond single descriptors: nothing more is run")
            return report
        for index in sorted(wrong):
            name = listed[index].get("id", f"commands[{index}]") if isinstance(listed[index], dict) else f"commands[{index}]"
            report.skip(f"{name}: the checks on this command", "its descriptor does not match the schema")
        catalog = {**catalog, "commands": kept}
    commands = [command for command in catalog.get("commands", []) if isinstance(command, dict) and "id" in command]
    by_id = {command["id"]: command for command in commands}
    # what an envelope must name is read from every listed descriptor, a left-out one included
    named = [command for command in listed if isinstance(command, dict) and isinstance(command.get("id"), str)
             and isinstance(command.get("pattern"), list) and all(isinstance(word, str) for word in command["pattern"])]
    report.patterns = {command["id"]: command["pattern"] for command in named}
    report.output_modes = {command["id"]: command["outputMode"] for command in named
                           if isinstance(command.get("outputMode"), str)}
    report.verbatim = {identifier for identifier, command in by_id.items()
                       if command.get("external") or command.get("input", {}).get("passthrough")}
    for identifier, command in by_id.items():
        try:
            unknown = unsupported_keywords(command["outputSchema"])
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            report.add(f"{identifier}: outputSchema is well formed", False, str(error))
            continue
        if unknown:
            report.skip(f"{identifier}: declared outputSchema validation", "unsupported: " + ", ".join(unknown))
        else:
            report.output_schemas[identifier] = command["outputSchema"]
    report.add("describe kind is catalog", catalog.get("kind") == "catalog", f"kind {catalog.get('kind')!r}")
    report.add("command identifiers are unique", len(by_id) == len(commands))
    for identifier, pattern in BUILT_INS.items():
        present = identifier in every
        report.add(f"built-in {identifier} is in the catalog", present)
        if identifier in by_id:
            report.add(f"built-in {identifier} has pattern {' '.join(pattern)}", by_id[identifier].get("pattern") == pattern,
                       f"pattern {by_id[identifier].get('pattern')}")
    report.add("catalog lists the global options",
               {item.get("long") for item in catalog.get("globalOptions", [])} >= set(GLOBAL_OPTIONS),
               f"missing {set(GLOBAL_OPTIONS) - {item.get('long') for item in catalog.get('globalOptions', [])}}")
    for item in catalog.get("globalOptions", []):
        long = item.get("long")
        if long in GLOBAL_OPTIONS:
            report.add(f"global option {long} has the contract's shape", trunk_shape(item, GLOBAL_OPTIONS[long]),
                       f"argument {item.get('argument')}, repeatable {item.get('repeatable')!r}")
            if long in GLOBAL_DEFAULTS and "default" in item:
                report.add(f"global option {long} declares the contract's default", item["default"] == GLOBAL_DEFAULTS[long],
                           f"default {item['default']!r}")
    global_longs = {item.get("long") for item in catalog.get("globalOptions", [])}
    product_globals = {item["long"]: item for item in catalog["globalOptions"] if item["long"] not in GLOBAL_OPTIONS}
    for command in commands:
        identifier = command["id"]
        report.add(f"{identifier}: usage equals input.synopsis",
                   command.get("usage") == command.get("input", {}).get("synopsis"))
        report.add(f"{identifier}: exit codes are the contract's", command.get("exitCodes") == EXIT_CODES,
                   f"exitCodes {command.get('exitCodes')}")
        if isinstance(command.get("effect"), dict):
            report.add(f"{identifier}: transaction declares --apply",
                       any(item.get("long") == "--apply" for item in command.get("input", {}).get("options", [])))
        if "protocol" in command:
            report.add(f"{identifier}: a protocol belongs to a protocol-stream command",
                       command.get("outputMode") == "protocol-stream")
        clashes = [item.get("long") for item in command.get("input", {}).get("options", [])
                   if item.get("long") in GLOBAL_OPTIONS and not trunk_shape(item, GLOBAL_OPTIONS[item.get("long")])]
        report.add(f"{identifier}: no option borrows a trunk spelling with another shape", not clashes, f"clashes {clashes}")
        for item in command["input"]["options"]:
            if item["long"] in product_globals:
                declared = product_globals[item["long"]]
                report.add(f"{identifier}: {item['long']} agrees with its product global declaration",
                           json_equal(option_shape(item), option_shape(declared)))
        declared_options = {item.get("long") for item in command.get("input", {}).get("options", [])} | global_longs
        declared_operands = {item.get("name") for item in command.get("input", {}).get("operands", [])}
        unresolved = [entry for item in command.get("input", {}).get("options", [])
                      for entry in list(item.get("requires", [])) if entry not in declared_options]
        unresolved += [entry for item in command.get("input", {}).get("options", [])
                       for entry in list(item.get("conflictsWith", []))
                       if not (isinstance(entry, str) and
                               (entry in declared_options if entry.startswith("--") else entry in declared_operands))]
        unresolved += [entry for rule in command["input"]["constraints"] for entry in rule["options"]
                       if entry not in declared_options]
        report.add(f"{identifier}: requires and conflictsWith name declared options or operands", not unresolved,
                   f"unresolved {unresolved}")
        expect = next((item for item in command["input"]["options"] if item.get("long") == "--expect"), None)
        if expect is not None and isinstance(command["effect"], dict):
            # Section 4: on a transaction --expect binds the application to the plan, and has one shape.
            argument = expect.get("argument") if isinstance(expect.get("argument"), dict) else {}
            schema = command.get("outputSchema") if isinstance(command.get("outputSchema"), dict) else {}
            report.add(f"{identifier}: --expect has the reserved shape and outputSchema requires fingerprint",
                       argument.get("type") == "digest" and argument.get("algorithms") == ["sha256"]
                       and "--apply" in expect.get("requires", []) and expect.get("repeatable") is False
                       and "fingerprint" in schema.get("required", []),
                       f"argument {argument}, requires {expect.get('requires')}, required {schema.get('required')}")
        groups: dict[str, set] = {}
        for item in command["input"]["options"]:
            if item.get("group"):
                groups.setdefault(item["group"], set()).add(item["long"])
        entries = [set(rule["options"]) for rule in command["input"]["constraints"] if rule["kind"] == "all-or-none"]
        report.add(f"{identifier}: every all-or-none entry is exactly one group of options",
                   sorted(map(sorted, entries)) == sorted(map(sorted, groups.values())),
                   f"entries {[sorted(item) for item in entries]}, groups {[sorted(item) for item in groups.values()]}")
        variadic = [index for index, item in enumerate(command["input"]["operands"]) if item["variadic"]]
        report.add(f"{identifier}: at most the last operand is variadic",
                   not variadic or variadic == [len(command["input"]["operands"]) - 1])
        check_hidden_options(report, program, command)
        wrong = [f"{' '.join(example['words'])}: {'; '.join(found)}" for example in command.get("examples", [])
                 for found in [example_issues(command, catalog["globalOptions"], example["words"])] if found]
        if command.get("examples"):
            report.add(f"{identifier}: every example is an invocation the command accepts", not wrong,
                       " | ".join(wrong)[:400])
        one = program.run("describe", identifier, "--format", "json", "--non-interactive")
        body = envelope(report, f"{identifier}: describe {identifier}", one, expect_ok=True)
        if body is not None:
            data = body["data"]
            report.add(f"{identifier}: describe {identifier} returns the catalog's descriptor",
                       data.get("kind") == "command" and json_equal(data.get("commands"), [command])
                       and not any(key in data for key in ("globalOptions", "invariants", "output")),
                       "kind, descriptor or inventory members differ")
            report.add(f"{identifier}: describe {identifier} carries the catalog's defaultCommand",
                       data.get("defaultCommand") == catalog.get("defaultCommand"),
                       f"{data.get('defaultCommand')!r}, catalog {catalog.get('defaultCommand')!r}")
    summary = program.run("describe", "--summary", "--format", "json", "--compact", "--non-interactive")
    body = envelope(report, "describe --summary envelope", summary, expect_ok=True)
    if body is not None:
        data = body["data"]
        issues = validate(data, SCHEMAS["describe"])
        report.add("describe --summary matches schemas/describe.json", not issues, issues_text(issues))
        report.add("describe --summary kind is summary", data.get("kind") == "summary")
        report.add("describe --summary carries the catalog's defaultCommand",
                   data.get("defaultCommand") == catalog.get("defaultCommand"),
                   f"{data.get('defaultCommand')!r}, catalog {catalog.get('defaultCommand')!r}")
        report.add("describe --summary lists the same identifiers",
                   [command.get("id") for command in data.get("commands", [])] == every)
        report.add("describe --summary omits schemas and exit codes",
                   not any("outputSchema" in command or "exitCodes" in command for command in data.get("commands", [])))
        report.add("describe --summary omits examples",
                   not any("examples" in command for command in data.get("commands", [])))
        report.add("--compact renders one line", summary.stdout.count("\n") <= 1)
    describe_options = {item.get("long"): item for item in by_id.get("describe", {}).get("input", {}).get("options", [])}
    prefix_option = describe_options.get("--prefix", {})
    report.add("describe declares --prefix",
               prefix_option.get("argument", {}).get("type") == "string"
               and prefix_option.get("argument", {}).get("pattern")
               == r"^[a-z]([a-z0-9.-]*[a-z0-9-])?$"
               and "--summary" in prefix_option.get("requires", [])
               and "COMMAND_ID" in prefix_option.get("conflictsWith", []),
               f"option {prefix_option!r}")
    namespaces = [identifier.split(".", 1)[0] for identifier in by_id if "." in identifier]
    prefixes = namespaces or list(by_id)[:1]
    if prefixes:
        prefix = prefixes[0]
        expected = [identifier for identifier in by_id if identifier == prefix or identifier.startswith(prefix + ".")]
        filtered = program.run("describe", "--summary", "--prefix", prefix, "--format", "json", "--compact",
                               "--non-interactive")
        body = envelope(report, "describe filtered summary envelope", filtered, expect_ok=True)
        if body is not None:
            data = body["data"]
            issues = validate(data, SCHEMAS["describe"])
            report.add("describe filtered summary matches schemas/describe.json", not issues, issues_text(issues))
            report.add("describe filtered summary identifies its filter",
                       data.get("kind") == "summary"
                       and data.get("filter") == {"kind": "command-prefix", "value": prefix})
            report.add("describe filtered summary selects the namespace in catalog order",
                       [item.get("id") for item in data.get("commands", [])] == expected)
            report.add("describe filtered summary omits schemas and exit codes",
                       not any("outputSchema" in item or "exitCodes" in item for item in data.get("commands", [])))
            report.add("describe filtered summary omits examples",
                       not any("examples" in item for item in data.get("commands", [])))
            report.add("describe filtered summary omits catalog-only members",
                       not any(key in data for key in ("globalOptions", "invariants", "output")))
            report.add("describe filtered summary carries the catalog's defaultCommand",
                       data.get("defaultCommand") == catalog.get("defaultCommand"),
                       f"{data.get('defaultCommand')!r}, catalog {catalog.get('defaultCommand')!r}")
        check_failure(report, "describe --prefix of a known prefix without --summary fails with VALIDATION_FAILED",
                      program.run("describe", "--prefix", prefix, "--format", "json"), "VALIDATION_FAILED")
    check_failure(report, "describe --prefix of an unknown prefix without --summary still fails with VALIDATION_FAILED",
                  program.run("describe", "--prefix", "no-such-prefix", "--format", "json"), "VALIDATION_FAILED")
    check_failure(report, "describe rejects an invalid command prefix with VALIDATION_FAILED",
                  program.run("describe", "--summary", "--prefix", "no-such-prefix.", "--format", "json"),
                  "VALIDATION_FAILED")
    check_failure(report, "describe --prefix conflicts with COMMAND_ID",
                  program.run("describe", "help", "--summary", "--prefix", "help", "--format", "json"),
                  "VALIDATION_FAILED")
    check_failure(report, "describe of an unknown prefix fails with INVALID_COMMAND",
                  program.run("describe", "--summary", "--prefix", "no-such-prefix", "--format", "json"),
                  "INVALID_COMMAND")
    check_failure(report, "describe of an unknown identifier fails with INVALID_COMMAND",
                  program.run("describe", "no.such.command", "--format", "json"), "INVALID_COMMAND")
    # ---- version, help ----
    candidates = program.run("__complete", "--format", "json", "--", "")
    candidate_body = envelope(report, "__complete envelope", candidates, expect_ok=True)
    version = program.run("version", "--format", "json")
    body = envelope(report, "version envelope", version, expect_ok=True)
    if body is None:
        report.skip("the checks of --verbose, --progress, --pager, --field and the text renderings of version",
                    "they compare with the version envelope, which failed")
    if body is not None:
        issues = validate(body["data"], SCHEMAS["version"])
        report.add("version data matches schemas/version.json", not issues, issues_text(issues))
        report.add("version data agrees with describe",
                   body["data"].get("version") == catalog.get("version") and body["data"].get("program") == catalog.get("program"))
        alias = program.run("version", "--json")
        envelope(report, "version --json envelope", alias, expect_ok=True)
        report.add("--json is the exact alias of --format json", alias.stdout == version.stdout)
        compact = program.run("version", "--json", "--compact")
        pretty_false = program.run("version", "--json", "--pretty=false")
        envelope(report, "version --compact envelope", compact, expect_ok=True)
        envelope(report, "version --pretty=false envelope", pretty_false, expect_ok=True)
        report.add("--pretty=false equals --compact", compact.stdout == pretty_false.stdout and compact.stdout.count("\n") <= 1)
        flag = program.run("--version", "--json")
        envelope(report, "--version envelope", flag, expect_ok=True)
        report.add("--version equals version", flag.stdout == version.stdout)
        verbose_json = program.run("version", "--verbose", "--json")
        if envelope(report, "--verbose writes nothing in JSON mode", verbose_json, expect_ok=True) is not None:
            report.add("--verbose leaves the JSON envelope unchanged", verbose_json.stdout == version.stdout,
                       f"stdout {verbose_json.stdout[:60]!r}")
        check_failure(report, "--verbose leaves a JSON failure envelope alone on stderr",
                      program.run("no-such-command", "--verbose", "--json"), "INVALID_COMMAND")
        jsonl_verbose = program.run("__complete", "--verbose", "--format", "jsonl", "--non-interactive", "--", "")
        if candidate_body is not None:
            check_jsonl(report, "--verbose writes nothing in jsonl mode and preserves records",
                        jsonl_verbose, candidate_body["data"]["records"])
        plain_text = program.run("version", "--format", "text", "--non-interactive")
        verbose_text = program.run("version", "--verbose", "--format", "text", "--non-interactive")
        report.add("--verbose is accepted in text mode and leaves stdout unchanged",
                   verbose_text.returncode == 0 and verbose_text.stdout == plain_text.stdout,
                   f"exit {verbose_text.returncode}, stdout {verbose_text.stdout[:60]!r}")
        failure_prefix = f"{catalog.get('program')}: ["
        report.add("--verbose diagnostics are not failure renderings",
                   not any(line.startswith(failure_prefix) for line in verbose_text.stderr.splitlines()),
                   verbose_text.stderr[:120])
        progress_json = program.run("version", "--progress", "always", "--json")
        if envelope(report, "--progress always writes nothing in JSON mode", progress_json, expect_ok=True) is not None:
            report.add("--progress leaves the JSON envelope unchanged", progress_json.stdout == version.stdout,
                       f"stdout {progress_json.stdout[:60]!r}")
        progress_always = program.run("version", "--progress", "always", "--format", "text", "--non-interactive")
        report.add("--progress always is accepted in text mode and leaves stdout unchanged",
                   progress_always.returncode == 0 and progress_always.stdout == plain_text.stdout,
                   f"exit {progress_always.returncode}, stdout {progress_always.stdout[:60]!r}")
        report.add("--progress lines are not failure renderings",
                   not any(line.startswith(failure_prefix) for line in progress_always.stderr.splitlines()),
                   progress_always.stderr[:120])
        progress_never = program.run("version", "--progress=never", "--format", "text", "--non-interactive")
        report.add("--progress never is accepted and silent",
                   progress_never.returncode == 0 and progress_never.stdout == plain_text.stdout
                   and progress_never.stderr == "",
                   f"exit {progress_never.returncode}, stderr {progress_never.stderr[:80]!r}")
        check_failure(report, "--progress always leaves a JSON failure envelope alone on stderr",
                      program.run("no-such-command", "--progress", "always", "--json"), "INVALID_COMMAND")
        jsonl_progress = program.run("__complete", "--progress", "always", "--format", "jsonl", "--non-interactive", "--", "")
        if candidate_body is not None:
            check_jsonl(report, "--progress always writes nothing in jsonl mode and preserves records",
                        jsonl_progress, candidate_body["data"]["records"])
        pager_json = program.run("version", "--pager", "always", "--json")
        if envelope(report, "--pager always pages nothing in JSON mode", pager_json, expect_ok=True) is not None:
            report.add("--pager leaves the JSON envelope unchanged", pager_json.stdout == version.stdout,
                       f"stdout {pager_json.stdout[:60]!r}")
        pager_never = program.run("version", "--pager=never", "--format", "text", "--non-interactive")
        report.add("--pager never is accepted and leaves stdout unchanged",
                   pager_never.returncode == 0 and pager_never.stdout == plain_text.stdout
                   and pager_never.stderr == "",
                   f"exit {pager_never.returncode}, stdout {pager_never.stdout[:60]!r}")
        check_pager_in_pipe(report, program)
        check_field(report, program, answered)  # what describe answers, a left-out descriptor included
        verbose_false = program.run("version", "--verbose=false", "--format", "text", "--non-interactive")
        report.add("--verbose=false is accepted and silent",
                   verbose_false.returncode == 0 and verbose_false.stdout == plain_text.stdout
                   and verbose_false.stderr == "",
                   f"exit {verbose_false.returncode}, stderr {verbose_false.stderr[:80]!r}")
    honours_help = False
    help_run = program.run("help", "--format", "json")
    body = envelope(report, "help envelope", help_run, expect_ok=True)
    if body is None:
        report.skip("the checks of --help and of what a help names", "they compare with the help envelope, which failed")
    if body is not None:
        data = body["data"]
        report.add("help data has text and commands",
                   isinstance(data.get("text"), str) and bool(data.get("text")) and isinstance(data.get("commands"), list))
        # ---- `commands` names the commands the text shows (section 6) ----
        listed = data.get("commands") if isinstance(data.get("commands"), list) else []
        hidden = {command["id"] for command in named if command.get("hidden") is True}
        strangers = [item for item in listed if item not in every or item in hidden]
        report.add("help lists identifiers of the catalog, none of them hidden", not strangers, f"listed {strangers[:6]}")
        text = str(data.get("text", ""))
        told = [" ".join(command["pattern"]) for command in named if command.get("hidden") is True and command["pattern"]
                and re.search(r"(?<![\w-])" + re.escape(" ".join(command["pattern"])) + r"(?![\w-])", text)]
        report.add("the text of the general help names no hidden command", not told, f"names {told[:4]}")
        about = program.run("help", "version", "--format", "json", "--non-interactive")
        about_body = envelope(report, "help version envelope", about, expect_ok=True)
        if about_body is not None:
            report.add("help version names version alone in data.commands",
                       about_body["data"].get("commands") == ["version"],
                       f"commands {str(about_body['data'].get('commands'))[:120]}")
        help_alias = program.run("--help", "--format", "json")
        envelope(report, "--help envelope", help_alias, expect_ok=True)
        report.add("--help equals help", help_alias.stdout == help_run.stdout)
        # ---- --help after a command gives its help, and the command does not run (section 6) ----
        asked = program.run("version", "--help", "--format", "json", "--non-interactive")
        try:
            answer = parse_json(asked.stdout) if asked.returncode == 0 else {}
            shown = answer.get("data", {})
        except (ValueError, AttributeError):
            answer, shown = {}, {}
        report.add("version --help: the envelope names help, whose data it carries", answer.get("command") == "help",
                   f"command {answer.get('command')!r}")
        honours_help = report.add("version --help gives the help of version, not the identity of the product",
                                  isinstance(shown, dict) and isinstance(shown.get("text"), str) and "version" not in shown,
                                  f"exit {asked.returncode}, data members {sorted(shown) if isinstance(shown, dict) else shown!r}")
        report.add("version --help names version alone in data.commands",
                   isinstance(shown, dict) and shown.get("commands") == ["version"],
                   f"commands {str(shown.get('commands') if isinstance(shown, dict) else shown)[:120]}")
    for words in (("version",), ("help",), ("describe", "--summary")):
        text_run = program.run(*words, "--format", "text", "--non-interactive")
        report.add(f"text success of {' '.join(words)} is on stdout with stderr empty",
                   text_run.returncode == 0 and text_run.stdout.strip() != "" and text_run.stderr == "",
                   f"exit {text_run.returncode}, stdout {text_run.stdout[:40]!r}, stderr {text_run.stderr[:80]!r}")
    # ---- the failures the contract prescribes ----
    check_failure(report, "unknown command fails with INVALID_COMMAND", program.run("no-such-command", "--json"), "INVALID_COMMAND")
    check_failure(report, "unsupported option fails with VALIDATION_FAILED",
                  program.run("version", "--no-such-option", "--json"), "VALIDATION_FAILED")
    check_failure(report, "jsonl on a json-envelope command fails with VALIDATION_FAILED",
                  program.run("version", "--format", "jsonl"), "VALIDATION_FAILED")
    # ---- the order of the refusals, around --help and --version (sections 6 and 8) ----
    check_failure(report, "version with an operand fails with VALIDATION_FAILED",
                  program.run("version", "kit-extra-operand", "--json"), "VALIDATION_FAILED")
    # on `help`, which takes an identifier: a program that reads `-x` as an operand answers INVALID_COMMAND
    check_failure(report, "a word that starts with one dash is refused with VALIDATION_FAILED",
                  program.run("help", "-x", "--json"), "VALIDATION_FAILED")
    # two options that set the same thing: the last one written wins (section 8)
    last_text = program.run("version", "--json", "--format", "text", "--non-interactive")
    last_json = program.run("version", "--format", "text", "--json", "--non-interactive")
    report.add("the last written of --json and --format wins",
               last_text.returncode == 0 and not last_text.stdout.lstrip().startswith("{")
               and last_json.returncode == 0 and last_json.stdout.lstrip().startswith("{"),
               f"--json --format text: {last_text.stdout[:40]!r}; --format text --json: {last_json.stdout[:40]!r}")
    indented = program.run("version", "--json", "--compact", "--pretty")
    single = program.run("version", "--json", "--pretty", "--compact")
    report.add("the last written of --compact and --pretty wins",
               indented.returncode == 0 and indented.stdout.count("\n") > 1
               and single.returncode == 0 and single.stdout.count("\n") <= 1,
               f"--compact --pretty: {indented.stdout.count(chr(10))} lines; --pretty --compact: "
               f"{single.stdout.count(chr(10))} lines")
    check_failure(report, "--version after a command fails with VALIDATION_FAILED",
                  program.run("help", "--version", "--json"), "VALIDATION_FAILED")
    check_failure(report, "help of an unknown identifier fails with INVALID_COMMAND",
                  program.run("help", "kit-no-such-command", "--json"), "INVALID_COMMAND")
    check_help_words(report, program, commands)
    check_help_synopsis(report, program, commands, honours_help)
    check_patterns(report, program, catalog, commands)
    check_language(report, program, catalog)
    check_globals_before_help(report, program, catalog)
    check_refusal_issues(report, program, commands)
    check_colors(report, program)
    check_failure(report, "an option the command does not have fails before --help and names the command",
                  program.run("version", "--kit-no-such-option", "--help", "--json"), "VALIDATION_FAILED")
    incomplete = program.run("completion", "--help", "--format", "json", "--non-interactive")
    incomplete_body = envelope(report, "completion --help envelope", incomplete, expect_ok=True)
    if incomplete_body is not None:
        report.add("--help gives the help of a command whose line lacks a required operand",
                   incomplete_body["data"].get("commands") == ["completion"],
                   f"commands {str(incomplete_body['data'].get('commands'))[:120]}")
    if "--summary" in prefix_option.get("requires", []):
        lacking = program.run("describe", "--prefix", "version", "--help", "--format", "json", "--non-interactive")
        lacking_body = envelope(report, "describe --prefix version --help envelope", lacking, expect_ok=True)
        if lacking_body is not None:
            report.add("--help gives the help of a command whose line lacks an option another one requires",
                       lacking_body["data"].get("commands") == ["describe"],
                       f"commands {str(lacking_body['data'].get('commands'))[:120]}")
    check_failure(report, "under --help, jsonl without --field is refused as it is for help",
                  program.run("version", "--help", "--format", "jsonl"), "VALIDATION_FAILED", command="help")
    member = program.run("version", "--help", "--format", "jsonl", "--field", "commands")
    report.add("under --help, --field commands renders the identifier",
               member.returncode == 0 and member.stdout == '"version"\n' and member.stderr == "",
               f"exit {member.returncode}, stdout {member.stdout[:60]!r}, stderr {member.stderr[:80]!r}")
    # ---- a command this build cannot run fails instead of running (section 8) ----
    for identifier, command in by_id.items():
        if command.get("available") is not False:
            continue
        name = f"{identifier}: an unavailable command fails and does not run"
        needs = any(item.get("required") for item in command["input"]["operands"] + command["input"]["options"])
        if command["effect"] != "read" or identifier in report.verbatim or command["outputMode"] == "protocol-stream" \
                or needs:
            report.skip(name, "the kit only invokes an unavailable command that reads and needs no operand")
            continue
        refused = program.run(*command["pattern"], "--format", "json", "--non-interactive")
        if refused.returncode != 1:
            report.add(name, False, f"exit {refused.returncode}, expected 1")
            continue
        refused_body = envelope(report, name, refused, expect_ok=False)
        if refused_body is not None:
            code = refused_body["error"]["code"]
            report.add(name, code not in ("VALIDATION_FAILED", "INVALID_COMMAND", "UNEXPECTED"),
                       f"code {code}: the line is valid and the command exists, the build cannot run it")
        # step 5 comes before step 6: the rendering of a command that cannot run is never reached
        if command["outputMode"] != "json-records":
            rendered = program.run(*command["pattern"], "--format", "jsonl", "--non-interactive")
            if rendered.returncode != 1:
                report.add(f"{identifier}: an unavailable command names its cause, not its rendering", False,
                           f"exit {rendered.returncode}, expected 1")
            else:
                rendered_body = envelope(report, f"{identifier}: an unavailable command names its cause, not its rendering",
                                         rendered, expect_ok=False)
                if rendered_body is not None:
                    code = rendered_body["error"]["code"]
                    report.add(f"{identifier}: an unavailable command names its cause, not its rendering",
                               code != "VALIDATION_FAILED", f"code {code} for --format jsonl")
        # step 3 comes before step 5: the help of a command that cannot run is given
        helped = program.run(*command["pattern"], "--help", "--format", "json", "--non-interactive")
        helped_body = envelope(report, f"{identifier}: the help of an unavailable command envelope", helped, expect_ok=True)
        if helped_body is not None:
            report.add(f"{identifier}: the help of an unavailable command is given",
                       helped_body["data"].get("commands") == [identifier],
                       f"commands {str(helped_body['data'].get('commands'))[:120]}")
    for long, argument in GLOBAL_OPTIONS.items():
        words = [long, argument["choices"][0] if argument.get("choices") else "x"] if argument else [long]
        tail = [] if long == "--json" else ["--json"]
        if long == "--field":
            # with --json the line is refused for --field itself: only a line that would render tells a repetition
            words, tail = ["--field", "version"], ["--format", "jsonl"]
        elif long == "--lang":
            words = ["--lang", "en"]  # a well-formed tag, which only its repetition refuses
        check_failure(report, f"duplicate {long} fails with VALIDATION_FAILED",
                      program.run("version", *words, *words, *tail), "VALIDATION_FAILED")
    for long in ("--format", "--color", "--progress", "--pager"):
        check_failure(report, f"invalid {long} choice fails with VALIDATION_FAILED",
                      program.run("version", f"{long}=invalid-choice", "--json"), "VALIDATION_FAILED")
    transactions = [command for command in commands if isinstance(command.get("effect"), dict)]
    if transactions:
        identifier = transactions[0]["id"]
        check_failure(report, f"{identifier}: --dry-run is refused with VALIDATION_FAILED",
                      program.run(*transactions[0]["pattern"], "--dry-run", "--json"), "VALIDATION_FAILED")
    text = program.run("no-such-command")
    report.add("text failure is 'PROGRAM: [CODE] message' on stderr",
               text.returncode == 1 and text.stdout == "" and text.stderr.startswith(f"{catalog.get('program')}: [INVALID_COMMAND] "),
               text.stderr[:120])
    # ---- completion ----
    scripts = {}
    for shell in SHELLS:
        script = program.run("completion", shell)
        if report.add(f"completion {shell} prints a script", script.returncode == 0 and script.stdout.strip() != ""
                      and script.stderr == "", f"exit {script.returncode}, stderr {script.stderr[:80]!r}"):
            scripts[shell] = script.stdout
    offered_ids = [item["id"] for item in commands if not item["hidden"] and item["available"]]
    withheld_ids = [item["id"] for item in commands if item["hidden"] or not item["available"]]
    for built_in in ("help", "describe"):
        missing, unexpected = [], []
        for identifier in offered_ids[:3]:
            answer = program.run("__complete", "--format", "json", "--non-interactive", "--", built_in, identifier[:2])
            try:
                words = {record.get("word") for record in parse_json(answer.stdout)["data"]["records"]}
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                words = set()
            if identifier not in words:
                missing.append(identifier)
        for identifier in withheld_ids[:4]:
            answer = program.run("__complete", "--format", "json", "--non-interactive", "--", built_in, identifier[:-1])
            try:
                words = {record.get("word") for record in parse_json(answer.stdout)["data"]["records"]}
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                words = set()
            if identifier in words:
                unexpected.append(identifier)
        report.add(f"__complete after {built_in} offers the command identifiers", not missing, f"missing {missing}")
        answer = program.run("__complete", "--format", "json", "--non-interactive", "--", built_in, "")
        try:
            words = {str(record.get("word")) for record in parse_json(answer.stdout)["data"]["records"]}
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            words = set()
        # every listed identifier, a descriptor left out for its schema included: what is judged here is a family
        others = sorted(word for word in words if not word.startswith("-") and word not in every)
        report.add(f"__complete after {built_in} offers identifiers only, no family", not others, f"offered {others[:6]}")
        report.add(f"__complete after {built_in} offers no hidden or unavailable identifier", not unexpected,
                   f"offered {unexpected}")
    check_completion_scripts(report, program, catalog, commands, scripts)
    check_delegate_completion(report, program, catalog, commands)
    check_completion_install(report, program, by_id)
    check_default_command(report, program, catalog, by_id, honours_help)
    body = candidate_body
    if body is not None:
        issues = validate(body["data"], SCHEMAS["records"])
        report.add("__complete data matches schemas/records.json", not issues, issues_text(issues))
        words = {record.get("word") for record in body["data"].get("records", [])}
        visible = {command["pattern"][0] for command in commands if not command["hidden"] and command["available"]}
        report.add("__complete offers the visible command words", visible <= words, f"missing {visible - words}")
        # section 6, "command words": after the first words of a command of several, the next one
        begun: dict[tuple, set] = {}
        for command in commands:
            if not command["hidden"] and command["available"]:
                for size in range(1, len(command["pattern"])):
                    begun.setdefault(tuple(command["pattern"][:size]), set()).add(command["pattern"][size])
        for given, following in sorted(begun.items())[:4]:
            deeper = program.run("__complete", "--format", "json", "--non-interactive", "--", *given, "")
            try:
                offered = {record["word"] for record in parse_json(deeper.stdout)["data"]["records"]}
            except (ValueError, KeyError, TypeError):
                offered = set()
            report.add(f"__complete after {' '.join(given)} offers the next word of its commands", following <= offered,
                       f"missing {sorted(following - offered)}, offered {sorted(offered)[:8]}")
        # section 6, "choices": of an option's value after that option, of an operand where it begins
        expecting = []
        for command in commands:
            if command["hidden"] or not command["available"] or command["external"] or command["input"]["passthrough"]:
                continue
            for option in command["input"]["options"] + catalog["globalOptions"]:
                if option.get("argument", {}).get("choices") and not option.get("hidden"):
                    expecting.append(([*command["pattern"], option["long"]], option["argument"]["choices"]))
                    break
            first = command["input"]["operands"][:1]
            if first and first[0].get("choices"):
                expecting.append((command["pattern"], first[0]["choices"]))
        for given, choices in expecting[:1] + [entry for entry in expecting if entry[0][-1][:2] != "--"][:2]:
            answer = program.run("__complete", "--format", "json", "--non-interactive", "--", *given, "")
            try:
                offered = {record["word"] for record in parse_json(answer.stdout)["data"]["records"]}
            except (ValueError, KeyError, TypeError):
                offered = set()
            report.add(f"__complete after {' '.join(given)} offers the declared choices", set(choices) <= offered,
                       f"missing {sorted(set(choices) - offered)}, offered {sorted(offered)[:8]}")
        excluded = {command["pattern"][0] for command in commands if command["hidden"] or not command["available"]} - visible
        report.add("__complete omits hidden and unavailable command words", not excluded & words,
                   f"unexpected {excluded & words}")
        jsonl = program.run("__complete", "--format", "jsonl", "--", "")
        check_jsonl(report, "__complete --format jsonl renders the same records, one per line", jsonl, body["data"]["records"])
        text_run = program.run("__complete", "--format", "text", "--non-interactive", "--", "")
        report.add("__complete --format text into a pipe renders one plain line per record, no header",
                   text_run.returncode == 0 and text_run.stderr == "" and text_run.stdout == text_records(body["data"]["records"]),
                   f"stdout {text_run.stdout[:80]!r}, stderr {text_run.stderr[:80]!r}")
    return report


def main(argv: list[str]) -> int:
    as_json, report_path, timeout = False, None, 10.0
    command = []
    index = 0
    try:
        while index < len(argv):
            argument = argv[index]
            if argument == "--":
                command.extend(argv[index + 1:])
                break
            if argument == "--json":
                as_json = True
            elif argument in ("--report", "--timeout"):
                index += 1
                if argument == "--report":
                    report_path = pathlib.Path(argv[index])
                else:
                    timeout = float(argv[index])
                    if not math.isfinite(timeout) or timeout <= 0:
                        raise ValueError("timeout must be a positive finite number")
            else:
                command.append(argument)
            index += 1
    except (IndexError, ValueError) as error:
        print(f"conformance: invalid kit arguments ({error})", file=sys.stderr)
        return 2
    if not command:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    program = Program(command, timeout=timeout)
    try:
        probe = program.run("version", "--non-interactive")
    except OSError as error:
        print(f"conformance: cannot run {shlex.join(command)}: {error.strerror}", file=sys.stderr)
        return 2
    if probe.returncode not in (0, 1) and not probe.stdout and not probe.stderr:
        print(f"conformance: cannot run {shlex.join(command)}", file=sys.stderr)
        return 2
    report = run_kit(program)
    passed = sum(check["passed"] is True for check in report.checks)
    failed = sum(check["passed"] is False for check in report.checks)
    skipped = sum(check["passed"] is None for check in report.checks)
    summary = {"reportVersion": 1, "program": command, "contract": "agent-cli/v2", "passed": report.passed,
               "checks": report.checks, "counts": {"passed": passed, "failed": failed, "skipped": skipped},
               "scope": {"catalog": "all descriptors", "invocations": "built-ins and safe hidden-option probes",
                         "skipped": [f"{check['name']}: {check['detail']}" for check in report.checks
                                     if check["passed"] is None],
                         "notChecked": ["product business behavior and writes",
                                        "the translations of a program, which its own tests hold; that LANGUAGE is "
                                        "not read; the variable an implementation honors for the language; --lang "
                                        "on a protocol stream and handed to a delegate",
                                        "what a protocol stream or a delegate does with its stdio and its exit "
                                        "status",
                                        "terminal rendering (tested separately by implementations)",
                                        "declarations the program never emits: a kit sees what a program chooses "
                                        "to show, so a framework checks its own output over every declaration "
                                        "it offers",
                                        "completion in a shell that is not installed (skipped per shell), and a "
                                        "bash script registered otherwise than by `complete -F`",
                                        "completion after a delegate's pattern inside a shell, and whether a "
                                        "program adds words of its own to its delegate's",
                                        "whether an installed completion script is stale after an upgrade",
                                        "the writes of `completion install --apply`: the kit runs the plan, and "
                                        "`--apply` only with an option the program must refuse before it writes, "
                                        "after it has read in the plan that every path lies in the home it made; "
                                        "a program that plans there and writes elsewhere is not caught",
                                        "a refusal to render after a write on any other command, and a format "
                                        "the environment selects",
                                        "whether a fingerprint covers the action and the state on a product's own "
                                        "transactions, and an `--apply --expect` that succeeds",
                                        "a failure in the middle of a `jsonl` rendering",
                                        "an example beyond its declared grammar: what the command checks itself, "
                                        "the words after a delegate's or a passthrough pattern, a value of a kind "
                                        "whose grammar the contract leaves open, and whether `help` shows it",
                                        "`--help` and `--version` after a command that may write, except "
                                        "`completion install`",
                                        "running a program's default command: the kit sends a line that names no "
                                        "command only with --help, and only to a program that honours it",
                                        "the order of the refusals beyond the lines above, and an unavailable "
                                        "command that may write, takes an operand or owns its stdout"]}}
    if report_path:
        try:
            report_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        except OSError as error:
            print(f"conformance: cannot write report: {error}", file=sys.stderr)
            return 2
    if as_json:
        print(json.dumps(summary, indent=2))
    else:
        for check in report.checks:
            mark = "SKIP" if check["passed"] is None else "ok  " if check["passed"] else "FAIL"
            print(f"{mark} {check['name']}" + (f"  ({check['detail']})" if check["detail"] and not check["passed"] else ""))
        print(f"conformance: {passed} passed, {failed} failed, {skipped} skipped")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
