<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# agent-cli/v2

The contract of a command-line program that humans and agents drive the same
way: one catalog describes every command, the program answers `describe`
with that catalog, success is one JSON envelope on stdout, failure one on
stderr, and the exit code says whether the work completed, failed, or
validated something that turned out invalid.

This document is normative. Its identifier is `agent-cli/v2`, carried by
every envelope. The words MUST, MUST NOT, SHOULD and MAY are used as in
RFC 2119. Implementations exist in TypeScript (Hermes, where the contract
was born) and in maelys-cli, the framework, as a C library (`libmaelys_cli`)
and as a Python module (`maelys_cli.py`) on which products such as
`maelys-release` are built;
the [conformance kit](../conformance/run.py) checks any of them from the
outside, and the [schemas](../schemas/) are the machine-readable form of
what follows.

## Terms

The words this document uses before the section that defines them.

- **Catalog**: the description of every command of a program, which
  `describe` returns (section 1). A **descriptor** is its entry for one
  command (section 2).
- **Identifier** and **pattern**: a command has a stable identifier
  (`note.write`) and a pattern, the words that select it on a command line
  (`note write`) (section 2).
- **Line**: a command line, the words given to the program after its name.
- **Trunk**: the options every program accepts on every command
  (section 5), and the built-in commands every program has (section 6).
- **Transaction**: a command that plans by default and writes only with
  `--apply` (section 4).
- **Delegate**: a command that hands what follows its pattern to another
  executable, without reading it; its descriptor says `external: true`. A
  **`passthrough`** command is one whose words after the pattern are not
  read by the catalog's parser, which is the case of a delegate and of
  nothing else (sections 2 and 9).
- **Stream command**: a command whose effect is `stream`: its stdout is a
  protocol's, or that of a child it starts, and never an envelope
  (section 9).
- **Rendering options**: the options that choose or shape what a command
  writes on stdout: `--format`, `--json`, `--compact`, `--pretty`, `--pager`
  and `--field` (sections 5 and 9).
- **Envelope**: the one JSON document that carries a command's answer in
  the `json` format, on stdout for a success and on stderr for a failure
  (section 7).

## 1. Discovery

A program MUST answer these invocations with a success envelope:

```sh
PROGRAM describe --format json                  # the catalog
PROGRAM describe --summary --format json        # every descriptor, without schemas
PROGRAM describe --summary --prefix PREFIX --format json
                                                # one command namespace, without schemas
PROGRAM describe COMMAND_ID --format json       # one descriptor
```

`data` of a `describe` envelope is a document of `schemas/describe.json`:

| Member | Value |
| --- | --- |
| `schemaVersion` | `1`, the version of the catalog document |
| `kind` | `catalog`, `summary` or `command` |
| `program` | the executable name |
| `product` | the human product name |
| `version` | the product version |
| `contract` | `agent-cli/v2` |
| `cliApi` | `1`, the dispatcher API the program accepts |
| `framework` | the implementation and its version, free text |
| `commands` | the descriptors: all of them, the one asked, or those of a prefix |
| `globalOptions`, `invariants`, `output` | the catalog form only |
| `filter` | the filtered-summary selection, present only with `--summary --prefix PREFIX` |
| `defaultCommand` | the identifier of the command a line that names none runs, when the program declares one (section 8); in every form |

`defaultCommand` is optional, and a catalog without it is read as before in
every respect. When present, it names a command of the full catalog that is
available, not hidden, not one of section 6 (the built-ins and
`completion.install`), not a delegate and not `passthrough`, and whose effect
is `read`, `stream` or a transaction. An `execute` command cannot be the
default: a line that names nothing is no consent to an action. A program MUST
refuse to run with a catalog that declares any other, before it runs
anything. Every form of `describe` carries the member, the summary, the
filtered summary and the command form included, even when the command it
names is not among those the form lists: it says how the program reads a
line, not which commands are shown.

`describe --summary` omits `outputSchema`, `exitCodes` and `examples` from
each descriptor: it is the form an agent reads to choose a command, and what
it omits serves once the command is chosen. `describe COMMAND_ID` returns
exactly the catalog's descriptor of that identifier, and fails with
`INVALID_COMMAND` for an unknown one. The
catalog form carries `globalOptions`, `invariants` and `output`, and every
descriptor of the catalog and of the command form carries `outputSchema` and
`exitCodes`; the summary and command forms MUST NOT carry the three catalog
members.

`describe --summary --prefix PREFIX` is the token-efficient discovery form
for a command namespace. `PREFIX` matches `^[a-z]([a-z0-9.-]*[a-z0-9-])?$`,
which every command identifier of section 2 does, and no trailing dot.
It selects the command whose identifier equals `PREFIX`, if
one exists, and every command whose identifier starts with `PREFIX.`; it does
not perform an arbitrary string-prefix match. The response has `kind:
"summary"`, carries `filter: {"kind": "command-prefix", "value": PREFIX}`
and otherwise follows the summary rules above. Catalog order is preserved,
including hidden and unavailable descriptors. No match fails with
`INVALID_COMMAND`. `--prefix` requires `--summary` and conflicts with the
`COMMAND_ID` operand; either misuse fails with `VALIDATION_FAILED`. The
prefix is resolved inside the command, after option validation: a misuse
fails with `VALIDATION_FAILED` even when the prefix is unknown, and only a
well-formed `describe --summary --prefix PREFIX` without a match fails with
`INVALID_COMMAND`. An agent checks that the `describe` descriptor declares
`--prefix` before using it, and falls back to `describe --summary` when it
does not: a program pinned to an earlier tag of this contract does not have
this form.

An agent identifies a command by `id`, never by its human label, and builds
an invocation from `input`, never from help text.

## 2. Command descriptor

| Member | Value |
| --- | --- |
| `id` | stable identifier, unique in the catalog: segments of lower-case letters, digits and hyphens separated by single dots, the first starting with a letter, `^[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$`. `unknown` is reserved: it is what an envelope names when no command was resolved |
| `pattern` | the words that select the command, in order |
| `usage` | the synopsis; MUST equal `input.synopsis` |
| `purpose` | one sentence |
| `effect` | `read`, `execute` or `stream` (section 4), or `{"plan": "preview", "apply": "apply"}` / `{"plan": "preview", "apply": "commit"}` for a transaction |
| `outputMode` | `json-envelope`, `json-records` or `protocol-stream` |
| `protocol` | the named protocol owning stdio (`git-smart`, `mcp-json-rpc`), when a `protocol-stream` command declares one; a command that merely relays a child's stdio declares none |
| `external` | `true` when the catalog does not own what follows the pattern: those words are handed verbatim to another executable (section 9). Such a command, a delegate, declares the effect `execute` and no `protocol` |
| `hidden` | `true` when the command is not shown to humans |
| `available` | `false` when this build cannot run the command; then `unavailableReason` says why, and invoking the command fails instead of running it (section 8) |
| `input` | `synopsis`, `operands`, `options`, `constraints`, `passthrough` |
| `examples` | invocations the command accepts, each `{"words": [...], "summary": ...}`; optional |
| `outputSchema` | a JSON Schema of `data` on success |
| `exitCodes` | exactly `{"0": "command completed", "1": "execution failed", "2": "valid report with violations"}`: the codes of the envelope. A stream command and a delegate carry the member like any descriptor; the status of their process is the underlying one's (section 8) |

A descriptor MAY carry members whose name starts with `x-`, as may every
other object of a `describe` document (`spec/extensions.md`); a generic agent
ignores them (see [extensions](extensions.md)). It MUST NOT carry other
undeclared members.

### Operands

`name`, `required`, `variadic`, `summary`; optionally `type` with the value
kinds of section 3 and whatever that kind needs: `choices`, `minimum`,
`maximum`, `algorithms`, `digits`, `pattern`. An operand describes its value
exactly as an option's `argument` does, so a kind that needs a member needs
it in both places. At most one operand is variadic, and it is the last one. `passthrough: true` means every argument
after the pattern reaches the command verbatim, including `--help`. It goes
with `external: true` and with nothing else: a command that reads its own
line, whatever it then starts, declares `false`.

### Options

`long` (`--name`), `required`, `repeatable`, `summary`, `requires` (options
that MUST accompany this one), `conflictsWith` (what cannot accompany this
one: an entry starting with `--` names an option, any other entry names an
operand of `input.operands`); optionally `argument`
(`name`, `type`, and `choices`, `minimum`, `maximum`, `algorithms`, `pattern`
as the kind needs), `default` (the single source of the default, as text),
`group` (all-or-none with the options of the same group), `hidden` (boolean,
absent means false). An option without `argument` is a flag; `--flag=false`
is accepted. Every entry of `requires` and `conflictsWith` MUST resolve to an
option of the same command or a global option, or for `conflictsWith` to an
operand of the same command.

`hidden: true` marks an option that is not shown to humans. A hidden option
is parsed, validated and constrained like any other option: `requires`,
`conflictsWith`, `group` and `input.constraints` may name it. It MUST appear
in `input.options` of every `describe` form, with `hidden: true`. It MUST NOT
appear in `usage` and `input.synopsis`, in the text of `help COMMAND_ID`,
nor among the candidates of `__complete`. `help` and the completion are for
humans; `describe` is for agents and stays complete. This is the symmetry of
the hidden command: listed by `describe`, never offered. An implementation
SHOULD emit the member only when it is `true`, so that generated references
committed by products do not change.

### Constraints

`input.constraints` states the cross-option rules as entries `{"kind":
..., "options": [...]}` with `kind` among `requires`, `at-most-one`,
`exactly-one`, `all-or-none`. An entry's `options` is the whole rule, so two
all-or-none groups are two entries and no entry needs a name. In a `requires`
entry the first option requires the others; in the three other kinds the
order says nothing.

An entry MAY restate a rule the options already carry through `requires` or
`conflictsWith`, or state one they cannot: `exactly-one` has no form at the
option level, so `input.constraints` is its only site. `all-or-none` is the
one kind that MUST agree with the options, `group` being its option-level
form: the options of an `all-or-none` entry are exactly the options sharing
one `group`, and every `group` of a command has its entry.

### Examples

`examples` lists invocations of the command, for the reader of `help` and for
an agent that learns a command faster from one real line than from its
grammar. Each entry is `{"words": [...], "summary": "..."}`: `words` is the
command line without the program's name, one word per element so that no
quoting rule is needed, and it starts with the command's `pattern`; `summary`
says in one sentence what that line does.

An example MUST be an invocation the command accepts: every option is
declared, for the command or globally, and is not hidden, an example being
for humans as `help` is; every value has the kind its declaration gives; the
operands satisfy the declared arity; `requires`, `conflictsWith`, `group` and
`input.constraints` hold. It carries real values, never a placeholder. An
example that does not parse is a wrong declaration, and an implementation
refuses it as it refuses any other. After the pattern of a delegate or of a
`passthrough` command the words are not the catalog's to check.

Nothing runs an example: a program validates its examples by parsing them,
and the conformance kit by reading the catalog. `help COMMAND_ID` MUST show
them. Examples exist in READMEs and drift there; a declared one cannot name
an option the command has lost. The member is optional; the catalog and the
command form carry it, the summary does not (section 1).

## 3. Value kinds

| Kind | A value is |
| --- | --- |
| `string` | any text; `pattern` narrows it |
| `path` | any non-empty text; `pattern` narrows it |
| `absolute-path` | a path that starts at the root |
| `choice` | one of `choices`, letter for letter |
| `boolean` | `true` or `false` |
| `integer` | an optional `-`, then digits, in decimal: no `+`, no exponent, no other base. Leading zeros mean nothing. Within a signed 64-bit integer, then within `minimum` and `maximum` |
| `unsigned` | digits; at most 2^64 - 1, then within `minimum` and `maximum` |
| `size` | digits, then at most one suffix among `K`, `M`, `G`, `T`, in upper case, the powers of 1024; the product fits an unsigned 64-bit integer, then `minimum` and `maximum` bound it |
| `duration` | digits, then one unit among `ms`, `s`, `m`, `h`, `d`, in lower case; nothing composed, `90m` and not `1h30m`; the total in milliseconds fits an unsigned 64-bit integer |
| `hex` | lower-case hexadecimal digits, as many as `digits` says: an integer, or the list of the widths accepted |
| `sha256` | 64 lower-case hexadecimal digits |
| `digest` | `ALGORITHM:HEX`: an algorithm among `algorithms`, in lower case, then lower-case hexadecimal digits of that algorithm's width, `sha1` 40, `sha256` 64, `sha384` 96, `sha512` 128. It needs no `digits` |

A digit is one of `0` to `9` and no other character a Unicode table calls a
digit. A flag written `--flag=VALUE` takes `true` or `false`; what else an
implementation reads there is its own. Ranges and choices are declared in the
catalog and enforced by the parser before the command runs. An option value
that starts with `--` is still a value.

`pattern`, on a `string` or `path` value, is the regular expression the value
MUST match; the implementation enforces it by the means of its choice, a
regex engine or code, and refuses a mismatch with `VALIDATION_FAILED`. It is
written in a subset that ECMA-262, read with the `u` flag, and POSIX ERE
read the same way, so that the same pattern reads the same for an agent,
which MAY check a value against it before invoking, for the conformance kit,
and for an implementation that checks it by hand.

Its grammar:

- a pattern is printable ASCII, U+0020 to U+007E;
- a literal is any of them but the fourteen metacharacters `\ ^ $ . [ ] ( )
  * + ? { } |`, each of which is a literal when escaped by `\`. `\` before
  anything else is outside the subset, `\d`, `\w`, `\s`, `\t`, `\-` and `\/`
  among others, which engines read differently. A `]`, `{` or `}` meant
  literally outside a class is always escaped;
- a class is `[...]` or `[^...]`, not empty, without `[`, `]` or `\` inside,
  which rules out `[:alpha:]`. A range `a-z` does not run backwards, and a
  `-` is first, last or the end of a range: `[a-z0-9.-]`, not `[a-z-9]`;
- `.`, the anchors `^` and `$`, plain groups `(...)`, never empty, and
  alternation `|`, of no empty branch;
- the quantifiers `*`, `+`, `?`, `{m}`, `{m,}` and `{m,n}`, with `m` ≤ `n` ≤
  255 written in decimal without a leading zero. A quantifier follows a
  literal, `.`, a class or a group, never an anchor, another quantifier or
  nothing: no `a**`, no lazy `*?`, no `{,n}`.

Nothing else: no named group, no non-capturing group `(?:...)`, which POSIX
ERE lacks, no `\p{...}` class, no lookaround, no back-reference.

Its reading:

- a value is a sequence of code points; a byte of no valid UTF-8 sequence
  counts as one, which only `.` and a negated class match;
- `.` matches any code point but the four line terminators of ECMA-262,
  U+000A, U+000D, U+2028 and U+2029. An engine that reads it otherwise, POSIX
  ERE matching all four and Python and RE2 all but U+000A, is given
  `[^\n\r  ]` instead. A value that may hold a line terminator is
  better described by a class than by `.`;
- `^` and `$` hold at the start and at the end of the value only, wherever
  they are written; `$` does not match before a final newline, as it does in
  Python's `re`;
- a value matches when some part of it does, as `RegExp.prototype.test` and
  `regexec` read it: a pattern without anchors matches anywhere.

Its budget: an implementation MUST accept every pattern of the subset that
has at most 32 nested groups and at most 65 536 atoms once its bounds are
expanded, and MAY refuse a larger one when it starts, saying why; a catalog
SHOULD stay within it. The conformance kit measures it as
`conformance/patterns.py` does. An implementation SHOULD check a value in
time linear in the length of the value times the expanded size of the
pattern, without backtracking: the value comes from whoever invokes the
program, and `(a+)+b` takes exponential time in a backtracking engine. One
whose language offers no other engine says so.

## 4. Effects

| Effect | Meaning | Durable write |
| --- | --- | --- |
| `read` | Inspects or validates state. | No |
| `preview` | Builds an exact plan. | No |
| `apply` | Applies a reviewed transaction. | Yes |
| `commit` | Records a reviewed version-control commit. | Yes |
| `execute` | Deliberately runs a non-transactional action. | Per action |
| `stream` | Reserves stdio for a declared protocol, or for a child whose stdio the command relays. | Per protocol or child |

`preview`, `apply` and `commit` are the two halves of a transaction and
exist nowhere else: the `effect` of a command is `read`, `execute`, `stream`,
or the object a transaction declares.

### Transactions

A transaction declares the two-phase effect and an `--apply` option. Without
`--apply` it returns `data.mode: "plan"` and writes nothing; with `--apply` it
re-validates its preconditions and returns `data.mode: "apply"`. A plan MUST
carry enough identity (revision, digest, paths) for the caller to review the
exact later action. `--dry-run` and `--plan` MUST be refused with
`VALIDATION_FAILED` and a hint naming `--apply`: one spelling of the intent
across products is what the contract exists for.

### Binding an application to its plan

Re-validation says that the state still allows a transaction, not that the
action is the one the caller reviewed: `--apply` plans again and applies that
plan. A transaction MAY therefore bind its application to the reviewed plan,
and one that does has one spelling for it. It declares the option `--expect
FINGERPRINT` (a `digest` argument whose `algorithms` are `["sha256"]`,
`requires` naming `--apply`) and lists `fingerprint` in the top-level
`required` of its `outputSchema`, so that the catalog alone says whether a
plan can be bound and `--field fingerprint` reads the value (section 5).

`data.fingerprint` is a `sha256:HEX` string the program computes over the
action the plan describes and over the state of the resources that action
would touch: two runs that would perform the same writes on the same state
carry the same fingerprint, and a run that would perform another write, or
the same write on another state, carries another. How it is computed is the
product's business; what equality means is this contract's.

With `--apply
--expect FINGERPRINT` the program computes the fingerprint of the action it
is about to perform and, when it differs, fails with `PRECONDITION_FAILED`
before anything is written, the hint saying to plan again: the caller
concludes that nothing changed and that the plan it reviewed is stale. The
result of `--apply` carries the fingerprint of the action performed. On a
transaction `--expect` has this meaning and no other. A transaction whose
plan has no stable identity declares none of this, and a caller that never
passes `--expect` is served by the re-validation, as before. The fingerprint
narrows the window between the review and the write; closing it is the
product's locking, which this contract does not prescribe.

After an `--apply` whose outcome the caller cannot tell, a connection lost
for one, a new plan says where things stand: a fingerprint equal to the
reviewed one says the action is still to be done, another that something
changed and the plan is to be reviewed again. That is why the fingerprint
covers the state and not the arguments alone.

### What a terminal does not change

An effect is declared, so it holds whatever the streams are. A terminal on
stdout or stderr changes presentation (sections 5 and 7), never whether a
command writes: a `read` that writes when stdout is a terminal is not a
`read`, and a program that installs something does it in a transaction the
user runs.

## 5. Global options

Every program accepts, on every command:

| Option | Meaning |
| --- | --- |
| `--format text\|json\|jsonl` | text for humans, json for one envelope, jsonl for records (default `text`) |
| `--json` | sets the format to `json`, the setting `--format` sets |
| `--compact` | JSON on a single line |
| `--pretty` | JSON indented, the setting `--compact` sets the other way; `--pretty=false` selects compact JSON |
| `--non-interactive` | never prompt; fail with `VALIDATION_FAILED` instead of asking |
| `--color auto\|always\|never` | ANSI colors of the text rendering, decided as "Colors" below says (default `auto`) |
| `--progress auto\|always\|never` | progress of a long run on stderr, in text mode, when stderr is a terminal (default `auto`) |
| `--verbose` | details of the run on stderr, in text mode only (default silent) |
| `--pager auto\|always\|never` | pager for the text rendering when stdout is a terminal (default `auto`) |
| `--field NAME` | render one member of `data`, in text or `jsonl` |
| `--lang TAG` | the language of the human text, chosen as "Language" below says |
| `--help` | the help of the selected command |

None of these options is repeatable; a duplicate fails with
`VALIDATION_FAILED`, even when both occurrences have the same value. An
option with a value takes exactly the choices shown, whatever name the
catalog gives its argument. `--flag=false` disables the flag, including
`--non-interactive=false`; a false flag does not activate its implied behavior.

### Where they apply

`--format`, `--json`, `--compact`, `--pretty`, `--pager` and `--field` are
the rendering options: they choose or shape what a command writes on stdout.
A `protocol-stream` command refuses every rendering option when given, and a
delegate receives every option verbatim with the rest of its arguments, as
section 9 says. `--progress`, `--verbose` and `--lang` are not rendering
options: a `protocol-stream` command accepts them and keeps its diagnostics
on stderr as section 9 requires.

### The format

`--format jsonl` is accepted by a `json-records` command, and by any command
together with `--field`. `--json` and `--format` set the same thing, as
`--compact` and `--pretty` do: the last one written on the line wins
(section 8).

An implementation
MAY honor an environment variable that selects the default format
(`MAELYS_CLI_FORMAT` in the Maelys implementations), so that an agent obtains
a JSON failure envelope from a stream command whose stdout it cannot touch.
What the environment selects is known before the command runs: a refusal it
causes, `--field` against a default of `json` for one, is a rendering
constraint of section 8 and is reported then, never after the command has
run.

### Colors: `--color`

A program MAY color its text rendering, its progress and details, and the
text of its failures. Whether a stream is colored is decided before the
command runs, by the first of these that applies:

1. `--color always` or `--color never` on the line;
2. `CLICOLOR_FORCE` set to a value other than empty and `0`, which a program
   MAY honor: colors, a pipe included;
3. `NO_COLOR` set to a value other than empty: no colors;
4. `TERM=dumb`: no colors;
5. otherwise, `--color auto`: colors when the stream is a terminal.

A request comes before a preference: whoever writes `--color always` or sets
`CLICOLOR_FORCE` asks for colors now, for a pager that reads them or a log
that keeps them, and `NO_COLOR` is a standing preference that an explicit
request overrides, as its own convention intends. Nothing in JSON is ever
colored: an envelope, a `jsonl` record and the `text` of the data of `help`
stay plain whatever decides, so that an agent never reads an escape
sequence. A program that colors nothing has nothing to decide.

### Language: `--lang`

A program writes its human text in one canonical language, which `version`
names (`lang`), and MAY write it in others. The human text is what a person
reads: the text rendering, the help, its `text` in JSON included, and the
text of a failure. Which language is decided before the command runs, by
the first of these that is set and not empty:

1. `--lang TAG` on the line;
2. a variable of the implementation, which it MAY honor (`MAELYS_CLI_LANG`
   in the Maelys implementations);
3. `LC_ALL`, then `LC_MESSAGES`, then `LANG`.

Otherwise the canonical language is used. A `TAG` is a language of two or
three letters, then optionally a script of four letters and a region of two
letters or three digits, each after a `-` (`fr`, `fr-CA`, `zh-Hant-TW`,
`es-419`), the subset of RFC 5646 the catalog declares as the pattern
`^[A-Za-z]{2,3}(-[A-Za-z]{4})?(-([A-Za-z]{2}|[0-9]{3}))?$`, and is compared
regardless of case. A malformed one fails with `VALIDATION_FAILED` on the
line; from the variable, it decides all the same and gives the canonical
language, never a failure and never the next source. A locale `language_TERRITORY` with
a codeset or a modifier reads as `language-TERRITORY` (`fr_FR.UTF-8` is
`fr-FR`, and `sr_RS@latin` loses its modifier); `C`, `POSIX`, `C.UTF-8`, any
`C.` locale and a locale that does not read so give the canonical language.
`LANGUAGE`, which GNU gettext reads first, is not read.

The source that decides decides alone. Its tag is looked up as RFC 4647
says, cut from the right until a language the program has (`fr-CA`, then
`fr`), and a tag the program has no language for gives the canonical one:
never a failure, never the next source. A program with no language but the
canonical accepts `--lang` and writes as before. A request comes before a
preference, as for colors: `--lang` and the variable are asked for this
line, a locale is a standing preference.

The language changes the human text and nothing else. `describe` is the
same document in every language; the members of a failure envelope, its
`message`, `hint` and `issues` included, the data of `version`, the
`commands` of `help`, the words of `__complete` and the rendering of a
`json-records` command's records are the same; a member `--field` renders
is the one JSON carries. The first line of a failure in text keeps `PROGRAM:
[CODE] `, and its hint line the form `Label: hint`, a label then a colon:
the label and the message may be translated. An agent that reads text sets
`LC_ALL=C` or reads JSON.

### Progress and details: `--progress`, `--verbose`

Progress and details follow the example of git's progress and of `--color
auto`. In text mode a program MAY show the progress of a long run on stderr:
with `--progress auto`, the default, only when stderr is a terminal, so that
a human sees it and a pipe or a log does not; `always` forces it, `never`
suppresses it. Progress is transient: the program finishes or erases it
before it exits, and never writes it to stdout. `--verbose` adds the details
of the run on stderr, what the program does, waits for and skips, one line
each, default silent, whatever stderr is; a detail line SHOULD carry a
distinct prefix (`PROGRAM: `, as git's `remote: `).

Under `--format json` or
`jsonl` both options are accepted and write nothing, so that an agent's
envelope stays alone on its stream. A program that has nothing to show
accepts both and produces nothing more, never an error. A progress or detail
line is never an envelope and never starts with `PROGRAM: [`, the rendering
of a failure; both are colored under the same rule as that rendering
("Colors" above).

One spelling across products, as for `--apply`: a product
MUST NOT declare another option for the same intents; a finer diagnostic
(`--debug`, a trace) is a product option with its own meaning. An agent
checks that `globalOptions` lists them before passing them: a program pinned
to an earlier tag of this contract does not have them.

### The pager: `--pager`

A pager follows git too. In text mode, with `--pager auto`, the default, a
program MAY send its rendering through a pager when stdout is a terminal, so
that a human browses a long rendering as `git log` is browsed. A pager is
never started when stdout is not a terminal, as git never does; `always`
pages whenever stdout is a terminal, even where a product setting would
disable it; `never` disables it. `--non-interactive` implies `--pager never`:
a pager waits for a human, and the option promises none.

The pager is the
executable and arguments named by `PAGER`, split using POSIX shell quoting
and backslash rules, without shell expansion, pipelines or redirections.
An empty or whitespace-only `PAGER` disables it; when it is unset the
program runs `less` and sets `LESS=FRX` unless `LESS` is set, as git does, so
that a short rendering passes through and colors survive. When the pager
cannot be started, or its command cannot be parsed, the rendering goes to
stdout unchanged.

The pager receives
the rendering that would have gone to stdout, colored as `--color` decided
on that stdout, not on the pager's pipe; it changes neither the exit code
nor the failure rendering, which stays on stderr. Under `--format json` or
`jsonl` the option is accepted and nothing is paged. A program without a
pager accepts the option and writes to stdout as before.

### One member of the result: `--field`

`--field NAME` renders one member of `data` instead of the whole result, so
that a human reads a member without a query tool. `NAME` is a top-level
member of `data`, never a path: a path language is the trade of `jq`, and
half of one is worse than none. A name `data` does not carry fails with
`VALIDATION_FAILED`, never an empty output, because a silent empty result in
a pipe is the costliest failure mode.

A refusal to render MUST NOT follow a write: a caller that reads
`VALIDATION_FAILED` concludes that nothing changed. On a command that may
write, that is a transaction, with or without `--apply`, and an `execute`
command, the name is therefore checked before the command runs, and against
the catalog: `NAME` MUST be listed in the top-level `required` of the
command's `outputSchema`, and any other name fails with `VALIDATION_FAILED`
while nothing has been written. A member the schema leaves optional is
refused there even when this run would have carried it: what such a command
accepts is read in the catalog, never in the result. A schema that requires
no member therefore accepts no `--field`. A `read` command may decide on
`data`, a refusal costing nothing there.

In text mode the member is rendered by the pipe rules of section 7. An array
whose every element is an object gives one row per object, the columns being
the sorted union of their top-level member names; any other array gives one
value per line; an object gives one row with its members as columns; any
other value gives its escaped value on one line. An empty array gives no
lines. A header is allowed on a terminal only, and only where there are
columns to label. In `jsonl` mode an array gives one compact JSON value per
line and any other member gives exactly one line; the rendering is total, so
`--field NAME --format jsonl` is valid on every command and what a format
accepts is read in the invocation and in the catalog, never in the data.

`--field` with `--format json` fails with `VALIDATION_FAILED`: `data` is
governed by the descriptor's `outputSchema`, and a filtered envelope would no
longer validate against it. It
pages like any text rendering, changes no exit code, and leaves the failure
rendering alone, a failure carrying no `data`. On a `json-records` command
`--field records` is allowed and renders what the command already renders.

## 6. Built-in commands

| Identifier | Pattern | Data |
| --- | --- | --- |
| `help` | `help [COMMAND_ID]`, also `--help` | `{"text": ..., "commands": [ids]}` |
| `version` | `version`, also `--version` | `product`, `program`, `version`, `contract`, `cliApi`, `framework`, `lang` |
| `describe` | `describe [COMMAND_ID] [--summary] [--prefix PREFIX]` | section 1 |
| `completion` | `completion bash\|zsh\|fish` | `{"shell": ..., "script": ...}`; text mode prints the script |
| `complete.candidates` | `__complete -- WORDS...`, hidden, `json-records` | `{"count": N, "records": [{"word": ...}]}` |
| `completion.install` | `completion install SHELL [--apply]`, reserved: offered or not | `mode`, `shell`, `files`, `catalog`, `activate` |

### `help` and `version`

`--help` and `--version` are `help` and `version` spelled as options: as the
first word of the line each selects its command, and so does each after
global options only. A line that starts with options `globalOptions` lists,
each with its value when it takes one, and whose first other word is
`--help` or `--version`, reads as if that word came first: the global
options apply (`PROGRAM --lang fr --help` is the help in French, `PROGRAM
--json --version` the envelope of `version`), and the rest of the line is
that command's. A global option selects no command and runs nothing, so it
cannot take a line's help or version away. The word is `--help` or
`--version` as written: `--help=false` asks no help, and a word an option
takes as its value is that value (`PROGRAM --field --help` asks none). The
options are not judged to resolve the line: a malformed or repeated one
fails at step 2, in the name of `help` or `version`. A delegate is not
concerned, its pattern starting with a command's word.

`--version` has no other place: after a command it is an option that command
does not declare, and the line fails with `VALIDATION_FAILED` like any other
such line, so that a program asked its version never runs something else.
`PROGRAM --version --help` gives the help of `version`, the words after
`--version` being that command's; `PROGRAM --help --version` fails, as
`help --version` does.

`help` of a word that is no identifier of the catalog but a prefix of some,
in the sense of `describe --summary --prefix` (section 1), gives the help of
that family: the commands whose identifier starts with that word and a dot,
hidden ones left out, in catalog order: `help note` lists `note.write` and
the other commands of `note`. A word that is an identifier gives that
command's help even when it is also a prefix. Any other word fails with
`INVALID_COMMAND`, as `describe` does: a word that is neither an identifier
nor the prefix of a command a human is shown, a string that only begins one
(`help no`), and a word of no command at all. `help` has no other subject: a
program offers no topic of its own under `help`, whose operand names commands
and only commands, so that a word a product may choose for a command tomorrow
answers the same today. A program pinned to an earlier tag of this contract
answers a prefix with `INVALID_COMMAND`.

`--help` after the words of a command gives the help of that command, as
`help COMMAND_ID` does, and the command does not run, whatever else the line
carries, `--apply` included: asking how a command is used never performs it.

It works on an incomplete line, which is when help is asked: what the line
as a whole lacks, a required option, an operand, an option another one
requires, is not held against it. What one option says alone still is: an
option the command does not have, a repeated one or a value of the wrong
kind fails first and names the command (section 8). From there on the line
is rendered as `help` is: `--format jsonl` without `--field` is refused as it
is for `help`, the help not being records, and `--field commands` renders the
identifier.

The envelope then names `help`, the command whose data it carries: that
`data` is the help's and would not validate against the `outputSchema` of the
command asked about. A line that fails instead, on an option the command does
not have for one, names the command it resolved, as any failure does. A
`passthrough` command and a delegate receive `--help` verbatim (sections 2
and 9).

The text of the help of a command, for `help COMMAND_ID` as for `--help`
after its words, shows the synopsis of that command, whole or with its
optional options summarized. An optional option is
a bracketed group whose first word is an option (`[--cwd PATH]`,
`[--lenient|--strict]`); such groups may leave the line for a word that
stands for them (`[options]`), whose spelling is the implementation's, and
its place too, before `--` when the synopsis has one: nothing after it is
an option. Everything else stays as `usage` writes it and in its order: the
words of the pattern, the operands, the required options, and `--` with
what follows it, which ends the alternative. How the synopsis is laid out is
the implementation's as well: an alternative ends at ` | ` or with its line,
and a line too long for the page may be folded, the lines that continue it
indented deeper than it. `create [--cwd PATH] [--
PROGRAM [ARG...]]` is shown as written or as `create [options] [-- PROGRAM
[ARG...]]`, never as `create [options]`: where the line of another program
goes is what a person asks the help. The synopsis says nothing of what the
place of an option among the others means, which the descriptor does not
declare: a product whose option applies to what precedes or follows it says
so in that option's `summary` and shows it in an example. A program pinned
to an earlier tag may show less.

In the data of `help`, `commands` lists the identifiers of the commands the
text shows: every command it lists for `help`, the one asked for `help
COMMAND_ID` and for `--help` after a command, the commands of the family for
`help PREFIX`. An agent goes from a help to `describe COMMAND_ID` without reading `text`, and since the envelope names
`help`, `commands` is where the answer says which command it is about. The
general help never lists a hidden command, in its text or in `commands`;
asked by its identifier, a hidden command is the one `commands` names, as `describe COMMAND_ID` answers for it:
answering who names it is not offering it.

### Completion

`completion SHELL` prints the script and writes nothing; in text mode the
script alone, so that a shell loads it straight from the command (`source
<(PROGRAM completion bash)`). The script depends on nothing but its shell,
the program and its own text. It obtains its candidates from the program, by
calling `PROGRAM __complete -- WORDS...` at each completion, or from the
catalog it was generated from, carried in its text; it MAY do both. Either
way, for every word list it offers the words `PROGRAM __complete -- WORDS...`
returns, no others, and falls back to the shell's file completion when that
list is empty: `__complete` is the oracle and the script a rendering of it,
as `help` is a rendering of `describe`. A description a shell shows beside a
word is presentation; the words are the contract.

A script that carries its candidates MUST carry the `version` of the catalog
they come from. It is current while that catalog is unchanged, and whoever
installs it regenerates it when the program changes; how staleness is
detected is the implementation's business, not this contract's. After the
pattern of a delegate, whose words the catalog does not hold (section 9),
such a script calls `__complete`.

Candidates come from the catalog: command
words, that is the first word of each command and, after the first words of
a command of several, its next word (`write` after `note`); options not yet
given with hidden options excluded; choices; command identifiers after
`help` and `describe`, and identifiers only: a family is typed, its commands
are offered. A hidden or an unavailable command is never offered, as a word or as an identifier: `describe` still answers
for it, completion does not propose it. Whether options are offered before a
`-` is typed is the implementation's choice, and a script follows its own
`__complete` either way. At the root, before any word but global options,
none included, a word that starts with `-` is completed with `--version`
among the candidates, the line reading as `PROGRAM --version` would.

### Installing the completion

`completion.install` is reserved. A program MAY offer the installation of
its completion; one that does declares exactly this, for the reason `--apply`
has one spelling: pattern `completion install SHELL`, the transaction effect
`{"plan": "preview", "apply": "apply"}` with `--apply`, `json-envelope`, and
`data` with `mode`, `shell`, `files` (one entry per file touched: `path`,
`kind` `script` or `managed-block`, `action` `create`, `update` or
`unchanged`), `catalog` (its `version`, and the implementation's `digest` if
it keeps one) and `activate`, the exact command that loads the completion in
the current session. An installation that binds its plan (section 4) adds
`--expect` and `fingerprint`, which say what would be written over what is
there, where `catalog` says which catalog the script was generated from.

The plan names every path and writes nothing, as
section 4 requires; `--apply` writes the script, adds or replaces one
identified block in the shell's startup file where the shell needs one, and
leaves the rest of that file as it was. A program that declares nothing of
this installs nothing: packaged programs install their completion through
their package. An agent checks that the catalog declares
`completion.install` before invoking it.

## 7. Envelopes

Success, on stdout only:

```json
{"schemaVersion": 2, "contract": "agent-cli/v2", "command": "note.write",
 "ok": true, "exitCode": 0, "data": {}}
```

Failure, on stderr only, stdout empty:

```json
{"schemaVersion": 2, "contract": "agent-cli/v2", "command": "note.write",
 "ok": false, "exitCode": 1,
 "error": {"code": "VALIDATION_FAILED", "message": "Stable causal diagnostic.",
           "hint": "Next safe action."}}
```

`command` is the identifier of the resolved command, `help` when the line
asked for the help of a command and got it (section 6), or `unknown` when
resolution failed. `error.message` states the first causal failure in plain
language; `error.hint` gives the next safe action and SHOULD be present;
`error.issues` lists `{"code", "path", "message"}` entries: a refusal of
steps 1, 2, 4 and 6 of section 8 carries exactly one, its first cause, with
a reserved code and the path section 8 gives ("What a refusal names"), and a
product MAY add entries for causes of its own, a schema failure inside the
command among them. The text rendering shows none of them. `data` is governed by the descriptor's `outputSchema`. A
`json-records` command renders `{"count": N, "records": [...]}` in the
envelope, `count` being the number of `records` in that envelope (a total
beyond it is an `x-` member), one compact record per line with `--format
jsonl`, and in text one
row per record plus, when stdout is a terminal, an optional header; there it
MAY align columns and color, and pages as section 5 says. Into a pipe it
renders one plain line per record, with fields separated by tabs. The columns
are the union of the records' top-level member names, sorted lexicographically
by Unicode code point; every row uses those same columns. A missing member
is an empty field; a string is printed without JSON quotes, escaping
backslash, tab, carriage return and newline as `\\`, `\t`, `\r` and `\n`.
Other ASCII control characters (U+0000 to U+001F, and U+007F) use `\uXXXX`.
Every other value, including `null`, a boolean, an array or an object, is
compact JSON. An empty object still has a row; zero records produce no lines.
Each row ends with a newline, with no header or terminal escape sequences.
Column order does not depend on `outputSchema`, whose job is validation.
Thus `wc -l`, `cut` and `grep` see records and nothing else. The stable machine
form is `jsonl`: the columns in text can vary with the members present in a
result. `--field` of section 5 applies these rules to one member of `data`. Text is not a lossless interchange format (an absent member and an
empty string both render as an empty field).

Text rendering of a failure is `PROGRAM: [CODE] message` on stderr, followed
by `Hint: ...` when present, colored as section 5 decides ("Colors"); in a
language other than the canonical one the message and the label `Hint` may be
translated, as section 5 says ("Language").

The format selects the rendering, never the stream. In text mode as in JSON,
the rendering of a success goes to stdout and the rendering of a failure to
stderr. A validation that found violations (exit `2`, section 8) is a
success: its verdict is data, on stdout in every format. stderr carries what
accompanies the run, failure envelopes and, in text mode, the progress and
the details of `--progress` and `--verbose` (section 5), never the result.

A failure leaves stdout empty in every format, `jsonl` included. A command
writes no record before it knows that it succeeded, so a consumer never has
to tell a whole result from the beginning of one. Output that must flow while
the work runs belongs to a `protocol-stream` command (section 9), not to a
`json-records` one.

## 8. Exit codes and error codes

Exit codes: `0` completed, `1` execution failure, `2` a validation correctly
executed that found violations (the envelope has `ok: true` and reports them
in `data`). A negative authorization decision is a successful read, never
exit 1. A stream command or a delegate propagates the exit status of the
underlying process, `128 + signal` on signal termination.

### The order of the refusals

Errors are reported in this causal order:

1. command resolution (`INVALID_COMMAND`), with the default command in a
   program that declares one (below);
2. what one option says alone: its spelling, its support by the command, its
   duplication, the kind, range and choice of its value;
3. `--help` on the line, when the command is neither a delegate nor
   `passthrough`: the help of the command is what is rendered, steps 4 and 5
   are skipped and step 6 is that of `help` (section 6);
4. what the line says as a whole: option dependencies and conflicts,
   required options, operand arity and kinds;
5. availability: a command whose `available` is `false` fails here and does
   not run, with `UNSUPPORTED` when the function is absent from this build
   or version, or with the listed code that names the cause better
   (`NOT_FOUND` for a helper that is not installed), the message carrying
   the reason. Its line is read first, so a line that is wrong is told so;
   its rendering is never reached, so `--format jsonl` on it names the cause
   and not the format. `describe` answers for it, and so does its help,
   step 3 coming before this one;
6. rendering constraints;
7. inside the command: file type and permissions, syntax, schema, policy,
   state and concurrency preconditions.

A failure of steps 1 to 5 names the command the line resolved, or `unknown`.

### What a refusal names

A refusal of steps 1, 2, 4 and 6, the program's own reading of the line,
MUST carry in `error.issues` exactly one entry, its first cause, whose
`code` is one of the list below and whose `path` says what part of the line
is at fault, so that an agent corrects the line without reading a message.
`error.code` stays `INVALID_COMMAND` or `VALIDATION_FAILED`, and
`error.message` and `error.hint` are unchanged; the entry's `message` is a
sentence for a person, as `error.message` is, in the canonical language. Of
several causes within one step, which comes first is the implementation's:
the text orders the steps, not what a step judges. A refusal of steps 5 and
7 is not concerned: its code already names its cause. A refusal on a limit
of the implementation, which neither the descriptor nor this text sets (more
options on a line than it reads), is no cause of the list: its one entry
carries a code of the product's own, named as its error codes are
(`ACME_TOO_MANY_OPTIONS`), and a `path` by the grammar below.

| Code | Step | The cause | `path` |
| --- | --- | --- | --- |
| `UNKNOWN_COMMAND` | 1 | no command is named by the line | the first word, as written, empty for an empty line |
| `UNKNOWN_OPTION` | 2 | an option the command does not declare, `--dry-run` on a transaction and `--version` after a command included | the option as written, before any `=` |
| `NOT_AN_OPTION` | 2 | a word with one dash before `--` | the word as written |
| `DUPLICATE_OPTION` | 2 | an option written twice | the option |
| `MISSING_VALUE` | 2 | an option that takes a value ends the line | the option |
| `VALUE_KIND` | 2, 4 | a value that is not of its kind, an empty one included, beyond 64 bits or of the wrong width | the option or the operand |
| `VALUE_RANGE` | 2, 4 | a value outside `minimum` and `maximum` | the option or the operand |
| `VALUE_CHOICE` | 2, 4 | a value outside `choices` | the option or the operand |
| `VALUE_PATTERN` | 2, 4 | a value that does not match `pattern` | the option or the operand |
| `UNEXPECTED_OPERAND` | 2 | a bare word before `--` in a line that selected the default command | `operands` |
| `MISSING_OPERAND` | 4 | a required operand is absent | the first absent operand |
| `EXTRA_OPERAND` | 4 | more operands than the command takes | `operands` |
| `REQUIRED_OPTION` | 4 | a required option is absent | the option |
| `REQUIRES` | 4 | an option without one it requires | the option that requires |
| `CONFLICTS` | 4 | an option with one it conflicts with, or with an operand | the option |
| `ALL_OR_NONE` | 4 | some of the options of a group or an `all-or-none` constraint | the rule's options |
| `AT_MOST_ONE` | 4 | more than one of the options of an `at-most-one` constraint | the rule's options |
| `EXACTLY_ONE` | 4 | not one of the options of an `exactly-one` constraint | the rule's options |
| `RENDERING` | 6 | a rendering the command refuses: `jsonl` without records or `--field`, `--field` with `json` or naming a member it cannot carry, a rendering option on a stream | the option refused |

A `path` is a string when it names a part of the line: an option by its
`long` as `describe` writes it (`--timeout-ms`, whether the line wrote
`--timeout-ms=0` or not), an operand by its `name` (`FILE`), `operands` for
the operands as a whole, a word as written for `UNKNOWN_COMMAND`,
`UNKNOWN_OPTION` and `NOT_AN_OPTION`, and a rule's options in their
declared order joined by commas (`--a,--b`), which no `long` contains. A
string that starts with `--` names an option, as in `conflictsWith`. A path
never carries a value the line gave: a word too many or a bare word is
`operands`, not the word.

The same grammar holds for the entries a product adds. A member of a
document the command read is an array, its source first, then the names of
members and the indices of arrays (`["stdin", "start", "prompt"]`,
`["--config", "limits", "memory"]`, the option or operand that named the
file as its source); any other object of the product is a bare name it
documents (`provider`), an operand's `name` of the command it answers for
taking precedence. The codes of the list are reserved: a product MUST NOT
use one for another meaning, and names its own as it names its error
codes. A program pinned to an earlier tag carries no such entry.
A word after `--` is an operand whatever its spelling: `--help` and
`--version` there ask nothing. `--help=false` asks no help.

There is no short option. Before `--`, a word that starts with `-` and does
not stop there is neither an option nor an operand: the line fails at step
2 with `VALIDATION_FAILED`, in the name of the command it resolved, and with
`INVALID_COMMAND` when it resolved none, step 1 coming first. `-` alone is
an operand. A negative number meant as an operand is written after `--`: a
refusal is corrected by the caller, a file named `-f` is not, and a caller
who writes `-v` by habit learns that options are spelled `--name`. A command
that takes another program's line takes it after `--` for the same reason:
before it, a word of that line that starts with a dash is refused like any
other (`run -- sh -c true`, not `run sh -c true`). A delegate is not
concerned, its line being read by nobody here (section 9).

Two options that set the same thing do not conflict: the last one written
on the line wins. `--json` and `--format` set the format, `--compact` and
`--pretty` the layout of JSON. A caller that wraps a program sets a format
and its own user adds another at the end of the line. The same option
written twice is still a duplication of step 2: `--json --json`, `--format
json --format text`.

### A line that names no command

In a program whose catalog declares `defaultCommand`, and in it alone, step
1 reads the first word of the line, and that word only, global options
followed by `--help` or `--version` counting as that word (section 6):

- `--help` or `--version` selects `help` or `version`, as in every program
  (section 6), after global options only as in first place;
- the first word of a command's pattern resolves as usual, a command of
  several words included;
- any other word that starts with `-` (an option, `--`, a word with one
  dash) selects the default command, and so does an empty line;
- any other word fails with `INVALID_COMMAND`. An unknown word is never
  taken for an operand of the default command: a typing error is told, not
  run.

No word further on is sought as a command. When the first word selected the
default command, the rest of the line is that command's, read by its
declaration from step 2 on. A word an option takes as its value is that
value, a command's name or not: `PROGRAM --label list` gives `--label` the
value `list`. Before `--`, a word that is neither an option nor the value of
one is not an operand of the default command: the line fails at step 2 with
`VALIDATION_FAILED`, in the name of the default command. `PROGRAM --json
list` does not run `list`, `PROGRAM list --json` does. The operands of the
default command are written after `--`: `PROGRAM -- FILE`. A word with one
dash, `-h` included, fails at step 2 in the name of the default command, as
it would after that command's pattern.

The selected command is the default command in every respect: its
validation, its help (`PROGRAM --label VALUE --help` gives the help of the
default command and runs nothing), its effect, a transaction planning
without `--apply` and a stream keeping its stdout, and its envelope, which
names it. A line that selects the default command and the same line written
after its pattern give the same answer. A refusal or a failure of the
default command is its own: the program tries no other command, before the
handler or after it. `help` SHOULD say which command is the default, that a
line starting with any other option than global options followed by
`--help` or `--version` is its, and show it invoked both ways: `PROGRAM
--lang fr --help` is the help of the program, `PROGRAM --label x --help`
that of the default command. `__complete` reads its words as
the line would be read: after a first option they are completed as the
default command's, and at the root a word that starts with `-` is completed
with the options of the default command among the candidates.

Declaring a default command can stop a line that ran: `PROGRAM --json list`
selects the default command and is refused, `PROGRAM list --json` is the
form that runs `list`. In a program that declares no default command none of
this applies. How it reads an empty line, or a line that starts with an
option other than global options followed by `--help` or `--version`, is as
it was: this version does not settle it, `PROGRAM --json version` among
them, though `PROGRAM --json --version` is settled.

### Error codes

| Code | Boundary |
| --- | --- |
| `INVALID_COMMAND` | Command not found. |
| `VALIDATION_FAILED` | Input shape, option, type or limit invalid. |
| `PRECONDITION_FAILED` | State changed or does not allow the transaction. |
| `POLICY_FAILED` | Policy could not be loaded or evaluated. |
| `ACCESS_DENIED` | Negative security decision, untrusted file or binary. |
| `NOT_FOUND` | Required resource absent. |
| `IO_FAILED` | System read or write failed. |
| `PROCESS_FAILED` | Subprocess or external command failed. |
| `PROTOCOL_FAILED` | Message or manifest violates its protocol. |
| `UNSUPPORTED` | Function absent from this build or version. |
| `UNEXPECTED` | Unclassified defect to fix in the implementation. |

A product MAY add codes for boundaries of its own domain
(`REVISION_CONFLICT` in Hermes); it MUST document them and MUST NOT reuse a
listed code for another meaning. A code is what a generic agent reads to
decide its next step, and an unknown one only tells it to stop: a product
SHOULD keep the listed code when its boundary is one of the list and carry
the cause of its own beside it, in `error.issues` (`{"code": "PANES_CONFIG",
"path": "panes.conf", "message": ...}`) or in a member named `x-`, which the
`error` object admits ([extensions](extensions.md)). A code of its own is for
a boundary the list does not name.

## 9. Protocol streams and delegates

`stream` commands and delegates (`external: true`) are the only exceptions
to the envelope. They keep diagnostics on stderr, never inject banners,
progress or JSON into their stdout, where nothing is written but the
protocol or the child's output, and declare `outputMode:
"protocol-stream"`. A command implementing a named protocol identifies it
through `protocol`; a command merely relaying a child's stdio declares none,
as section 2 says.

A stream command refuses the rendering options, the ones that choose or
shape what a command writes on stdout: `--format`, `--json`, `--compact`,
`--pretty`, `--pager` and `--field`. Its failures are envelopes on stderr
like any other, and the environment's default format is how an agent has
them in JSON (section 5). A delegate refuses nothing: it receives every
argument after its pattern verbatim, including `--help`, and owns its exit
code.

What makes a delegate is not that the command starts another program, but
that the catalog does not own what follows the pattern: the words, the help
and the completion there are the other executable's. A command that keeps its
own grammar, options the program parses, its own `--help`, operands it types,
and relays the stdio of a child it starts is a `stream` command with
`external: false`, whether it names the child or receives it as an operand:
the program still answers for the command line, and `__complete` after its
pattern returns the program's words. A delegate declares the effect
`execute`, the action being the other executable's, and no `protocol`, a
protocol being what a program implements itself.

`__complete` after a delegate's pattern returns the words the delegate's own
completion returns, the same in every format, or none when it has none or is
not installed. The program adds no word of its own to them: what follows the
pattern is the delegate's command line, and an option there is the
delegate's, even when it is spelled like one of the program's.

## 10. Proof of implementation

The catalog is the executable source of truth: the parser, `help`,
`describe`, the tests and any generated reference derive from it; nothing
maintains a second usage string. Any command change updates, in the same
change, the catalog entry, the handler, the output schema, the tests and the
generated reference. The conformance kit is run in the implementation's
continuous integration against its own binaries. A framework's products
exercise only the declarations they happen to use, and a declaration nothing
exercises is a declaration nothing has judged, so a framework also runs the
kit against a program of its own that declares every form it offers.

## 11. Versions of this contract

`agent-cli/v2` is the identifier of this document. A compatible clarification
or addition (a new optional member, a new value kind, a new invocation that
leaves existing invocation semantics and machine documents unchanged) is a new tag of this
repository and keeps the identifier. Such an addition may be mandatory in the
text of the tag that introduces it: an implementation is conformant to the
tag it pins, and takes the addition on when it moves its pin.

An implementation is a program, or a framework that programs are built on. A
framework owns the trunk of section 5 for its products: such a product
declares none of it and reaches a tag only once its framework has. A
migration note addresses whoever writes the trunk, which for that product is
its framework; the product's own move is to the framework's release that
carries the addition, and pinning this repository earlier buys it nothing.

An agent that
reads `agent-cli/v2` therefore relies on the catalog, not on the identifier,
to know which forms a program accepts. An incompatible change (a member
removed, a meaning changed, a required member added to an existing document)
changes the identifier to `agent-cli/v3` and starts a new document.

These compatibility guarantees cover invocation semantics, exit codes and
machine forms (`json`, `jsonl`, and protocol streams). Human text layout and
terminal presentation may evolve within v2, subject to the rules of the
pinned tag; the changelog records changes to the pipe rendering as well.
Consumers that need stable fields use `json` or `jsonl`.
