# Design: the KB as resource manifest

**Status:** contract proposal. Nothing here is implemented, measured or enforced unless the sentence
says so. Companion to `docs/threat-model-audit-2026-12-10.md` (measurements) and
`docs/DESIGN_RESOURCES.md` (design, rulings, gap ledger). This document adds one thing: the
record shape a knowledge-base entry needs in order to serve as a resource manifest, and the
validator that would make the shape real.

## 0. Status and label discipline

This is a CONTRACT PROPOSAL. It is not a measurement, and it is not a ruling that anything gets
built.

The label rule is inherited, not invented: `docs/DESIGN_RESOURCES.md` R9 — "Declared is not
measured, so every claim carries its label." The audit's §0.1 frame says the same at claim level.
Two labels are used below and only two:

- **MEASURED** — with one clause saying how it was measured.
- **TARGET** — the intended contract, not yet true.

`MEASURED` admits two grades of clause: `MEASURED (author read)` where the author of the section read the fact in code themselves, and `MEASURED (symbol-scoped report)` where the fact comes from a symbol-scoped code read reported by a sub-agent and cited by symbol but not re-read by the author.

Where a TARGET is currently false, the sentence says so. Where this document cannot check its own
claim, §8.3 and §12 say that instead of softening it. A third label was considered — "DECIDED", for
rulings — and rejected: a decision no receipt enforces is a TARGET with better manners.

This document is subject to its own test (§8). Where it cannot pass that test it says so in §12
rather than calling the proposal done.

## 1. The question

Can the knowledge base serve as the manifest for the resource system? That is: can a KB entry be the
thing the resource system reads to know (a) what a resource is, (b) who owns each of its five facts,
and (c) whether the claim is proven?

Answer: **not today.** Three reasons, each specific:

1. The front-matter schema in use cannot carry a fact, an owner or a verdict (§2.1).
2. The one file that looks like a manifest states in its own text that nothing reads it (§2.2).
3. The two document families cite evidence in incompatible ways, so one entry cannot be cited to
   both (§2.3).

None of the three closes itself. All three are shape problems, and shape is what this document is
about.

## 2. Three debts that make "the KB as manifest" a wish today

### 2.1 The schema is decorative

MEASURED (recon of `.thoughtmachine/knowledge`, counted over the tree with `os.walk`, 2026-12-11):
151 files, 141 of them `.md`; 39 `.md` files open with a YAML front-matter block and 102 do not.
Keys actually present: `tier` (39 files), `owner` (39), `last_verified` (39),
`verified_against` (39), `expires_when` (39), `title` (31), `created` (8). No `status`, `kind`,
`id` or `lifecycle` key appears in any block in the tree.

MEASURED: a checker exists — `tools/kb_schema.py::validate`, one definition in the tree — but it
validates value shapes only: `tier` in 0–3, `last_verified` parses as a date,
`verified_against` is a list of strings, `expires_when` is a date or the string `never`. It
requires no key, checks nothing about `owner` or `title`, passes unknown keys silently, and a file
with no front matter at all is skipped rather than rejected.

So the schema is decorative in the precise sense: it can reject a malformed value and cannot reject
a malformed entry. A file that names no owner, cites nothing and claims nothing validates.

MEASURED (quoted from `.thoughtmachine/knowledge/project/kb_upgrade_plan.md`): "Staleness is inert,
not clean: 134/134 unknown." The same document concludes that "any front-matter field whose only
consumer is staleness (`expires_when` on 4 tier-2 docs) is decorative today."

TARGET: an entry that cannot answer "who owns this fact, where is it decided, what proves it" is
invalid, not merely thin.

### 2.2 The manifest has no reader

MEASURED (quoted from `.thoughtmachine/knowledge/manifest.yaml`, its own header): "Knowledge-base
manifest — P0 artifact (hand-written, informational only)." and, in the same block, "NOTHING READS
THIS FILE YET." The header adds: "Editing it changes no behaviour. Markdown remains the source of
truth; this is derived metadata."

A declaration with no consumer is a comment. That is not a criticism of the file; it is an accurate
self-description, and it is the state the manifest must be lifted out of before anything downstream
may depend on it.

TARGET: exactly one reader, named in this document (§8), and a receipt that goes red when the reader
stops accepting a well-formed entry.

### 2.3 Two citation regimes, and neither is sufficient

The audit requires a chokepoint cited as `path:line` (§0.1). The KB design documents forbid line
numbers: `design_resource_grid.md` states "symbol + file, never line numbers", and
`design_permission_facts_ownership.md` states that "every fact below is cited by **symbol +
file** only. No `file:line` references anywhere in this document."

This is not a style dispute. A line number is a reading with a timestamp: it points at one moment of
one file and rots silently when the file moves. A bare symbol is an address: it survives the move
and cannot be pointed at, so "the chokepoint is X" is not, by itself, falsifiable.

Neither is sufficient alone. §4 resolves the conflict rather than picking a side.

## 3. The unit of a manifest entry

One entry = one resource. Not one subsystem, not one topic, not one fear.

"Resource" is used here in the audit's §6 sense — a container, a worktree, a git resource —
described in five facts. It is not redefined here.

A manifest entry is not a design document. Design documents argue; manifest entries assert. The
`project/design_*` domains in the KB stay design documents and do not become manifest entries by
relabelling: an entry is a different object with a different failure mode — a wrong assertion, not a
weak argument.

## 4. The record shape

For each of the five facts — Existence, Envelope, Lifecycle, Control, Observability (audit §6;
facts, not phases; not redefined here) — the entry carries five required fields.

### 4.1 The fields

| Field | Must contain | Invalid when | Seen by |
|---|---|---|---|
| `owner` | one symbol address (§4.2) of the site whose answer is authoritative for that fact | two addresses; a category ("the infra layer") instead of a site; a symbol with zero or two definitions (§5) | the single-definition census (§5) |
| `chokepoint` | one symbol address plus a derived line, and the `last_verified` date at which the line was resolved | a hand-typed line; no site; a site that cannot refuse (§5) | the symbol resolver (§4.2) |
| `receipt` | a kind (existence / mutation / negative), a decision-or-effect claim, and a destination test node, named and resolved when the entry is written | absent; a kind outside the three; a node that does not exist; a kind with no decision-or-effect claim | the test collector (§8.2) |
| `residual` | one sentence naming what the field does not cover | absent; empty; a confidence disclaimer (§7) | a human reviewer, plus a length check only |
| `verdict` | one of the audit's seven (§0.2), and nothing else | a word outside that vocabulary; two verdicts; ENFORCED recorded with no receipt | enum check (§8.2) |

The field names are required keys, not optional sections. A fact whose fields are absent must still
appear, with a verdict (§8.3).

### 4.2 The chokepoint field is an address, not a line

TARGET: the `chokepoint` field carries two things — the **address**, written `path::symbol`, and the
**line**, derived by resolving that symbol at the entry's `last_verified` date, never typed by hand.

A hand-written line is a claim. A derived line is a reading. That is the whole of §2.3: the address
survives refactors, the derived line stays falsifiable because it is recomputed, and
`last_verified` records when the reading was taken.

TARGET: a pin — a receipt that re-resolves the symbol and compares the result to the recorded line —
keeps the recorded line honest. No symbol resolver exists in the tree, so this is a mechanism with
no implementation (§12).

The residual of this choice, stated here rather than in a footnote: symbol resolution is textual and
static. A symbol behind `getattr`, a re-export under another name, or a name assembled at runtime
will not resolve. When that happens the entry says so in the fact's own
`residual`; it does not fall back to a hand-typed line and keep a form that looks receipted.

### 4.3 A schematic entry

SCHEMATIC: the block below shows the form, not a citation. Every address, date and node in it is a
placeholder (`path/to/...`, `YYYY-MM-DD`, `tests/test_something.py::test_name`); nothing in it may be
read as a measurement of the tree.

```text
---
tier: <0-3>
title: <one line>
owner: <symbol address of the site whose answer is authoritative>
last_verified: YYYY-MM-DD
verified_against: [<path whose change would invalidate this entry>]
expires_when: YYYY-MM-DD | never
sandbox_tier: container | host-sandboxed | host-trusted      # entry-level, required (§4.4)
---

Existence:
  owner:      path/to/authority.py::SymbolName
  chokepoint: path/to/authority.py::SymbolName @ YYYY-MM-DD
  receipt:    existence | effect | tests/test_something.py::test_name
  residual:   <one sentence: what this claim does not cover>
  verdict:    <one of the audit's seven>

Envelope:
  owner:      path/to/envelope_authority.py::SymbolName
  chokepoint: path/to/envelope_authority.py::SymbolName @ YYYY-MM-DD
  receipt:    negative | decision | tests/test_something.py::test_name
  residual:   <one sentence: what this claim does not cover>
  verdict:    <one of the audit's seven>

Lifecycle:
  owner:      path/to/lifecycle_authority.py::SymbolName
  chokepoint: path/to/lifecycle_authority.py::SymbolName @ YYYY-MM-DD
  receipt:    existence | effect | tests/test_something.py::test_name
  residual:   <one sentence: what this claim does not cover>
  verdict:    <one of the audit's seven>

Control:
  note:       <only where the shape needs one: e.g. owner split across two sites>
  owner:      path/to/control_authority.py::SymbolName
  chokepoint: path/to/control_authority.py::SymbolName @ YYYY-MM-DD
  receipt:    negative | decision | tests/test_something.py::test_name
  residual:   <one sentence: what this claim does not cover>
  verdict:    <one of the audit's seven>

Observability:
  owner:      path/to/observability_authority.py::SymbolName
  chokepoint: path/to/observability_authority.py::SymbolName @ YYYY-MM-DD
  receipt:    mutation | effect | tests/test_something.py::test_name
  residual:   <one sentence: what this claim does not cover>
  verdict:    <one of the audit's seven>
```

What the picture shows that the prose did not: `chokepoint` carries two values, an address and a
derived line; `receipt` carries three, a kind, a decision-or-effect claim and a destination node; and
a fact with no chokepoint still appears, with a verdict, rather than being dropped (§8.3).

### 4.4 The placement field: `sandbox_tier` is required, and `host` never means unsandboxed

Every entry carries one **entry-level** field, not a per-fact one, because a resource has one placement:

```text
sandbox_tier: container | host-sandboxed | host-trusted     # required; absence is invalid
```

The vocabulary is closed, and closing it is the point. `container` — arbitrary code executes in a disposable image, so the filesystem it sees is not the host's. `host-sandboxed` — the process runs on the host because it needs something only the host has (a GPU, a serial TTY, a live application's socket), but it is caged: on Linux by bubblewrap namespaces plus seccomp, on macOS by seatbelt, so that it sees the workspace and the named device and not `~/.ssh` or the vault. `host-trusted` — it runs on the host with no cage at all. Only the third tier shares the host's credentials, so an entry that records it has recorded a decision rather than an accident.

Two rules follow, both fail-closed. First: `host` is a placement, never a tier — an entry may not infer "unsandboxed" from it, because the caged and uncaged cases are exactly what the field exists to separate, and the caging work arrives *after* V3 (bubblewrap/seatbelt wrappers for host-placed resources). Second: the field is required on every entry, including containerised ones, where the correct value is `container`; an absent field is invalid and a value outside the three is invalid, for the same reason the KB's mode→permission table refuses to load when a mode is unmapped — a table with a hole is a table that grants.

What the field buys, stated as its own limit: it records which tier a resource *claims*. It cannot check that the cage exists — that is Envelope's `chokepoint` and Control's `receipt`, and a `host-sandboxed` entry with no bubblewrap/seatbelt chokepoint in its Envelope is a claim with nothing behind it. The field exists to make that gap visible instead of silent.

## 5. The chokepoint field, operationally

Inherited, audit §0.1: "No chokepoint ⇒ the claim is a WISH." The test for a chokepoint is not "does
it decide" but "can it refuse": if the code cannot say no at that site, it is a call site, not a
chokepoint.

TARGET: the author runs one operational test per field — name exactly one symbol, search the
repository for its definition sites, require exactly one. Zero sites or two sites means the fact is
CONTESTED or MISSING and the verdict must say so. The audit already found both: the Control fact has
a split owner (the port for host execution, the in-container executor for exec), and the Envelope
fact has a second, unmeasured owner for network/mounts/privileged (§6).

This is where an entry buys something today. Writing the split down as a split is already the work;
averaging it into one sentence is what the current documents do.

## 6. The receipt field

Inherited, audit §0.1: "No receipt ⇒ the claim is UNPROVEN." A receipt is the test or assertion that
goes red if the chokepoint is deleted.

Two inherited limits constrain what a receipt may claim:

- **A skip is not a pass** (§0.3, limit 1 — four tests in the audit's receipt batch skip because the
  sandbox has no `git` binary). A skipped test is not a receipt.
- **Mock-based suites prove decisions, not effects** (§0.3, limit 2). A green suite that patches the thing
  under test proves the decision layer only.

So the field carries a kind and a claim. Three kinds, and nothing more:

| Kind | What it is | Goes red when |
|---|---|---|
| existence | a test that fails when the symbol is removed | the symbol is deleted or renamed |
| mutation | someone actually deleted the line and observed the red — recorded, not assumed | the recorded observation is older than `last_verified`, or absent |
| negative | a test that asserts a refusal happens | the site stops refusing |

The second required value is whether the receipt proves a **decision** or an **effect**. A receipt
that names neither is DECISION-LAYER-ONLY at best and must be written as such (audit §0.2). Anything
else is not a receipt: the entry marks that fact UNPROVEN and carries on, and does not invent a
fourth kind to avoid the word.

A node id recorded in an entry is a locator, not the evidence. The audit records receipts as
`file:line` rather than the test's name "because the name drifts and the assertion does not" (§1),
and a node id drifts the same way. The evidence is the assertion; the locator only finds it. So the
entry's locator is re-resolved at `last_verified`, and a locator that no longer resolves is drift the
pin must catch (§4.2), not a missing receipt.

TARGET: mutation evidence has no home today. Nothing in the tree records that someone deleted the
line and watched the suite go red, and naming that home is a prerequisite for the `mutation` kind to
mean anything: until it exists, that kind is a label on a claim nobody can check.

## 7. The residual field

Mandatory. One sentence. It names a **coverage limit** — what the claim does not cover — not a
confidence disclaimer about the author. Inherited, audit §0.1: "A claim without a residual is a
softener."

- Good: "Resolves the symbol textually; a value injected through `getattr` at construction time is
  not covered, so a resource created that way is outside this claim."
- Bad: "This is believed correct and has been reviewed carefully."

The good sentence can be falsified by reading the resolver. The bad one cannot be falsified at all,
which is what makes it a softener rather than a residual.

## 8. The validator — this document's own chokepoint and receipt

Without a validator, everything above is a WISH by the audit's own definition. So the proposal has
to pass its own test.

### 8.1 Shape

- **One module owns parsing a manifest entry.** MEASURED: a single front-matter parser already
  exists — `tools/kb_schema.py::parse_front_matter`, one definition in the tree — with
  `tools/kb_schema.py::validate` as its checker. The manifest schema extends that module. A second
  parser is the defect this section exists to prevent.
- **One function decides validity.** TARGET: `validate` grows a manifest mode that returns errors
  rather than warnings, and requires the five field names of §4.1 and the five fact names as keys.
- **One test file exercises it.** TARGET: no path is chosen yet; that is the decision of whoever
  writes the validator, and this document names no path rather than naming a plausible one. One
  file, not one per rule.

### 8.2 Acceptance list

TARGET: the validator produces a red for each line below, and the test file carries one case per
line.

- [ ] front matter absent entirely
- [ ] `owner` absent
- [ ] `owner` symbol defined zero times
- [ ] `owner` symbol defined twice
- [ ] `chokepoint` absent
- [ ] `chokepoint` symbol that does not resolve
- [ ] `chokepoint` whose derived line has drifted from the recorded line
- [ ] `receipt` absent
- [ ] `receipt` naming a test node that does not exist
- [ ] `residual` empty, or one word
- [ ] `verdict` outside the audit's §0.2 vocabulary
- [ ] a fact carrying a `chokepoint` and no `receipt` — must yield UNPROVEN, not omission
- [ ] an entry that omits one of the five fact names
- [ ] `sandbox_tier` absent
- [ ] `sandbox_tier` outside `container` / `host-sandboxed` / `host-trusted`
- [ ] an entry that records `host` as if it were a tier, or infers the tier from placement instead of stating it

Every item is an assertion, not a review habit. That distinction is the whole difference between a
validator and a style guide.

### 8.3 What the validator cannot check

This is the residual of the scheme, and it is not small.

- It cannot tell whether the receipt actually proves the claim. It can see that a node exists and
  that the mutation was recorded; it cannot see whether the assertion tests the right thing.
- It cannot judge whether the residual is a real limit. A one-word residual is catchable; a
  plausible wrong one is not.
- It cannot detect a fact that was silently dropped from the entry — unless the five fact names are
  required keys, which is exactly why §4.1 and §8.1 put them in the shape rather than in this
  paragraph.

If the validator is never written, this document is a WISH by its own definitions. Saying that here
rather than in a footnote is the point of the label discipline in §0.

## 9. What this does not replace

| Document | Holds | Does not hold |
|---|---|---|
| `docs/threat-model-audit-2026-12-10.md` | the measurements, the seven verdicts, the per-claim receipts | the record shape; it is a snapshot, not a schema |
| `docs/DESIGN_RESOURCES.md` | the design, rulings R1–R9, the gap ledger (F-1..F-9, B-1..B-6), the order of work | a per-resource record |
| this document | the record shape and its validator | any measurement, any ruling, any gap |

A manifest entry must not restate the gap ledger. Duplication is how a declaration drifts from a
measurement: the entry gets edited, the ledger does not, and the difference is invisible until
someone reads both. The entry cites a gap by its ledger id and stops there.

## 10. Order of work, and what not to do

Do not generate manifest entries in bulk. Filling in every resource produces declarations and calls
them measurements — the failure `DESIGN_RESOURCES.md`'s order of work already names: built early, a
resource view "would display declarations and call them measurements".

The order is deliberate and short.

1. **One CONTESTED fact first.** A contested fact is the only place an entry buys anything today,
   because writing the split down is already the work. The audit left two: Control (split owner) and
   Envelope (second owner, unmeasured). Pick one, write one entry, run the validator against it.
2. **One ENFORCED fact second.** Not for coverage — to show the form survives a proven claim without
   a footnote, and to check that the receipt kinds can express a receipt that already exists rather
   than one being proposed.

TARGET: no entry for a fact that is already a WISH is written before those two. An entry for a WISH
records the wish; it does not shorten it.

## 11. Precedent worth copying

The model for a typed field is the audit's §7.2/§7.3. `ask` on a single numeric scale could not
express "never prompt": because `ask` is a rank rather than a rule, a workspace ceiling of
`ask` had to stand for two situations that behave differently — one that will prompt and one
that will be refused at the port (§7.2). The fix was not a better word but a struct: `level`,
`policy`, `source`, `capped_by`, `decided_at` (§7.3), one field per question.

The lesson applies directly. A field that conflates two questions cannot express one of its answers,
and no amount of prose repairs it. Therefore `verdict` and the receipt kind are enums drawn from the
existing vocabulary — the audit's §0.2 for verdicts, the three kinds in §6 for receipts — and never
free text. Free text would let an entry say "mostly enforced", which is the same defect as `ask`
with better adjectives.

## 12. Residual of this document

- It implements nothing and measures nothing. Every clause marked TARGET is a proposal.
- The derived-line mechanism (§4.2) has no implementation. No symbol resolver exists, so both the
  pin and the `path::symbol` syntax are proposals, not current practice.
- The required-key list is asserted, not enforced. `tools/kb_schema.py::validate` today requires
  nothing.
- The validator (§8) is not written. Until it is, this document is a WISH by its own definitions,
  and §8.3 is the residual of a scheme that does not yet exist.
- Mutation evidence has no home (§6), so the `mutation` receipt kind is not exercisable today:
  nothing records that someone deleted the line and watched it go red.
- The KB counts in §2.1 describe a tree that moves. They carry their measurement date for that
  reason and are not re-asserted elsewhere in this document.

## §13 — Appendix M1: the first worked entry (the file-tool path boundary)

*Appended after §12 deliberately: §12 is the residual of the document as specified, this is measurement added to it afterwards. Everything below is `MEASURED (author read)` on `eb56b158` unless a line says otherwise. Two facts here were read by me directly in `thoughtmachine/security.py` and `agent/core/tool_executor.py`; the rest are `MEASURED (symbol-scoped report)` and carry that label.*

**Resource.** The file tools' path boundary: whether a file operation can reach a path outside the workspace, or a path inside the vault, including through a symlink.

**The other three facts are absent, and that absence is the first finding about the format.** §4 requires five facts per entry with five required keys each; this entry carries two — Envelope (reach) and Control (enforcement) — and gives verdicts only for those. Read against the §8 acceptance list, this entry therefore FAILS, and it is worth knowing before anyone copies it: the list cannot be satisfied by one measurement sitting, by anyone. What each missing fact would need, written down so the next author does not re-derive it: **Existence** — the registry that enumerates the file tools, so that "every file tool" is a list rather than a phrase. **Lifecycle** — where the guard runs relative to `open()`/the write: before the descriptor exists, or after it. **Observability** — a test node that builds the escaping link and is watched go red; there is none today (§12), so this fact is exactly what §13's stated residual is about.

```text
Envelope:
  owner:      thoughtmachine/security.py::validate_path
  chokepoint: thoughtmachine/security.py::validate_path @ 2026-12-12
  receipt:    negative | an out-of-workspace or vault symlink target is refused with a named reason | no test node exists (§12: none was written)
  residual:   the derived line is absent because §4.2 has no resolver, and with no test node the refusal is read off the two stages rather than watched go red.
  verdict:    HELD
  sandbox_tier: host-trusted   # entry-level (§4.4): the file tools run in the host Python process, unjailed
```

```text
Control:
  note:       owner is split between the guard and its per-tool callers; the split is the finding.
  owner:      nobody — split between tools/base.py::ToolBase._validate_path and its per-tool callers
  chokepoint: agent/core/tool_executor.py::ToolExecutor._execute_single_tool @ 2026-12-12
  receipt:    negative | absent — nothing forces a tool body to reach the guard | no node, and a grep is not a receipt
  residual:   the absence of a call is not observable in behaviour, only in a grep, so this field cannot be receipted as it stands.
  verdict:    CONTESTED
```

**F1 — a symlink out of the workspace is refused.** `MEASURED (author read)`. `thoughtmachine/security.py::validate_path` is two-stage, and the stages disagree about symlinks by design. Stage one takes `os.path.abspath` (comment in the source: without following symlinks), so every lexical test sees the path the caller asked for: null-byte refusal, the workspace-relative traversal test (`".." in rel` or an absolute rel), the vault containment test, and the workspace deny-list match. Stage two then takes `os.path.realpath` and — gated on `canonical_abs != target_abs`, i.e. only when a symlink actually resolved — re-runs three tests against the resolved target: vault-via-symlink, workspace-escape-via-symlink, and the deny-list against the resolved relative path. Verdict: HELD. A link inside the workspace pointing at `/etc/passwd` or at `~/.thoughtmachine/…` passes stage one and is caught in stage two, raising `PathOutsideWorkspaceError` with the named reasons `outside_workspace_via_symlink`, `vault_blocked_via_symlink`, `workspace_blocked_path`.

**F1, residual (a coverage limit, not a defect).** Because stage two is gated on a symlink having resolved, a run with no symlink-shaped inputs exercises one tier of two and still reports green. Any test suite or red-team pass that never creates a link has, in the precise sense, not tested the boundary — it has tested the half that the lexical checks already covered.

**F2 — every file operation passes the boundary test before touching the filesystem.** `MEASURED (author read)` on the negative side. `agent/core/tool_executor.py::ToolExecutor._execute_single_tool` calls `tool_instance.execute()` with no path validation between dispatch and the tool body; the guard is reached only because tool bodies call `tools/base.py::ToolBase._validate_path` themselves. `MEASURED (symbol-scoped report)`: that call appears in the file, glob, search and git tool bodies, i.e. enforcement is per-tool and opt-in. Verdict: **CONTESTED** — this is the contested fact §10 asked for. The chokepoint exists and can refuse; nothing forces a tool to reach it. That is two definitions of the rule (the guard, and the convention to call it), which is the failure §5's exactly-one-definition test is written to catch, and it is the first genuine falsification of this spec's own premise rather than an illustration of it.

**F2, residual.** The negative receipt for a tool that forgot to call the guard does not exist and cannot be built from a call-site census: absence of a call is not observable in behaviour, only in a grep, and a grep is not a receipt. The honest disposition is `owner: nobody` until validation moves into the dispatcher, after which the per-tool calls become redundant or become assertions in their own right. This entry stays CONTESTED until that move is either made or explicitly ruled out.

**F2, and the tier that raises its stakes.** `sandbox_tier: host-trusted`. `MEASURED (author read)`: the file tools run inside the host Python process, so there is no namespace, seccomp profile or jail between a tool body and `~/.ssh`, the vault, or the rest of the host. That is why the contested fact above is not a style complaint: on a containerised resource an unguarded write lands in a disposable filesystem, while here `validate_path` is the only thing standing between a tool body and the host. When a host-placed resource does get a bubblewrap or seatbelt wrapper, its entry records `host-sandboxed` and the guard's burden narrows — the field exists so that narrowing is written down rather than assumed, and so that an entry which forgets it is red rather than comfortable.

**F3 — the same resource has two path regimes.** `MEASURED (symbol-scoped report)`; not re-read by me. `tools/read_file_confined_tool.py` refuses an absolute path lexically (`REASON_ABSOLUTE_PATH`) and refuses `..` before any resolution, while `tools/file_editor.py` and `tools/apply_edits.py` accept absolute paths and let `_validate_path` map them into the workspace namespace. Both are safe as measured; they are not the same rule, and a caller cannot tell which regime it is under from the outside. This is the §2.3 defect in miniature: two regimes, both defensible, no single answer to 'what does a path mean here'.

**What this appendix is for.** It fills the shape of §4.3 with real values once, so that the next entry is a copy with new facts rather than a design exercise, and so that the first thing the format meets is a CONTESTED fact instead of a comfortable one. It is not a substitute for the §8 validator, which still does not exist; until it does, this appendix is prose and can rot, and that is its stated residual.
