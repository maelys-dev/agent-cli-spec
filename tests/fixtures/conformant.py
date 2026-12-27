#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The smallest program that passes the conformance kit.

A fixture for the kit's own tests: a catalog of the built-ins plus one
transaction, the envelopes, the failures the contract prescribes, the
completion. CONFORMANT_BREAK names a deliberate defect to inject, so the
tests can prove that the kit sees it. CONFORMANT_COMPLETION=static makes
`completion SHELL` print a script that carries its candidates instead of one
that calls `__complete`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

BREAK = os.environ.get("CONFORMANT_BREAK", "")
# Section 5, Language: the canonical language, the others the program has, and the pattern of a tag
CANONICAL, LANGUAGES = "en", ("en", "fr")
TAG = "^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?$"
HUMAN = CANONICAL
PROGRAM = "conformant"
EXIT_CODES = {"0": "command completed", "1": "execution failed", "2": "valid report with violations"}


def option(long, summary, argument=None, default=None, requires=(), conflicts=(), hidden=False, group=None):
    item = {"long": long, "required": False, "repeatable": False, "summary": summary,
            "requires": list(requires), "conflictsWith": list(conflicts)}
    if argument:
        item["argument"] = argument
    if hidden:
        item["hidden"] = True
    if group:
        item["group"] = group
    if default is not None:
        item["default"] = default
    return item


GLOBAL_OPTIONS = [
    option("--format", "Rendering.", {"name": "VALUE", "type": "choice", "choices": ["text", "json", "jsonl"]}, "text"),
    option("--json", "Alias of --format json."), option("--compact", "One line."), option("--pretty", "Indent."),
    option("--non-interactive", "Never prompt."), option("--verbose", "Details of the run on stderr."),
    option("--progress", "Progress on stderr.", {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]},
           "auto"),
    option("--pager", "Pager on a terminal.", {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]},
           "auto"),
    option("--color", "Colors.", {"name": "VALUE", "type": "choice", "choices": ["auto", "always", "never"]}, "auto"),
    option("--field", "Render one member of data.", {"name": "NAME", "type": "string"}),
    option("--help", "Help."),
] + ([] if BREAK == "lang-missing" else [option("--lang", "Language of the human text.",
                                                {"name": "TAG", "type": "string", "pattern": TAG})])


def command(identifier, pattern, usage, purpose, effect, operands=(), options=(), constraints=(), hidden=False,
            mode="json-envelope", passthrough=False, external=False, protocol=None):
    entry = {"id": identifier, "pattern": pattern, "usage": usage, "purpose": purpose, "effect": effect,
             "outputMode": mode, "external": external, "hidden": hidden, "available": True,
             "input": {"synopsis": usage, "operands": list(operands), "options": list(options),
                       "constraints": list(constraints),
                       "passthrough": passthrough},
             "outputSchema": {"type": "object"}, "exitCodes": dict(EXIT_CODES)}
    if protocol:
        entry["protocol"] = protocol
    return entry


CATALOG = [
    command("help", ["help"], "help [COMMAND_ID] | --help", "Help.", "read",
            [{"name": "COMMAND_ID", "required": False, "variadic": False, "summary": "Identifier."}]),
    command("version", ["version"], "version | --version", "Identity.", "read"),
    command("describe", ["describe"], "describe [COMMAND_ID] [--summary] [--prefix PREFIX]", "Catalog.", "read",
            [{"name": "COMMAND_ID", "required": False, "variadic": False, "summary": "Identifier."}],
            [option("--summary", "Without schemas."),
             option("--prefix", "Select a command namespace.",
                    {"name": "PREFIX", "type": "string",
                     "pattern": "^[a-z]([a-z0-9.-]*[a-z0-9-])?$"},
                    requires=["--summary"], conflicts=["COMMAND_ID"]),
             option("--trace", "Trace the catalog lookup.", hidden=True)],
            [{"kind": "requires", "options": ["--prefix", "--summary"]}]),
    command("completion", ["completion"], "completion SHELL", "Completion script.", "read",
            [{"name": "SHELL", "required": True, "variadic": False, "summary": "Shell.", "type": "choice",
              "choices": ["bash", "zsh", "fish"]}]),
    command("complete.candidates", ["__complete"], "__complete -- WORDS...", "Candidates.", "read",
            [{"name": "WORDS", "required": False, "variadic": True, "summary": "Words."}], hidden=True, mode="json-records"),
    command("note.write", ["note", "write"], "note write FILE [--apply]", "Store a note.", {"plan": "preview", "apply": "apply"},
            [{"name": "FILE", "required": True, "variadic": False, "summary": "File.", "type": "path"}],
            [option("--apply", "Write.")]),
]
# Every member the contract allows, so that the schema and the kit meet each of them once.
CATALOG.append(command(
    "limits", ["limits"], "limits TARGET [REF] [LABEL] [SUM] [COUNT...] [--lenient|--strict] [--paired-a --paired-b]",
    "Exercise every declaration the contract allows.", "read",
    [{"name": "TARGET", "required": True, "variadic": False, "summary": "Target.", "type": "choice",
      "choices": ["near", "far"]},
     {"name": "REF", "required": False, "variadic": False, "summary": "A digest of either width.",
      "type": "digest", "algorithms": ["sha256", "sha1"]},
     {"name": "LABEL", "required": False, "variadic": False, "summary": "A matched label.",
      "type": "string", "pattern": "^[a-z][a-z0-9-]*$"},
     {"name": "SUM", "required": False, "variadic": False, "summary": "A fixed-width hex sum.",
      "type": "hex", "digits": 64},
     {"name": "COUNT", "required": False, "variadic": True, "summary": "Counts.", "type": "unsigned",
      "minimum": 0, "maximum": 64, "x-unit": "items"}],
    [option("--lenient", "Loosen.", conflicts=["--strict"]),
     option("--strict", "Tighten.", conflicts=["--lenient"]),
     option("--paired-a", "First of the pair.", group="pair"),
     option("--paired-b", "Second of the pair.", group="pair"),
     option("--digest", "A digest of either width.",
            {"name": "DIGEST", "type": "digest", "algorithms": ["sha256", "sha1"]}),
     option("--sum", "A fixed-width hex sum.", {"name": "SUM", "type": "hex", "digits": 64}),
     option("--budget", "A size.", {"name": "SIZE", "type": "size"}, "1M"),
     option("--wait", "A duration.", {"name": "WAIT", "type": "duration"}, "5s"),
     option("--root", "An absolute path.", {"name": "ROOT", "type": "absolute-path"}),
     option("--name", "A matched name.", {"name": "NAME", "type": "string",
                                          "pattern": "^[a-z][0-9a-z-]*\\d?$" if BREAK == "pattern-outside-subset"
                                          else "^[a-z][a-z0-9-]*$"}),
     option("--depth", "A bounded integer.", {"name": "DEPTH", "type": "integer", "minimum": -8, "maximum": 8}),
     option("--report", "Where the report goes.", {"name": "FILE", "type": "path"}, requires=["--strict"]),
     option("--sha", "A sha256.", {"name": "SHA", "type": "sha256", "x-hint": "lowercase"}),
     option("--signed", "An explicit boolean.", {"name": "FLAG", "type": "boolean"}, "true")],
    [{"kind": "at-most-one", "options": ["--lenient", "--strict"]},
     {"kind": "all-or-none", "options": ["--paired-a", "--paired-b"]},
     {"kind": "exactly-one", "options": ["--digest", "--sum"], "x-note": "one width or the other"},
     {"kind": "requires", "options": ["--report", "--strict"]}],
))
CATALOG.append(command("serve", ["serve"], "serve", "Hand stdio to a protocol.", "stream",
                       mode="protocol-stream", protocol="mcp-json-rpc"))
CATALOG.append(command("tool", ["tool"], "tool -- ARGS...", "Delegate to a child.", "execute",
                       mode="protocol-stream", external=True, passthrough=True))
CATALOG.append(command("stamp", ["stamp"], "stamp", "Run an action that is not a transaction.", "execute"))
CATALOG.append(command("note.commit", ["note", "commit"], "note commit FILE [--apply]", "Record a commit.",
                       {"plan": "preview", "apply": "commit", "x-proof": "revision"},
                       [{"name": "FILE", "required": True, "variadic": False, "summary": "File.", "type": "path"}],
                       [option("--apply", "Commit.")]))
CATALOG[-4]["input"]["x-form"] = "exhaustive"
CATALOG[-4]["x-since"] = "2.4.1"

CATALOG.append(command("completion.install", ["completion", "install"], "completion install SHELL [--apply]",
                       "Install the completion script.", {"plan": "preview", "apply": "apply"},
                       [{"name": "SHELL", "required": True, "variadic": False, "summary": "Shell.", "type": "choice",
                         "choices": ["bash", "zsh", "fish"]}],
                       [option("--apply", "Write the script and the startup block."),
                        option("--expect", "Apply only the plan that carries this fingerprint.",
                               {"name": "FINGERPRINT", "type": "digest", "algorithms": ["sha256"]},
                               requires=["--apply"])],
                       [{"kind": "requires", "options": ["--expect", "--apply"]}]))
CATALOG[-1]["outputSchema"] = {"type": "object",
                               "required": ["mode", "shell", "files", "catalog", "activate", "fingerprint"],
                               "properties": {"changed": {"type": "boolean"}}}
if BREAK == "expect-without-fingerprint":
    CATALOG[-1]["outputSchema"]["required"].remove("fingerprint")
# A line after `--` (section 8), which the help keeps when it summarizes the options (section 6).
CATALOG.append(command("probe", ["probe"], "probe [--cwd PATH] [-- PROGRAM [ARG...]]", "Say what a line would start.",
                       "read",
                       [{"name": "PROGRAM", "required": False, "variadic": False, "summary": "Program."},
                        {"name": "ARG", "required": False, "variadic": True, "summary": "Its arguments."}],
                       [option("--cwd", "Where it would start.", {"name": "PATH", "type": "path"})]))
for transaction in ("note.write", "note.commit"):
    next(item for item in CATALOG if item["id"] == transaction)["outputSchema"] = {
        "type": "object", "required": ["mode", "changed"]}

EXAMPLES = {
    "describe": [{"words": ["describe", "--summary", "--prefix", "note"], "summary": "List the note commands."},
                 {"words": ["describe", "note.write", "--format", "json"], "summary": "Describe one command."}],
    "note.write": [{"words": ["note", "write", "notes/today.txt"], "summary": "Plan the note."},
                   {"words": ["note", "write", "notes/today.txt", "--apply"], "summary": "Write the note.",
                    "x-since": "2.11.0"}],
    "completion.install": [{"words": ["completion", "install", "zsh", "--apply", "--expect", "sha256:" + "ab" * 32],
                            "summary": "Install the completion the plan showed."}],
    "tool": [{"words": ["tool", "--version"], "summary": "Ask the child its version."}],
}
if BREAK == "example-unknown-option":
    EXAMPLES["note.write"][1]["words"].append("--force")
if BREAK == "example-missing-operand":
    EXAMPLES["note.write"][0]["words"].pop()
if BREAK == "example-bad-choice":
    EXAMPLES["completion.install"][0]["words"][2] = "tcsh"
if BREAK == "example-unmet-requires":
    EXAMPLES["describe"][0]["words"].remove("--summary")
if BREAK == "example-other-command":
    EXAMPLES["note.write"][0]["words"][1] = "commit"
for item in CATALOG:
    if item["id"] in EXAMPLES:
        item["examples"] = EXAMPLES[item["id"]]

offline = command("offline", ["offline"], "offline", "Unavailable in this build.", "read")
offline.update(available=False, unavailableReason="fixture build has no offline backend")
CATALOG.append(offline)

# A default command (sections 1 and 8). The reference fixture declares none, so that every line reads as it
# always did; a variant of it declares the command CONFORMANT_DEFAULT names, and refuses one it may not.
DEFAULT = os.environ.get("CONFORMANT_DEFAULT") or None
SECTION_6 = {"help", "version", "describe", "completion", "complete.candidates", "completion.install"}


def default_problem(identifier):
    """Why a command may not be the default, or None."""
    item = next((entry for entry in CATALOG if entry["id"] == identifier), None)
    if item is None:
        return "names no command of the catalog"
    if not item["available"]:
        return "names a command this build cannot run"
    if item["hidden"]:
        return "names a hidden command"
    if identifier in SECTION_6:
        return "names a command of section 6"
    if item["external"] or item["input"]["passthrough"]:
        return "names a delegate"
    if item["effect"] == "execute":
        return "names an execute command"
    return None
if BREAK == "exit-codes":
    CATALOG[1]["exitCodes"] = {"0": "command completed"}
if BREAK == "extra-member":
    CATALOG[1]["repository"] = "none"
if BREAK == "delegate-stream":
    next(item for item in CATALOG if item["external"])["effect"] = "stream"
if BREAK == "delegate-protocol":
    next(item for item in CATALOG if item["external"])["protocol"] = "mcp-json-rpc"
if BREAK == "hidden-leak":
    CATALOG[2]["usage"] = CATALOG[2]["input"]["synopsis"] = CATALOG[2]["usage"] + " [--trace]"
if BREAK == "missing-output-schema":
    for item in CATALOG:
        item.pop("outputSchema")
if BREAK == "output-schema":
    CATALOG[1]["outputSchema"]["required"] = ["neverReturned"]


def offered(item):
    return BREAK == "hidden-leak" or not item.get("hidden")


def help_synopsis(usage):
    """Section 6: the synopsis a help shows. The whole usage, or with CONFORMANT_HELP=short the optional options
    summarized: a bracketed group whose first word is an option leaves each alternative for `[options]`. With
    CONFORMANT_HELP=folded the line is folded after its second word, its continuation indented deeper."""
    if os.environ.get("CONFORMANT_HELP") == "folded":
        first, _, rest = usage.partition(" ")
        second, _, rest = rest.partition(" ")
        return f"{first} {second}".rstrip() + (f"\n      {rest}" if rest else "")
    if os.environ.get("CONFORMANT_HELP") != "short" and BREAK not in ("help-synopsis-drops-separator",
                                                                  "help-options-after-separator"):
        return usage
    alternatives = []
    for alternative in usage.split(" | "):
        units, unit, depth = [], "", 0
        for char in alternative + " ":
            if char == " " and depth == 0:
                units.append(unit)
                unit = ""
                continue
            depth += 1 if char == "[" else -1 if char == "]" and depth > 0 else 0
            unit += char
        # one defect takes `[-- PROGRAM [ARG...]]` for an option, its first word starting with two dashes
        option_group = r"\[--" if BREAK == "help-synopsis-drops-separator" else r"\[--[A-Za-z0-9]"
        dropped = [index for index, item in enumerate(units) if re.match(option_group, item)]
        kept = [item for index, item in enumerate(units) if index not in dropped]
        if dropped and BREAK == "help-options-after-separator":
            kept.append("[options]")  # the other writes the summary last, after `--`, where nothing is an option
        elif dropped:
            kept.insert(dropped[0], "[options]")
        alternatives.append(" ".join(kept))
    return " | ".join(alternatives)


def envelope(command_id, ok, exit_code, payload, compact):
    body = {"schemaVersion": 2, "contract": "agent-cli/v2", "command": command_id, "ok": ok, "exitCode": exit_code}
    if BREAK == "envelope-types":
        body.update(ok=int(ok), exitCode=False if exit_code == 0 else exit_code)
    if BREAK == "empty-command":
        body["command"] = ""
    body["data" if ok else "error"] = payload
    return json.dumps(body, indent=None if compact else 2, separators=(",", ":") if compact else None) + "\n"


def locale_tag(value):
    """Section 5, Language: a locale `language_TERRITORY.codeset@modifier` reads as `language-TERRITORY`; `C`,
    `POSIX`, a `C.` locale and one that does not read so give the canonical language (None)."""
    if value in ("C", "POSIX") or value.startswith("C."):
        return None
    match = re.fullmatch(r"([A-Za-z]{2,3})(?:_([A-Za-z]{2}|[0-9]{3}))?(?:\.[^@]*)?(?:@.*)?", value)
    return None if match is None else match.group(1) + ("-" + match.group(2) if match.group(2) else "")


def human_language(asked):
    """Section 5, Language: the first source set and not empty decides alone, looked up as RFC 4647 says."""
    tag = asked
    if not tag:
        for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
            if os.environ.get(name, ""):
                tag = locale_tag(os.environ[name])
                break
    if not tag:
        return CANONICAL
    parts = tag.split("-") if BREAK == "lang-case" else tag.lower().split("-")
    while parts:
        if "-".join(parts) in LANGUAGES:
            return "-".join(parts)
        parts.pop()
    if asked and BREAK == "lang-next-source":
        return human_language(None)
    return CANONICAL


def colors(option, stream):
    """Section 5: whether a text rendering is colored, decided by the first of the line's --color, CLICOLOR_FORCE,
    NO_COLOR and TERM=dumb that applies, and otherwise by the stream being a terminal."""
    force = os.environ.get("CLICOLOR_FORCE", "") not in ("", "0")
    plain = os.environ.get("NO_COLOR", "") != ""
    if BREAK == "color-no-color-first" and plain:
        return False
    if BREAK == "color-force-first" and force:
        return True
    if option in ("always", "never"):
        return option == "always"
    if BREAK == "color-no-color-over-force" and plain:
        return False
    if force:
        return True
    if plain or os.environ.get("TERM") == "dumb":
        return False
    return stream.isatty()


def fail(command_id, code, message, fmt, compact, hint="read describe.", issue=None):
    """A failure envelope; `issue` is (code, path), the first cause section 8 names for a refusal of the line."""
    if BREAK == "code-drift" and code == "INVALID_COMMAND":
        code = "INVALID_PATH"
    french = HUMAN == "fr"
    if fmt == "text":
        # Section 5, Language: `PROGRAM: [CODE] ` and a hint line `Label: hint` in every language
        lead = f"Erreur [{code}]" if french and BREAK == "lang-prefix" else f"{PROGRAM}: [{code}]"
        sys.stderr.write(f"{lead} {message}\n{'Conseil :' if french else 'Hint:'} {hint}\n")
    else:
        if french and BREAK == "lang-envelope":
            message = "Échec : " + message
        error = {"code": code, "message": message, "hint": hint}
        if issue is not None and BREAK != "issues-missing":
            reason = "VALUE_PROBLEM" if BREAK == "issues-unlisted-code" else issue[0]
            path = issue[1].lstrip("-") if BREAK == "issues-path-without-dashes" else issue[1]
            error["issues"] = [{"code": reason, "path": path, "message": message}]
        sys.stderr.write(envelope(command_id, False, 1, error, compact))
    return 1


def value_issue(problem):
    """Section 8: the reserved code of what kind_problem found."""
    if problem == "without its value":
        return "MISSING_VALUE"
    if problem.startswith("not one of"):
        return "VALUE_CHOICE"
    if problem == "beyond its declared range":
        return "VALUE_RANGE"
    if problem.startswith("not matching"):
        return "VALUE_PATTERN"
    return "VALUE_KIND"


SHELLS = ("bash", "zsh", "fish")
VERSION = "1.0.0"

DYNAMIC = {
    "bash": r"""# bash completion for @PROG@
_@FN@_complete() {
    local -a words
    words=("${COMP_WORDS[@]:1:COMP_CWORD}")
    local IFS=$'\n'
    COMPREPLY=($(@PROG@ __complete -- "${words[@]}" 2>/dev/null))
@STALE@@FALLBACK@}
complete -o filenames -F _@FN@_complete @PROG@
""",
    "zsh": r"""#compdef @PROG@
# zsh completion for @PROG@: source it after compinit
_@FN@() {
    local -a candidates
    candidates=("${(@f)$(@PROG@ __complete -- "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    [[ -n ${candidates[1]} ]] || candidates=()
@STALE@@FALLBACK@}
compdef _@FN@ @PROG@
""",
    "fish": r"""# fish completion for @PROG@
function __@FN@_complete
    set -l tokens (commandline -opc)
    set -l cur (commandline -ct)
    set -l out (@PROG@ __complete -- $tokens[2..-1] "$cur" 2>/dev/null)
@STALE@@FALLBACK@end
complete -c @PROG@ -f -a '(__@FN@_complete)'
""",
}
STALE = {
    "bash": "    [ ${#COMPREPLY[@]} -eq 0 ] || COMPREPLY[${#COMPREPLY[@]}]=stale-word\n",
    "zsh": "    (( ${#candidates} )) && candidates+=(stale-word)\n",
    "fish": "    test (count $out) -gt 0; and set -a out stale-word\n",
}
FALLBACK = {
    "bash": """    if [ ${#COMPREPLY[@]} -eq 0 ]; then
        COMPREPLY=($(compgen -f -- "${COMP_WORDS[COMP_CWORD]}"))
    fi
""",
    "zsh": """    if (( ${#candidates} )); then compadd -a candidates; else _files; fi
""",
    "fish": """    if test (count $out) -gt 0
        printf '%s\\n' $out
    else
        __fish_complete_path "$cur"
    end
""",
}
NO_FALLBACK = {"bash": "", "zsh": "    compadd -a candidates\n", "fish": "    printf '%s\\n' $out\n"}

# A script that carries its candidates: one row per command, in catalog order, `words|kind|pattern|options`.
STATIC = {
    "bash": r"""# bash completion for @PROG@@STAMP@
_@FN@_complete() {
    local IFS=' ' cur="${COMP_WORDS[COMP_CWORD]}" count=$((COMP_CWORD - 1)) n kind pat longs first word found=""
    local prev="" option choices valued="" values="" size=0
    local -a given words
    given=("${COMP_WORDS[@]:1:count}")
    words=("${COMP_WORDS[@]:1:COMP_CWORD}")
    COMPREPLY=()
    while IFS='|' read -r n kind pat longs first; do
        [ "$count" -ge "$n" ] || continue
        [ "${given[*]:0:n}" = "$pat" ] || continue
        found=$kind
        size=$n
        break
    done <<'CATALOG'
@ROWS@
CATALOG
    [ "$count" -gt 0 ] && prev="${given[count-1]}"
    while IFS='|' read -r option choices; do
        [ "$option" = "$prev" ] && valued=1 && values=$choices
    done <<'VALUES'
@VALUES@
VALUES
    case "$found" in
        options)
            if [ -n "$valued" ]; then
                for word in $values; do
                    case "$word" in "$cur"*) COMPREPLY[${#COMPREPLY[@]}]=$word ;; esac
                done
            else
                [ "$count" -eq "$size" ] && longs="$longs $first"
                for word in $longs; do
                    case "$word" in -*) case " ${given[*]} " in *" $word "*) continue ;; esac ;; esac
                    case "$word" in "$cur"*) COMPREPLY[${#COMPREPLY[@]}]=$word ;; esac
                done
            fi ;;
        none) ;;
        delegate)
            IFS=$'\n'
            COMPREPLY=($(@PROG@ __complete -- "${words[@]}" 2>/dev/null)) ;;
        *)
            if [ "$count" -eq 0 ]; then
                for word in @TOP@; do
                    case "$word" in "$cur"*) COMPREPLY[${#COMPREPLY[@]}]=$word ;; esac
                done
            fi ;;
    esac
    if [ ${#COMPREPLY[@]} -eq 0 ]; then
        IFS=$'\n'
        COMPREPLY=($(compgen -f -- "$cur"))
    fi
}
complete -o filenames -F _@FN@_complete @PROG@
""",
    "zsh": r"""#compdef @PROG@
# zsh completion for @PROG@@STAMP@: source it after compinit
_@FN@() {
    local cur=${words[CURRENT]} row n kind pat longs first word found= entry valued= values= size=0
    local -a given candidates parts
    given=("${(@)words[2,CURRENT-1]}")
    for row in @ROWS@; do
        parts=("${(@s:|:)row}")
        n=$parts[1]
        (( ${#given} >= n )) || continue
        [[ "${(j: :)given[1,n]}" == "$parts[3]" ]] || continue
        found=$parts[2]
        longs=$parts[4]
        first=$parts[5]
        size=$n
        break
    done
    for entry in @VALUES@; do
        if (( ${#given} )) && [[ ${entry%%|*} == "${given[-1]}" ]]; then valued=1; values=${entry#*|}; fi
    done
    case $found in
        options)
            if [[ -n $valued ]]; then
                for word in ${=values}; do
                    [[ $word == "$cur"* ]] && candidates+=($word)
                done
            else
                (( ${#given} == size )) && longs="$longs $first"
                for word in ${=longs}; do
                    [[ $word == -* ]] && (( ${given[(Ie)$word]} )) && continue
                    [[ $word == "$cur"* ]] && candidates+=($word)
                done
            fi ;;
        none) ;;
        delegate)
            candidates=("${(@f)$(@PROG@ __complete -- "${(@)words[2,CURRENT]}" 2>/dev/null)}")
            [[ -n ${candidates[1]} ]] || candidates=() ;;
        *)
            if (( ${#given} == 0 )); then
                for word in @TOP@; do
                    [[ $word == "$cur"* ]] && candidates+=($word)
                done
            fi ;;
    esac
    if (( ${#candidates} )); then compadd -a candidates; else _files; fi
}
compdef _@FN@ @PROG@
""",
    "fish": r"""# fish completion for @PROG@@STAMP@
function __@FN@_complete
    set -l tokens (commandline -opc)
    set -l cur (commandline -ct)
    set -l given $tokens[2..-1]
    set -l found ""
    set -l longs
    set -l first
    set -l size 0
    set -l valued ""
    set -l values
    set -l out
    for row in @ROWS@
        set -l parts (string split -- '|' $row)
        test (count $given) -ge $parts[1]; or continue
        test (string join -- ' ' $given[1..$parts[1]]) = "$parts[3]"; or continue
        set found $parts[2]
        set longs (string split -- ' ' $parts[4])
        set first (string split -- ' ' $parts[5])
        set size $parts[1]
        break
    end
    if test (count $given) -gt 0
        for entry in @VALUES@
            set -l pair (string split -m 1 -- '|' $entry)
            if test "$pair[1]" = "$given[-1]"
                set valued 1
                set values (string split -- ' ' $pair[2])
            end
        end
    end
    switch "$found"
        case options
            if test -n "$valued"
                for word in $values
                    test -n "$word"; and string match -q -- "$cur*" $word; and set -a out $word
                end
            else
                test (count $given) -eq $size; and set -a longs $first
                for word in $longs
                    test -n "$word"; or continue
                    if string match -q -- '-*' $word; and contains -- $word $given
                        continue
                    end
                    string match -q -- "$cur*" $word; and set -a out $word
                end
            end
        case none
        case delegate
            set out (@PROG@ __complete -- $given "$cur" 2>/dev/null)
        case '*'
            if test (count $given) -eq 0
                for word in @TOP@
                    string match -q -- "$cur*" $word; and set -a out $word
                end
            end
    end
    if test (count $out) -gt 0
        printf '%s\n' $out
    else
        __fish_complete_path "$cur"
    end
end
complete -c @PROG@ -f -a '(__@FN@_complete)'
""",
}


def global_prefix(words):
    """Section 6: how many words at the start of a line are global options, each with its value when it takes one;
    `--help` is not counted, being the word that selects help."""
    declared = {item["long"]: item for item in GLOBAL_OPTIONS if item["long"] != "--help"}
    index = 0
    while index < len(words):
        name, equals, _ = words[index].partition("=")
        if name not in declared:
            break
        index += 2 if declared[name].get("argument") and not equals else 1
    return min(index, len(words))


def next_words(given):
    """The command words that may follow these: the next word of every command a human can be shown whose
    pattern starts with them and goes on (section 6, "command words")."""
    if BREAK == "completion-first-word-only":
        return {entry["pattern"][0] for entry in CATALOG if not entry["hidden"] and entry["available"]}
    return {entry["pattern"][len(given)] for entry in CATALOG
            if not entry["hidden"] and entry["available"] and len(entry["pattern"]) > len(given)
            and entry["pattern"][:len(given)] == list(given)}


def candidate_words(item):
    """What `__complete` offers after a command's pattern: its visible options, the global ones, the next word
    of a longer command, and after `help` and `describe` the identifiers of the commands a human can be shown
    (section 6)."""
    words = {entry["long"] for entry in item["input"]["options"] if offered(entry)}
    words |= {entry["long"] for entry in GLOBAL_OPTIONS}
    if BREAK != "completion-first-word-only":
        words |= next_words(item["pattern"])
    if item["id"] in ("help", "describe"):
        words |= {entry["id"] for entry in CATALOG
                  if not entry["hidden"] and (entry["available"] or BREAK == "identifier-unavailable")}
        if item["id"] == "help" and BREAK == "complete-help-family":
            words |= {entry["id"].split(".")[0] for entry in CATALOG if "." in entry["id"] and not entry["hidden"]}
    return words


# The options that take a value, with the choices of those that have some: what completion offers after one
# of them. One spelling means one thing across this program's commands, which the assertion holds.
VALUED = {}
for _item in list(GLOBAL_OPTIONS) + [entry for _command in CATALOG for entry in _command["input"]["options"]]:
    if _item.get("argument"):
        assert VALUED.setdefault(_item["long"], _item["argument"].get("choices", [])) == _item["argument"].get("choices", [])


def completion_script(shell):
    """The script of `completion SHELL`: it calls `__complete`, or carries the catalog's candidates."""
    function = PROGRAM.replace("-", "_")
    static = os.environ.get("CONFORMANT_COMPLETION") == "static" or BREAK == "completion-static-no-version"
    if not static:
        text = DYNAMIC[shell]
        text = text.replace("@STALE@", STALE[shell] if BREAK == "completion-stale-word" else "")
        text = text.replace("@FALLBACK@", NO_FALLBACK[shell] if BREAK == "completion-no-fallback" else FALLBACK[shell])
        return text.replace("@PROG@", PROGRAM).replace("@FN@", function)
    rows = []
    for item in CATALOG:
        kind = "delegate" if item["external"] else "options" if item["available"] else "none"
        longs = sorted(candidate_words(item))
        first = item["input"]["operands"][0].get("choices", []) if item["input"]["operands"] else []
        rows.append(f"{len(item['pattern'])}|{kind}|{' '.join(item['pattern'])}|{' '.join(longs)}|{' '.join(first)}")
    # the first words of a longer command, which are no command themselves: `note` of `note write`
    patterns = [item["pattern"] for item in CATALOG]
    begun = sorted({tuple(pattern[:size]) for pattern in patterns for size in range(1, len(pattern))
                    if pattern[:size] not in patterns})
    rows += [f"{len(words)}|options|{' '.join(words)}|{' '.join(sorted(next_words(words)))}|" for words in begun]
    # a script takes the first row that fits: the longest pattern first, `completion install` before `completion`
    rows.sort(key=lambda row: -int(row.split("|")[0]))
    top = sorted({item["pattern"][0] for item in CATALOG if not item["hidden"] and item["available"]})
    stamp = "" if BREAK == "completion-static-no-version" else f", carrying the candidates of catalog version {VERSION}"
    text = STATIC[shell].replace("@STAMP@", stamp).replace("@TOP@", " ".join(top))
    text = text.replace("@ROWS@", "\n".join(rows) if shell == "bash" else " ".join(f"'{row}'" for row in rows))
    values = [f"{long}|{' '.join(choices)}" for long, choices in sorted(VALUED.items())]
    text = text.replace("@VALUES@", "\n".join(values) if shell == "bash" else " ".join(f"'{value}'" for value in values))
    return text.replace("@PROG@", PROGRAM).replace("@FN@", function)


def install_completion(shell, apply):
    """`completion install SHELL`: the plan names every path and writes nothing; --apply writes."""
    home = os.environ.get("HOME") or os.path.expanduser("~")
    if shell == "fish":
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        script_path, rc_path = os.path.join(config, "fish", "completions", f"{PROGRAM}.fish"), None
    else:
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        script_path = os.path.join(data_home, PROGRAM, f"completion.{shell}")
        rc_path = os.path.join(home, ".bashrc") if shell == "bash" \
            else os.path.join(os.environ.get("ZDOTDIR") or home, ".zshrc")

    def read(path):
        try:
            with open(path, encoding="utf-8") as stream:
                return stream.read()
        except OSError:
            return None

    def write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.{os.getpid()}.tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)

    script = completion_script(shell)
    current = read(script_path)
    writes = [(script_path, script, "script", "create" if current is None else "unchanged" if current == script else "update")]
    if rc_path:
        begin, end = f"# >>> {PROGRAM} completion >>>\n", f"# <<< {PROGRAM} completion <<<\n"
        block = begin + f'[ -r "{script_path}" ] && . "{script_path}"\n' + end
        current = read(rc_path)
        if current is None:
            wanted, action = block, "create"
        elif begin in current and end in current:
            wanted = current[:current.index(begin)] + block + current[current.index(end) + len(end):]
            action = "unchanged" if wanted == current else "update"
        else:
            wanted, action = current + ("" if not current or current.endswith("\n") else "\n") + block, "update"
        writes.append((rc_path, wanted, "managed-block", action))
    # Section 4: the fingerprint covers what would be written and what is there, and is computed before the write.
    state = [[path, kind, action, hashlib.sha256(text.encode("utf-8")).hexdigest(),
              None if read(path) is None else hashlib.sha256(read(path).encode("utf-8")).hexdigest()]
             for path, text, kind, action in writes]
    fingerprint = "sha256:" + hashlib.sha256(json.dumps([shell, state], separators=(",", ":")).encode("utf-8")).hexdigest()
    if BREAK == "fingerprint-constant":
        fingerprint = "sha256:" + "1" * 64
    if apply or BREAK == "install-plan-writes":
        for path, text, _kind, action in writes:
            if action != "unchanged":
                write(path, text)
    files = [{"path": path, "kind": kind, "action": action} for path, _text, kind, action in writes]
    if BREAK == "install-plan-no-paths":
        files = [{key: value for key, value in entry.items() if key != "path"} for entry in files]
    return {"mode": "apply" if apply else "plan", "shell": shell, "files": files, "catalog": {"version": VERSION},
            "activate": f"source {rc_path or script_path}", "fingerprint": fingerprint,
            "changed": bool(apply) and any(action != "unchanged" for _p, _t, _k, action in writes)}


def cell(value):
    if isinstance(value, str):
        text = value.replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
        return "".join(f"\\u{ord(char):04x}" if ord(char) < 32 or ord(char) == 127 else char for char in text)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def record_text(records):
    columns = sorted(set().union(*(record.keys() for record in records)))
    return "".join("\t".join(cell(record[key]) if key in record else "" for key in columns) + "\n" for record in records)


def field_text(value):
    """Spec 2.4 section 5: the pipe rendering of one member of data, whatever its shape."""
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            return record_text(value)
        return "".join(cell(item) + "\n" for item in value)
    if isinstance(value, dict):
        return record_text([value])
    return cell(value) + "\n"


# What the delegate hands over to: another executable, which says what it received and ends as it is told.
CHILD = "import sys; print('child:', *sys.argv[1:]); sys.exit(7 if '--fail' in sys.argv else 0)"
# The options that choose or shape what a command writes on stdout; a stream command refuses them (section 9).
RENDERING = ("--format", "--json", "--compact", "--pretty", "--pager", "--field")


WIDTHS = {"sha1": 40, "sha256": 64, "sha384": 96, "sha512": 128}
LIMIT = 2 ** 64 - 1
MISSING = object()  # an option that takes a value, at the end of the line


def kind_problem(declaration, value):
    """Section 3: why a value is not of its declared kind, or None. A digit is 0 to 9 and no other."""
    kind = declaration.get("type", "string")
    if value is MISSING:
        return "without its value"
    value = str(value)
    if value == "" and kind != "string":
        return "an empty value"  # any text is a string, the empty one included; no other kind has an empty value
    if BREAK == "kinds-unchecked" and kind != "choice":
        return None
    if declaration.get("choices") and value not in declaration["choices"]:
        return f"not one of {', '.join(declaration['choices'])}"
    number = None
    if kind == "boolean" and value not in ("true", "false"):
        return "not true or false"
    if kind in ("integer", "unsigned"):
        if re.fullmatch(r"[0-9]+" if kind == "unsigned" else r"-?[0-9]+", value) is None:
            return "not a decimal integer"
        number = int(value)
        if not (0 if kind == "unsigned" else -2 ** 63) <= number <= (LIMIT if kind == "unsigned" else 2 ** 63 - 1):
            return "beyond 64 bits"
    if kind == "size":
        match = re.fullmatch(r"([0-9]+)([KMGT]?)", value)
        if match is None:
            return "not digits and at most one suffix among K, M, G, T, in upper case"
        number = int(match.group(1)) * 1024 ** " KMGT".index(match.group(2) or " ")
        if number > LIMIT:
            return "beyond 64 bits"
    if kind == "duration":
        match = re.fullmatch(r"([0-9]+)(ms|s|m|h|d)", value)
        if match is None:
            return "not digits and one unit among ms, s, m, h, d"
        if int(match.group(1)) * {"ms": 1, "s": 1000, "m": 60000, "h": 3600000, "d": 86400000}[match.group(2)] > LIMIT:
            return "beyond 64 bits of milliseconds"
    if number is not None and not declaration.get("minimum", number) <= number <= declaration.get("maximum", number):
        return "beyond its declared range"
    if kind == "absolute-path" and not value.startswith("/"):
        return "not an absolute path"
    widths = declaration.get("digits")
    widths = [widths] if isinstance(widths, int) else widths
    if kind == "sha256" and re.fullmatch(r"[0-9a-f]{64}", value) is None:
        return "not 64 lower-case hexadecimal digits"
    if kind == "hex" and (re.fullmatch(r"[0-9a-f]+", value) is None or (widths and len(value) not in widths)):
        return "not lower-case hexadecimal digits of the declared width"
    if kind == "digest":
        algorithm, _, digits = value.partition(":")
        if algorithm not in declaration["algorithms"] or re.fullmatch(r"[0-9a-f]+", digits) is None \
                or len(digits) != WIDTHS.get(algorithm, len(digits)):
            return f"not a digest of {', '.join(declaration['algorithms'])}, in lower case and of its algorithm's width"
    if kind in ("string", "path") and declaration.get("pattern") and \
            (re.search if BREAK == "pattern-python-reading" else value_search)(declaration["pattern"], value) is None:
        return f"not matching {declaration['pattern']}"
    return None


def value_search(pattern, value):
    """Section 3: a pattern of the subset read as the text says, `.` being no line terminator and `^` and `$` the two
    ends of the value; Python's own `$` would also match before a final newline."""
    translated, place, inside = [], 0, False
    while place < len(pattern):
        character = pattern[place]
        if character == "\\" and not inside:
            translated.append(pattern[place:place + 2])
            place += 2
            continue
        if inside:
            inside = character != "]"
            translated.append("\\" + character if character in "&|~" else character)
        elif character == "[":
            inside = True
            translated.append(character)
        elif character == ".":
            translated.append("[^\\n\\r\\u2028\\u2029]")
        elif character in "^$":
            translated.append("\\A" if character == "^" else "\\Z")
        else:
            translated.append(character)
        place += 1
    return re.search("".join(translated), value)


def whole_line_problem(command, options, operands):
    """Section 8, step 4: what the line says as a whole. A flag set to false is a flag not given."""
    own = {item["long"]: item for item in command["input"]["options"]}
    given = {name for name, value in options.items() if value is not False}
    expected = command["input"]["operands"]
    supplied = {item["name"] for place, item in enumerate(expected) if place < len(operands)}
    for name in sorted(given & set(own)):
        for other in own[name]["requires"]:
            if other not in given:
                return f"{name} requires {other}.", "REQUIRES", name
        for other in own[name]["conflictsWith"]:
            if other in given or other in supplied:
                return f"{name} conflicts with {other}.", "CONFLICTS", name
    for name, item in own.items():
        if item["required"] and name not in given:
            return f"{name} is required.", "REQUIRED_OPTION", name
    groups = {}
    for name, item in own.items():
        if item.get("group"):
            groups.setdefault(item["group"], []).append(name)
    rules = [{"kind": "all-or-none", "options": names} for names in groups.values()] + command["input"]["constraints"]
    for rule in rules:
        present = [name for name in rule["options"] if name in given]
        broken = {"requires": rule["options"][:1] == present[:1] and len(present) < len(rule["options"]),
                  "at-most-one": len(present) > 1, "exactly-one": len(present) != 1,
                  "all-or-none": 0 < len(present) < len(rule["options"])}[rule["kind"]]
        if broken:
            reason = rule["kind"].upper().replace("-", "_")
            return (f"{rule['kind']} of {', '.join(rule['options'])} does not hold.", reason,
                    rule["options"][0] if reason == "REQUIRES" else ",".join(rule["options"]))
    for place, value in enumerate(operands):
        if expected and (place < len(expected) or expected[-1]["variadic"]):
            declared = expected[min(place, len(expected) - 1)]
            problem = kind_problem(declared, value)
            if problem:
                return f"{declared['name']} is {problem}.", value_issue(problem), declared["name"]
    return None


def main(argv):
    if DEFAULT and default_problem(DEFAULT) and BREAK != "default-unchecked":
        refusal = f"The catalog's defaultCommand {DEFAULT!r} {default_problem(DEFAULT)}; nothing is run."
        return fail("unknown", "UNEXPECTED", refusal, "json" if "--json" in argv else "text", False)
    lead = global_prefix(argv)
    if BREAK != "globals-before-help-ignored" and 0 < lead < len(argv) and argv[lead] in ("--help", "--version"):
        # Section 6: global options only, then --help or --version: the line reads as if that word came first
        argv = [argv[lead]] + argv[:lead] + argv[lead + 1:]
    delegate = next((item for item in CATALOG if item["external"] and argv[:len(item["pattern"])] == item["pattern"]), None)
    if delegate is not None and BREAK != "delegate-parses":
        # Section 9: what follows a delegate's pattern is another executable's command line. It is handed over
        # verbatim, --help and --json included, and the exit status is the child's.
        return subprocess.run([sys.executable, "-c", CHILD, *argv[len(delegate["pattern"]):]], text=True,
                              check=False).returncode
    fmt, compact, words, options, passthrough = "text", False, [], {}, None
    if os.environ.get("CONFORMANT_FORMAT") in ("json", "text"):
        fmt = os.environ["CONFORMANT_FORMAT"]  # section 5: an implementation may let the environment pick the default
    declarations = {item["long"]: item for item in GLOBAL_OPTIONS}
    declarations.update({item["long"]: item for command in CATALOG for item in command["input"]["options"]})
    declarations["--version"] = option("--version", "Version.")
    duplicates = []
    stray = []
    index = 0
    while index < len(argv):
        word = argv[index]
        if word == "--":
            passthrough = argv[index + 1:]
            break
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if declarations.get(name, {}).get("argument") and not equals:
                index += 1
                value = argv[index] if index < len(argv) else MISSING
            elif not equals:
                value = True
            if name in options:
                duplicates.append(name)
            options[name] = value
        elif word.startswith("-") and word != "-" and BREAK != "dash-is-an-operand":
            stray.append(word)  # section 8: one dash and more is neither an option nor an operand
        else:
            words.append(word)
        index += 1
    # Section 8: two options that set the same thing, the last one written wins. A dict keeps the order written.
    for name, value in options.items():
        if name == "--format" and value in ("text", "json", "jsonl"):
            fmt = value
        elif name == "--json" and value in (True, "true"):
            fmt = "json"
        elif name in ("--compact", "--pretty") and value in (True, "true", "false"):
            compact = (name == "--compact") == (value != "false")
    if BREAK == "json-always-wins" and options.get("--json") in (True, "true"):
        fmt = "json"
    global HUMAN
    asked = options.get("--lang")
    HUMAN = human_language(asked if isinstance(asked, str) and re.fullmatch(TAG, asked) else None)
    if BREAK == "lang-unavailable-fails" and isinstance(asked, str) and HUMAN == CANONICAL \
            and asked.lower().split("-")[0] != CANONICAL:
        return fail("unknown", "VALIDATION_FAILED", f"No language {asked!r}.", fmt, compact)
    implicit = bool(DEFAULT) and (not argv or (argv[0].startswith("-") and argv[0] not in ("--help", "--version")))
    if BREAK == "default-help-general" and "--help" in options:
        implicit = False
    bare = []
    if implicit:
        # Section 8: the first word is an option, or there is none: the line is the default command's. A bare word
        # before `--` is no operand of it, and no command either: no word further on is sought as one.
        bare, words = words, list(next(item for item in CATALOG if item["id"] == DEFAULT)["pattern"])
        if BREAK == "default-bare-absorbed":
            words, bare = words + bare, []
    if options.get("--version") is True and (argv[:1] == ["--version"] or BREAK == "version-ignored" and not words):
        # Section 6: --version is `version` spelled as an option, as the first word of the line and nowhere else;
        # read first, so that a --help after it asks the help of version.
        words = ["version"] + words
        del options["--version"]
    if options.get("--help") in (True, "true") and not words:
        # Section 6: --help is `help` spelled as an option; with no command on the line it selects help and is spent.
        words = ["help"]
        del options["--help"]
    by_id = {item["id"]: item for item in CATALOG}
    selected = None
    for item in CATALOG:
        if words[:len(item["pattern"])] == item["pattern"]:
            selected = item
    if selected is None:
        return fail("unknown", "INVALID_COMMAND", f"Unknown command {' '.join(words)!r}.", fmt, compact,
                    issue=("UNKNOWN_COMMAND", words[0] if words else ""))
    operands = words[len(selected["pattern"]):] + (passthrough or [])
    known = {item["long"] for item in selected["input"]["options"]} | {item["long"] for item in GLOBAL_OPTIONS}
    if isinstance(selected["effect"], dict) and ("--dry-run" in options or "--plan" in options):
        return fail(selected["id"], "VALIDATION_FAILED", "The command plans by default; use --apply to apply.", fmt, compact,
                    issue=("UNKNOWN_OPTION", "--dry-run" if "--dry-run" in options else "--plan"))
    for name in options:
        if name not in known and not (name == "--version" and BREAK == "version-ignored"):
            return fail(selected["id"], "VALIDATION_FAILED", f"Option {name} is not supported by '{selected['id']}'.", fmt, compact,
                        issue=("UNKNOWN_OPTION", name))
    if duplicates:
        return fail(selected["id"], "VALIDATION_FAILED", f"Duplicate option {duplicates[0]}.", fmt, compact,
                    issue=("DUPLICATE_OPTION", duplicates[0]))
    if bare:
        return fail(selected["id"], "VALIDATION_FAILED",
                    f"{bare[0]} is neither an option, the value of one, nor an operand: a line that starts with an "
                    f"option is '{selected['id']}'s, whose operands go after --.", fmt, compact,
                    issue=("UNEXPECTED_OPERAND", "operands"))
    if stray:
        return fail(selected["id"], "VALIDATION_FAILED",
                    f"{stray[0]} is neither an option nor an operand: options are spelled --name, and an operand "
                    "that starts with a dash goes after --.", fmt, compact, issue=("NOT_AN_OPTION", stray[0]))
    for name, value in options.items():
        argument = declarations[name].get("argument")
        if argument is None:
            if value is not True and value not in ("true", "false"):
                return fail(selected["id"], "VALIDATION_FAILED", f"{name} takes true or false.", fmt, compact,
                            issue=("VALUE_KIND", name))
            options[name] = value is True or value == "true"
        else:
            own = next((item for item in selected["input"]["options"] if item["long"] == name), declarations[name])
            problem = kind_problem(own.get("argument", argument), value)
            if problem:
                return fail(selected["id"], "VALIDATION_FAILED", f"{name} is {problem}.", fmt, compact,
                            issue=(value_issue(problem), name))

    if selected["outputMode"] == "protocol-stream" and not selected["external"] and BREAK != "stream-renders":
        # Section 9: stdout is the protocol's; an option that would render something there is refused.
        asked = [name for name in RENDERING if name in options]
        if asked:
            return fail(selected["id"], "VALIDATION_FAILED",
                        f"{asked[0]} renders on stdout, which '{selected['id']}' reserves for its protocol.", fmt, compact,
                        issue=("RENDERING", asked[0]))

    def arity_issue(command, given):
        """Section 8: the first absent required operand, or `operands` for one too many."""
        expected = command["input"]["operands"]
        return ("MISSING_OPERAND", expected[len(given)]["name"]) if len(given) < len(expected) \
            and expected[len(given)]["required"] else ("EXTRA_OPERAND", "operands")

    def arity(command, given):
        """Section 8: the number of operands, where the catalog owns the line."""
        expected = command["input"]["operands"]
        needed = sum(1 for item in expected if item["required"])
        if command["input"]["passthrough"] or BREAK == "arity-unchecked":
            return None
        if len(given) < needed or (len(given) > len(expected) and not (expected and expected[-1]["variadic"])):
            return f"'{command['id']}' takes {needed if needed == len(expected) else f'{needed} to {len(expected)}'} " \
                   f"operands, not {len(given)}."
        return None
    if BREAK == "help-checks-arity" and arity(selected, operands):
        return fail(selected["id"], "VALIDATION_FAILED", arity(selected, operands), fmt, compact,
                    issue=arity_issue(selected, operands))
    # Section 8: what one option says alone is judged first and names the command; then --help gives the help
    # of the command, and what the line as a whole lacks is no longer asked. The envelope names help.
    helped = options.get("--help") is True and not selected["input"]["passthrough"] and BREAK != "help-runs"
    named = selected["id"]
    if helped:
        named = selected["id"] if BREAK == "help-names-command" else "help"
        operands, selected = [selected["id"]], by_id["help"]
        if BREAK == "help-jsonl-silent" and fmt == "jsonl" and "--field" not in options:
            return 0
    # step 4: what the line says as a whole
    if arity(selected, operands):
        return fail(selected["id"], "VALIDATION_FAILED", arity(selected, operands), fmt, compact,
                    issue=arity_issue(selected, operands))
    if not selected["input"]["passthrough"] and BREAK != "whole-line-unchecked":
        problem = whole_line_problem(selected, options, operands)
        if problem:
            return fail(selected["id"], "VALIDATION_FAILED", problem[0], fmt, compact, issue=problem[1:])
    # step 5: this build cannot run the command, so it does not, whatever its rendering would have been refused for
    if not selected["available"] and BREAK not in ("unavailable-runs", "unavailable-after-rendering"):
        return fail(selected["id"], "UNSUPPORTED", f"'{selected['id']}' is not available: {selected['unavailableReason']}.",
                    fmt, compact)
    # step 6: rendering constraints
    if "--field" in options and fmt == "json":
        return fail(selected["id"], "VALIDATION_FAILED", "--field is not available with --format json.", fmt, compact,
                    issue=("RENDERING", "--field"))
    if "--field" in options and selected["effect"] != "read" and BREAK != "field-after-write":
        # Section 5: a command that may write decides on --field before it runs, and from the catalog.
        schema = selected.get("outputSchema", {})
        accepted = schema.get("required", []) + (list(schema.get("properties", {}))
                                                 if BREAK == "field-optional-after-write" else [])
        if options["--field"] not in accepted:
            return fail(selected["id"], "VALIDATION_FAILED",
                        f"--field accepts a member '{selected['id']}' always returns: {', '.join(accepted) or 'none'}.",
                        fmt, compact, issue=("RENDERING", "--field"))
    if fmt == "jsonl" and selected["outputMode"] != "json-records" and "--field" not in options:
        return fail(selected["id"], "VALIDATION_FAILED", "jsonl is for json-records commands.", fmt, compact,
                    issue=("RENDERING", "--format"))
    if not selected["available"] and BREAK == "unavailable-after-rendering":
        return fail(selected["id"], "UNSUPPORTED", f"'{selected['id']}' is not available.", fmt, compact)
    identifier = selected["id"]
    if os.environ.get("CONFORMANT_JOURNAL"):
        # what ran, for the tests: the command, its options and its operands, once every refusal is behind
        with open(os.environ["CONFORMANT_JOURNAL"], "a", encoding="utf-8") as journal:
            journal.write(json.dumps({"command": identifier, "options": options, "operands": operands},
                                     sort_keys=True) + "\n")
    if selected["outputMode"] == "protocol-stream" and BREAK != "stream-renders":
        # the stream itself: one line of its protocol, and stdout stays the protocol's
        sys.stdout.write('{"jsonrpc":"2.0","method":"ready"}\n')
        return 0
    verbose = options.get("--verbose", False)
    progress = options.get("--progress", "auto")
    if progress not in ("auto", "always", "never"):
        return fail(identifier, "VALIDATION_FAILED", "--progress takes auto, always or never.", fmt, compact)
    pager = options.get("--pager", "auto")
    if pager not in ("auto", "always", "never"):
        return fail(identifier, "VALIDATION_FAILED", "--pager takes auto, always or never.", fmt, compact)
    if verbose and (fmt == "text" or BREAK == "verbose-json"):
        sys.stderr.write(f"{PROGRAM}: running {identifier}\n")
    if (progress == "always" or (progress == "auto" and sys.stderr.isatty())) and (fmt == "text" or BREAK == "progress-json"):
        sys.stderr.write("working... \rworking... done\n")
    if identifier == "version":
        data = {"product": "Conformant", "program": PROGRAM, "version": "1.0.0", "contract": "agent-cli/v2",
                "cliApi": 1, "framework": "fixture", "lang": CANONICAL}
        text = f"{PROGRAM} 1.0.0\n"
    elif identifier == "help":
        text = "utilisation\n" if HUMAN == "fr" else "usage\n"
        if DEFAULT and not operands:
            pattern = " ".join(next(item for item in CATALOG if item["id"] == DEFAULT)["pattern"])
            text += (f"default command: {DEFAULT}, run as `{PROGRAM} [OPTIONS] [-- OPERANDS]` or `{PROGRAM} {pattern} ...`;"
                     " a line that starts with an option is its\n")
        if BREAK == "help-general-hidden-text" and not operands:
            text += "".join(f"  {' '.join(item['pattern'])}\n" for item in CATALOG if item["hidden"])
        # Section 6: a word that is no identifier but a prefix of commands a human is shown is their family.
        family = [item["id"] for item in CATALOG if operands and operands[0] not in by_id
                  and item["id"].startswith(operands[0] + ".") and (not item["hidden"] or BREAK == "help-prefix-hidden")]
        topic = BREAK == "help-topic" and operands[:1] == ["conventions"]
        if BREAK == "help-prefix-refused" or (BREAK == "help-prefix-loose" and operands and operands[0] not in by_id):
            family = [item["id"] for item in CATALOG if operands and operands[0] not in by_id and not item["hidden"]
                      and item["id"].startswith(operands[0])] if BREAK == "help-prefix-loose" else []
        if operands and operands[0] not in by_id and not family and not topic and BREAK != "help-unknown-general":
            return fail("help", "INVALID_COMMAND", f"Unknown command identifier {operands[0]!r}.", fmt, compact)
        if family:
            text = "".join(f"{by_id[identifier]['usage']}\n" for identifier in family)
        if operands and operands[0] in by_id:
            target = by_id[operands[0]]
            text = help_synopsis(target["usage"]) + "\n" + "".join(f"  {item['long']}  {item['summary']}\n"
                                                 for item in target["input"]["options"] if offered(item))
            if BREAK != "help-examples-missing":
                text += "".join(f"  {PROGRAM} {' '.join(shlex.quote(word) for word in example['words'])}  "
                                f"{example['summary']}\n" for example in target.get("examples", []))
        # Section 6: `commands` names what the text shows, the one command asked, a family or every listed one.
        one = operands[:1] if operands and operands[0] in by_id and BREAK != "help-lists-all" else None
        data = {"text": text, "commands": one or family or ([] if topic else [
            item["id"] for item in CATALOG if not item["hidden"] or BREAK == "help-lists-hidden"])}
        if HUMAN == "fr" and BREAK == "lang-commands":
            data["commands"] = data["commands"][:-1]
        if colors(options.get("--color", "auto"), sys.stdout):
            text = text.replace("usage", "\x1b[1musage\x1b[0m", 1)
            if BREAK == "color-json":
                data["text"] = text
    elif identifier == "describe":
        product = "Conforme" if HUMAN == "fr" and BREAK == "lang-describe" else "Conformant"
        data = {"schemaVersion": 1, "program": PROGRAM, "product": product, "version": "1.0.0",
                "contract": "agent-cli/v2", "cliApi": 1, "framework": "fixture"}
        if operands:
            if operands[0] not in by_id:
                return fail("describe", "INVALID_COMMAND", f"Unknown command identifier {operands[0]!r}.", fmt, compact)
            data["kind"], data["commands"] = "command", [by_id[operands[0]]]
        elif options.get("--summary"):
            selected_commands = CATALOG
            if "--prefix" in options:
                prefix = options["--prefix"]
                selected_commands = [item for item in CATALOG
                                     if item["id"] == prefix or item["id"].startswith(prefix + ".")]
                if not selected_commands:
                    return fail("describe", "INVALID_COMMAND", f"Unknown command prefix {prefix!r}.", fmt, compact)
                data["filter"] = {"kind": "command-prefix", "value": prefix}
            data["kind"] = "summary"
            omitted = ("outputSchema", "exitCodes") + (() if BREAK == "summary-examples" else ("examples",))
            data["commands"] = [{key: value for key, value in item.items() if key not in omitted}
                                for item in selected_commands]
        else:
            data.update({"kind": "catalog", "globalOptions": GLOBAL_OPTIONS, "invariants": ["one catalog"],
                         "output": {"contract": "agent-cli/v2", "schemaVersion": 2, "stdout": "success data only",
                                    "stderr": "diagnostics and failure envelopes"}, "commands": CATALOG})
            if BREAK == "malformed-catalog":
                data["commands"] = [{"id": "version", "input": None}]
        if DEFAULT and not (BREAK == "default-missing-in-summary" and data["kind"] == "summary"):
            data["defaultCommand"] = DEFAULT
        text = json.dumps(data, indent=2) + "\n"
    elif identifier in ("completion", "completion.install"):
        shell = operands[0] if operands else ""
        if shell not in SHELLS:
            return fail(identifier, "VALIDATION_FAILED", "SHELL is bash, zsh or fish.", fmt, compact)
        if identifier == "completion":
            data = {"shell": shell, "script": completion_script(shell)}
            text = data["script"]
            if BREAK == "completion-tty-writes" and sys.stdout.isatty():
                with open(os.path.join(os.environ.get("HOME") or ".", f".{PROGRAM}-completion"), "w") as stream:
                    stream.write(text)
        else:
            applying, expected = bool(options.get("--apply")), options.get("--expect")
            if expected is not None and not applying:
                return fail(identifier, "VALIDATION_FAILED", "--expect requires --apply.", fmt, compact)
            if expected is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", str(expected)) is None:
                return fail(identifier, "VALIDATION_FAILED", "--expect takes sha256:HEX, 64 digits.", fmt, compact)
            if BREAK == "expect-after-write":
                data = install_completion(shell, applying)
                stale = expected is not None and expected != install_completion(shell, False)["fingerprint"]
            else:
                stale = expected is not None and expected != install_completion(shell, False)["fingerprint"]
                data = None if stale else install_completion(shell, applying)
            if stale:
                return fail(identifier, "PRECONDITION_FAILED", "The installation is not the one this fingerprint names.",
                            fmt, compact, hint=f"plan again: {PROGRAM} completion install {shell}")
            text = "".join(f"{entry.get('action')} {entry.get('path', '')}\n" for entry in data["files"]) \
                + f"{data['mode']}: {data['activate']}\n"
    elif identifier == "complete.candidates":
        current = operands[-1] if operands else ""
        given = operands[:-1]
        default_pattern = next((item["pattern"] for item in CATALOG if item["id"] == DEFAULT), None)
        if default_pattern and given and given[0].startswith("-") and given[0] not in ("--help", "--version"):
            given = default_pattern + given  # section 8: after a first option, the words are the default command's
        # the longest pattern the words begin with: `completion install` and not `completion`
        target = max((item for item in CATALOG if given and given[:len(item["pattern"])] == item["pattern"]),
                     key=lambda item: len(item["pattern"]), default=None)
        if target is not None and target["external"]:
            # Section 9: after a delegate's pattern the words are the delegate's; this one has none.
            matching = []
        elif target is not None and target["available"]:
            valued = VALUED.get(given[-1]) if BREAK != "completion-no-choices" else None
            first = target["input"]["operands"][:1] if given == target["pattern"] else []
            if valued is not None:
                # the word before is an option that takes a value: its choices, or nothing the catalog can offer
                matching = [word for word in valued if word.startswith(current)]
            else:
                words = candidate_words(target) | set(first[0].get("choices", []) if first and BREAK != "completion-no-choices" else [])
                matching = sorted(word for word in words
                                  if word.startswith(current) and not (word.startswith("-") and word in given))
        elif target is not None:
            matching = []
        else:
            # no command yet: the next word of the commands these words begin, none when they begin none; at the root,
            # a word that starts with a dash is also completed with the options of the default command
            words = next_words(given)
            if default_pattern and not given and current.startswith("-"):
                words |= {word for word in candidate_words(next(item for item in CATALOG if item["id"] == DEFAULT))
                          if word.startswith("-")}
            matching = sorted(word for word in words if word.startswith(current))
        if current.startswith("-") and global_prefix(operands[:-1]) == len(operands[:-1]) \
                and BREAK != "complete-no-version":
            # Section 6: at the root, after global options only, --version is a candidate as --help is
            matching = sorted(set(matching) | {word for word in ("--help", "--version") if word.startswith(current)})
        data = {"count": len(matching), "records": [{"word": word} for word in matching]}
        header = "WORD\n" if sys.stdout.isatty() or BREAK == "header-in-pipe" else ""
        text = header + record_text(data["records"])
        if BREAK == "text-garbage":
            text = "\x1b[31mgarbage\x1b[0m\n" * len(matching)
        if BREAK == "delegate-format-drift" and target is not None and target["external"]:
            text = "a-word-only-text-mode-offers\n"
    elif identifier == "stamp":
        data, text = {"stamped": True}, "stamped\n"
    elif identifier == "probe":
        data = {"program": operands[0] if operands else None, "arguments": operands[1:]}
        text = " ".join(operands) + "\n"
    else:
        data = {"mode": "apply" if options.get("--apply") else "plan", "changed": False}
        text = f"note: {data['mode']}\n"
    field = options.get("--field")
    if field is not None:
        if field not in data:
            if BREAK != "field-silent":
                return fail(identifier, "VALIDATION_FAILED", f"No member {field!r} in data.", fmt, compact,
                            issue=("RENDERING", "--field"))
            data[field] = []
        text = field_text(data[field])
        emitted = data[field] if isinstance(data[field], list) else [data[field]]
    else:
        emitted = data.get("records", [])
    paging = fmt == "text" and pager != "never" and not options.get("--non-interactive", False) \
        and (sys.stdout.isatty() or BREAK == "pager-in-pipe" and pager == "always") \
        and os.environ.get("PAGER", "less") != ""
    if paging:
        env = dict(os.environ)
        if "PAGER" not in env:
            env.setdefault("LESS", "FRX")
        sys.stdout.flush()
        try:
            pager_command = shlex.split(env.get("PAGER", "less"))
            if pager_command:
                subprocess.run(pager_command, input=text, text=True, check=False, env=env)
            else:
                paging = False
        except (OSError, ValueError):
            paging = False
    if fmt == "text":
        if not paging:
            (sys.stderr if BREAK == "text-on-stderr" else sys.stdout).write(text)
    elif fmt == "jsonl":
        if BREAK == "jsonl-noise" and (verbose or progress == "always"):
            sys.stdout.write("diagnostic noise\n")
        for record in emitted:
            sys.stdout.write("not-json\n" if BREAK == "malformed-jsonl" else json.dumps(record, separators=(",", ":")) + "\n")
    else:
        sys.stdout.write(envelope(named, True, 0, data, compact))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
