# Branch protection for `dev`

**Status: PROPOSED / not verifiable offline (2026-12-11).** Nothing in this file can be
checked from inside the repository: the ruleset `24214086` and its `bypass_actors` live in
the GitHub configuration, not in the tree, so every membership claim below is a
transcription of an earlier `gh api` reading rather than a fact this checkout can
establish. What would settle it: someone reads the live ruleset (and its bypass actors)
and records that reading's date here, at which point the status can be dropped.

Two different mechanisms carry the name in this file, and they are kept apart on
purpose:

* **What the script compares against.** `scripts/apply_branch_protection.sh`
  (`ENFORCED_CHECKS`, twelve names since 2026-12-24: the enforced contexts below,
  with both macOS contexts removed — **macOS jobs are NOT required PR checks**; they
  run on push to dev, nightly at 03:30 UTC, on workflow_dispatch, and on a PR labelled
  `run-macos`) is a **read-only
  verifier**:
  `--verify` reads the live ruleset and fails when the two disagree, and every write path
  (`--apply`, `--unprotect`) refuses, because the classic endpoint it used to target
  answers 404 on this repo and a ruleset rewrite is an operator action.
* **What actually blocks a merge.** A repository ruleset, `24214086`. Every membership
  claim in this file is measured against that ruleset — never derived from
  `ENFORCED_CHECKS`, never derived by subtracting from a count.

Dates, because these lists drift faster than the file: the ruleset readings are `gh api`
reads of 2026-11-19, 2026-11-21 and 2026-12-01; the workflow-side mapping (which job
reports which context, on which runner, under which trigger) was read off the tree at
`1c4dc622` — the value `git rev-parse origin/dev` returned, not a remembered sha — on
2026-11-23, and re-read off the tree at `648b16c5` on 2026-12-01. The ruleset itself
changed between the last two readings (see the note under the block below), so every
count quoted here carries the date it was measured. Re-run the instrument rather than
trusting the lists below.

## Enforced on `dev` today: 13 stored entries, 13 unique contexts

Classic protection 404s on this repo, so the only surface that answers this question is
the repository ruleset. The instrument — run it rather than trusting the list below:

```
gh api repos/:owner/:repo/rulesets/24214086 --jq '.rules[] |
  select(.type=="required_status_checks") |
  .parameters.required_status_checks[].context'
```

That returns **thirteen** entries for **thirteen** unique contexts (reading of
2026-12-01; the 2026-11-21 reading returned thirteen entries for twelve, see below). The
order below is the order the call returns, not an order anyone chose — as it happens the
current order *is* the ASCII sort of the names, which is a property of the last write to
the ruleset and not something this file may rely on.

**Verbatim, stored order, no duplicate** — the reading of 2026-12-01. Every name is
copied; nothing in the block was inferred from a count.

```
Contract gate (docs/CONTRACTS.md)
Install + check-only
Installer version-contract assertions
Linux - install/startup smoke (blocking)
Linux install + check-only + backend smoke
Mutation gate (contracts)
Ubuntu - full test suite
Unit tests - Python 3.11
Unit tests - Python 3.12
Unit tests - Python 3.13
Unit tests - Python 3.14
macOS launcher preflight (gating)
web-ui-frontend-suite
```

**What changed between the two readings, stated rather than counted.** The 2026-11-21
reading stored `Unit tests - Python 3.12` twice, adjacent to itself, and did not store
`Mutation gate (contracts)` — thirteen entries, twelve unique contexts, with one of the
thirteen contexts the ruleset requires today simply absent. The 2026-12-01 reading
stores thirteen entries and thirteen unique contexts: the duplicate is gone and
`Mutation gate (contracts)` is present. Nothing in the tree explains a ruleset edit, so
the honest statement is that the ruleset was rewritten between the two reads. The lesson
survives the fix: only the API reading is authoritative — the ruleset page de-duplicates
what the API repeats, so a count taken off the page and a count taken off the API
disagree the moment an entry is stored twice, and neither count is the membership.

There is no second, de-duplicated list to carry any more: the stored order above *is*
the sort order, so one list is both. The thirteen names are spelled exactly as
`scripts/apply_branch_protection.sh` spells them — the `ENFORCED_CHECKS` array opens at
`:108` and holds **twelve** entries: the enforced contexts above, with both macOS
names (`macOS - full test suite`, `macOS launcher preflight (gating)`) removed on
2026-12-24 — macOS is informational, not a required PR check — so `--verify` reports the
ruleset's still-stored macOS contexts as EXTRA until an operator deletes them. The six contexts that run but stop no merge sit in a **separate** array,
`PROPOSED_NOT_ENFORCED` at `:135-142`, so that a verifier cannot compare against them
by accident. The two macOS names still deliberately out sit in neither array (`:145-155`).

### Each enforced context, mapped to the one job that reports it

Thirteen of thirteen **matched**; **zero orphaned** — no stored context lacks a producer in
this tree, so no required check here is a name no job will ever report.

| check-run name (verbatim) | workflow | job id | runs-on |
| --- | --- | --- | --- |
| Contract gate (docs/CONTRACTS.md) | `contract-gate.yml:44` | contract-gate (`:43`) | ubuntu-latest (`:45`) |
| Install + check-only | `first_start_ci.yml:43` | first-start (`:42`) | ubuntu-latest (`:44`), container `debian:13` (`:45`) |
| Installer version-contract assertions | `python-version-matrix.yml:159` | installer-contract (`:158`) | ubuntu-latest (`:160`) |
| Linux install + check-only + backend smoke | `cross-platform-smoke.yml:44` | linux-install (`:43`) | ubuntu-latest (`:45`) |
| Mutation gate (contracts) | `contract-gate.yml:148` | mutation-gate (`:147`) | ubuntu-latest (`:149`) |
| Linux - install/startup smoke (blocking) | `platform-matrix.yml:113` | linux-install-smoke (`:112`) | ubuntu-latest (`:114`) |
| macOS launcher preflight (gating) | `cross-platform-smoke.yml:258` | macos-launcher (`:257`) | **macos-latest** (`:260`) |
| Ubuntu - full test suite | `platform-matrix.yml:68` | ubuntu-suite (`:67`) | ubuntu-latest (`:69`) |
| Unit tests - Python 3.11 | `python-version-matrix.yml:39` | unit-tests, `matrix.python-version` = 3.11 (`:44`) | ubuntu-latest (`:40`) |
| Unit tests - Python 3.12 | same job | unit-tests, 3.12 | ubuntu-latest |
| Unit tests - Python 3.13 | same job | unit-tests, 3.13 | ubuntu-latest |
| Unit tests - Python 3.14 | same job | unit-tests, 3.14 | ubuntu-latest |
| web-ui-frontend-suite | `platform-matrix.yml:501` | web-ui-frontend-suite (`:500`) | ubuntu-latest (`:502`) |

The four `Unit tests - Python 3.x` names are ONE job whose `name:` interpolates the
matrix, so adding or dropping a version in `python-version-matrix.yml` changes the
required set — and editing that matrix without editing the ruleset un-gates a version
silently. A duplicated row here is what a ruleset looks like when the same name is written
twice by hand (the 2026-11-21 reading had exactly that); it is never evidence of a
fifth version.

### Can each of them report on a PR?

Measured triggers, every workflow this table touches:

| workflow | `on:` | line |
| --- | --- | --- |
| `contract-gate.yml` | `pull_request: branches: [dev]` + `workflow_dispatch` | `:26-28` |
| `cross-platform-smoke.yml` | `push: branches [dev, master]` + `pull_request:` | `:29-31` |
| `first_start_ci.yml` | `push: branches [dev, master]` + `pull_request:` | `:33-35` |
| `platform-matrix.yml` | `push: branches [dev, master]` + `pull_request:` | `:49-51` |
| `python-version-matrix.yml` | `push: branches [dev, master]` + `pull_request:` | `:29-31` |

All thirteen required contexts therefore report on a pull request. One of them is
branch-filtered: `contract-gate.yml` runs only for PRs whose **base is `dev`** (plus
manual dispatch), so a PR opened against any other base leaves
`Contract gate (docs/CONTRACTS.md)` at "Expected" — which only matters for the merge
into `dev`, where it does run.

## Measured absence: the nine job names the ruleset does not require

The tree has 19 jobs producing 22 check-run names (`unit-tests` yields four), measured off
the tree at `648b16c5` on 2026-12-01. Thirteen are required, above; the other nine are
measured absent from the thirteen stored entries. The `note` column distinguishes
*proposed but not enforced* (named in `PROPOSED_NOT_ENFORCED`), *promoted — in
`ENFORCED_CHECKS` but not yet in the ruleset*, and *deliberately out* (in neither list).

| check-run name (verbatim) | workflow | job id | runs-on | note |
| --- | --- | --- | --- | --- |
| Linux - auth e2e (browser) | `platform-matrix.yml:180` | linux-e2e-auth (`:179`) | ubuntu-latest (`:181`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| web-ui-backend-suite | `platform-matrix.yml:442` | web-ui-backend-suite (`:441`) | ubuntu-latest (`:443`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| Windows - import smoke | `platform-matrix.yml:347` | windows-import-smoke (`:346`) | windows-latest (`:348`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| Windows - thin pytest slice | `platform-matrix.yml:383` | windows-thin-pytest (`:382`) | windows-latest (`:384`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| Windows Python 3.14 gate proof | `python-version-matrix.yml:235` | windows-python-314 (`:234`) | windows-latest (`:236`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| Windows venv + smoke script | `cross-platform-smoke.yml:124` | windows-smoke (`:123`) | windows-latest (`:125`) | in `PROPOSED_NOT_ENFORCED`, **not** enforced |
| macOS - full test suite | `platform-matrix-macos.yml:83` | macos-suite (`:82`) | macos-latest (`:84`) | **NOT required** since 2026-12-24 (removed from `ENFORCED_CHECKS`): informational — push to dev, nightly 03:30 UTC, workflow_dispatch, PR labelled `run-macos` |
| macOS - install/startup smoke | `platform-matrix-macos.yml:142` | macos-install-smoke (`:141`) | macos-latest (`:143`) | non-PR only (`if: github.event_name != 'pull_request'`), not required |
| macOS - Docker availability probe | — | — | — | **job removed 2026-12-24**: hosted macOS runners have no Docker daemon |

## The declared-versus-enforced gap, now by name

Six of the thirteen names `PROPOSED_NOT_ENFORCED` records are not in the ruleset:
`Linux - auth e2e (browser)`, `web-ui-backend-suite`, `Windows - import smoke`,
`Windows Python 3.14 gate proof`, `Windows - thin pytest slice`, and
`Windows venv + smoke script`. Every one of those is a check that runs, can go red, and
stops no merge.

`web-ui-frontend-suite` used to be the seventh. The question this file carried after the
second reading — *if `web-ui-frontend-suite` was among the declared-but-unenforced
names, six remain; that diff has not been re-measured* — is now closed by name: it was,
and it is enforced, and six remain. The measured consequence of it having been outside
the ruleset is already recorded: `327d931f` (#424) merged with that job **red** and `dev`
carried the failure until a human repaired it by hand (#426, `b8587e5`).

## macOS: no required context, informational only (2026-12-24)

**Policy as of 2026-12-24: macOS jobs are NOT required PR checks.** They run on push to
`dev`, on the nightly schedule at 03:30 UTC, on `workflow_dispatch`, and on a PR that
carries the `run-macos` label. The PR path runs only `macOS - full test suite`
(`macos-suite`, `platform-matrix-macos.yml`); `macOS - install/startup smoke`
(`macos-install-smoke`) is non-PR (`if: github.event_name != 'pull_request'`), and the
Docker availability probe (`macos-docker-probe`) was removed 2026-12-24 — hosted macOS
runners have no Docker daemon to probe, and it was the job that hung for 42m. Both macOS
contexts that ruleset 24214086 still stores (`macOS - full test suite` and `macOS
launcher preflight (gating)`, `cross-platform-smoke.yml:258`) were removed from
`ENFORCED_CHECKS` on 2026-12-24; deleting them from the ruleset is operator cleanup.

Why: hosted `macos-latest` runner starvation — jobs queue for tens of minutes and
macOS runs (#423/#424) sat **Queued** for over two hours. A run that never gets a
runner creates **no check-run at all**: `gh pr checks` counted 19 with `0 pending`
while the PR page said "All checks have passed". While a macOS context was required,
that starved queue stalled every merge; one macOS job hung 42m17s. Unrequired, a macOS
run that never reports is invisible to the merge gate, which is the intended state for
an informational platform.

What keeps the macOS names out is a recorded decision, not a reading of the workflow
text: `macOS - install/startup smoke` has as its subject a **named substrate gap** (Docker
Desktop + VirtioFS on the hosted macOS runner), not a test suite, and the job that named
that gap directly (`macos-docker-probe`) was deleted 2026-12-24. The remaining job is *not*
dormant: `platform-matrix-macos.yml:53-55` says so in its own header -- *"No job here is
advisory: a red macOS job fails this workflow's run. The three check names are absent from
REQUIRED_CHECKS, so that red does not block a merge -- but a green run now means the jobs
passed."* No job in any of the six workflows carries `continue-on-error`, so every job name
gates its own workflow run; the tree now produces 21 check-run names (18 jobs,
`macos-docker-probe` removed 2026-12-24), of which 12 are in `ENFORCED_CHECKS` and the
ruleset still stores 13 (two of them macOS).

## Two facts that live outside the tables

`platform-matrix-macos.yml:57` gives its workflow the name **Platform Matrix
(macOS)**. A required context is matched against the **job** name, never the workflow
name, and no job name in that file is a required context: since 2026-12-24 macOS is
informational only (push to `dev`, nightly 03:30 UTC, `workflow_dispatch`, PR labelled
`run-macos`), and none of its jobs is in `ENFORCED_CHECKS`.

Second, `strict_required_status_checks_policy` is **false** on ruleset 24214086 (reading
of 2026-12-01). A PR whose branch is behind `dev` is therefore not held at "BEHIND" as a
blocking state — the up-to-date requirement cannot stop a merge here. The old payload's
`strict: false` intended exactly this; the difference is that this is a field of the
stored ruleset rather than an intent in a script.

## What a required context is

GitHub matches a required status check by its **check-run name**: the bare job
`name:` (the bare job id when `name:` is absent), with `${{ matrix.x }}`
interpolated. The workflow-level `name:` is NOT part of it, so no two workflows
may reuse a job name, and renaming a job silently un-gates the branch.
`runs-on`, `container:` and step-level `if:` do not change the name; a matrix job
yields one check per combination.

Every name in the tables above matches that rule against a real job — including
`Install + check-only`, whose job runs inside `container: debian:13` on
`ubuntu-latest` (`first_start_ci.yml:44-45`) and whose context is still the bare job
name, and `Contract gate (docs/CONTRACTS.md)`, whose parenthetical is part of the job's
`name:` (`contract-gate.yml:44`), not a workflow prefix.

## How the names were measured

Every `X.yml:NN` citation in this file names `.github/workflows/<workflow>.yml`; the directory
is dropped because each of those basenames is unique in the tree, which is also why
`scripts/verify_doc_citations.py` can resolve them.

```
gh api repos/use-less-vars/ThoughtMachine/commits/<PR #401 head sha>/check-runs \
  --jq '.check_runs[].name'
```

That prints one bare name per reported check run. Two readings, each with its date and
the tree it was taken against:

* **Dated historical measurement** — 2026-11-18, tree `1c4dc622`: 21 distinct names on
  PR #401, and the tree holds 18 jobs producing 21 check-run names, because `unit-tests`
  expands over four matrix values.
* **Current reading** — 2026-12-01, tree `648b16c5`: 19 jobs producing 22 check-run
  names, corroborated by `gh api
  repos/use-less-vars/ThoughtMachine/commits/481a7dbc/check-runs --jq .total_count`
  returning `22`; the ruleset requires thirteen of them.

`gh pr checks <n>`
is **not** usable for this: it prints a grouped
`<workflow> / <job>` display form, and contexts derived from that display name
checks no job ever reports. Every name in this file is either read from that response
or read from the ruleset instrument at the top; nothing is derived from a display form.

## Keeping the list honest: `--verify-names FILE`

```
gh api repos/use-less-vars/ThoughtMachine/commits/<sha>/check-runs \
  --jq '.check_runs[].name' > /tmp/observed.txt
scripts/apply_branch_protection.sh --verify-names /tmp/observed.txt
```

Local only — no network, no `gh` call, nothing written to disk.
`FILE` is trimmed of surrounding whitespace; blank lines, `#` comments and
duplicate names (a job with several completed runs appears once per run) are
ignored. The diff runs in **both** directions because the two mean different
things:

* **required but absent** → the rule can never be satisfied: every PR sits at
  "Expected — waiting for status to be reported", and with
  `enforce_admins: true` only `--unprotect` gets past it. Exits **1**. Measured
  2026-12-01: this direction is empty — all thirteen stored contexts have a producer.
* **present but not enforced** → a check runs that the ruleset does not gate on.
  Informational: the nine names above are *meant* to appear here, and so is every
  newly added job. Exits **0**.

Exit 2 is a usage error (file missing or unreadable). This is the **offline** half of
the check; `--verify` (also the default, with no argument) is the **live** half, reading
the ruleset directly. Run both after any job rename, and after any change to
`ENFORCED_CHECKS` — a change there that the ruleset has not had applied is exactly the
mismatch `--verify` exists to report.

## Policy — measured on the ruleset, not built into a payload

There is no payload to read any more — the script writes nothing and the classic endpoint
this repo answers with is a 404. Everything below is a stored field of ruleset
**24214086**, reading of 2026-12-01.

* **Required status checks** — thirteen contexts; the block at the top of this file is
  the list.
* **`strict_required_status_checks_policy: false`** — no "branch must be up to date"
  churn on a long CI. A PR that is behind is not a PR that is blocked.
* **Enforcement** — `enforcement: active`, `target: branch`, and the only ref covered is
  `refs/heads/dev`. All thirteen entries report under `integration_id` 15368 (GitHub
  Actions).
* **`required_approving_review_count: 0`** — a PR is required, a second human is not.
  A PR author cannot approve their own PR, so `1` on a single-maintainer repo with no
  admin bypass deadlocks the repo.
* **Conversation resolution** — `required_review_thread_resolution: true`.
* **Reviews** — `dismiss_stale_reviews_on_push: false`, `require_code_owner_review:
  false`, `require_last_push_approval: false`.
* **History** — the `deletion` and `non_fast_forward` rules are both present: deleting
  `dev` and force-pushing to it are refused.
* **`allowed_merge_methods: [merge, squash, rebase]`** — all three.
* **Bypass is NOT closed.** `bypass_actors` holds
  `{actor_type: RepositoryRole, actor_id: 5, bypass_mode: always}`: repository admins
  can push to `dev` and can merge a PR with red required checks, always, with no
  override recorded. This is a **measured gap** between what earlier revisions of this
  file claimed (`enforce_admins: true`, "no admin bypass, which is the point") and what
  the host actually stores. Read the field, not the intent.

Historical note, still true of the classic API: old payloads carried `lock_branch: false`
and `allow_fork_syncing: false`, which were newer keys than the rest. On a host that does
not know them the PUT answers **422 Invalid request** rather than ignoring them; drop
those two lines from `build_payload` and retry. Nothing on this repo reaches that code
path any more.

## Verifying — and the write paths that refuse

`--verify` — the default mode, also what no arguments runs — is the live half: it reads
ruleset 24214086 and compares its required contexts to `ENFORCED_CHECKS` as a **set**, in
both directions, printing the count it measured.

```
scripts/apply_branch_protection.sh            # same as --verify
scripts/apply_branch_protection.sh --verify
gh api repos/:owner/:repo/rulesets/24214086 \
  --jq '.rules[] | select(.type=="required_status_checks") |
        .parameters.required_status_checks[].context'   # the raw reading it compares to
```

Exit codes, and what each one licenses you to conclude:

* **0** — the two sets are equal (2026-12-01: printed `13 required context(s)` then
  `PASS`). Since the 2026-12-02 promotion the script's list holds 14 and the ruleset
  still 13, so it prints `14 enforced context(s)` and exits **1**, naming
  `macOS - full test suite` as `MISSING` — the intended state until the operator PUT.
* **1** — they differ; the absent and the extra names are printed by name.
* **2** — usage error.
* **3** — a write path was asked for. `--apply` and `--unprotect` both refuse.
* **4** — a layer was unobservable (no `gh` on `PATH`, ruleset read failed or 404). The
  script names the layer rather than reporting a mismatch it did not measure. An empty
  response from a read is never treated as a pass.

Why `--apply` refuses instead of writing: the classic endpoint it used to target answers
**404** on this repo, so a PUT there would add a *parallel* protection rule that nothing
on the ruleset side knows about — a second, silently diverging gate. Rewriting a ruleset
is an operator action and this script does not implement it. The operator path, shown for
reference only:

```
gh api repos/:owner/:repo/rulesets/24214086 --jq .        # read before writing
# OPERATOR ONLY — not implemented by scripts/apply_branch_protection.sh
gh api --method PUT repos/:owner/:repo/rulesets/24214086 --input <body.json>
```

The old `--unprotect --apply` (`DELETE .../protection`) removed nothing that blocks a
merge today: that endpoint 404s, and the ruleset is what gates the branch. The emergency
hatch for a required check that cannot go green is an operator ruleset edit, not a script
flag.

## Corrections kept, so the next reader can tell a measurement from a derivation

1. An earlier revision listed 17 contexts and left `Contract gate (docs/CONTRACTS.md)`
   out on the grounds that its name had never been observed on a real PR — a derivation
   from `contract-gate.yml`. It has since been measured green on PR #401 in ~40 s, and it
   is in the ruleset. An unobserved required context parks `dev` at "Expected" forever,
   which is why the conservative call was made; the ruleset reading overrode it.
2. The previous revision's table carried a `gating` column that read **required** for
   every name in `REQUIRED_CHECKS`. That was a restatement of the script's intent
   dressed as enforcement, and it was wrong for six names — the six now kept in
   `PROPOSED_NOT_ENFORCED`, which is documentation, not a gate. The column is replaced by
   measured membership, one row per check-run name, with the job that produces it.
3. An even earlier revision reconstructed membership by subtracting from a count. It
   landed on the right eleven names, which is exactly why it is recorded here: a good
   guess and a transcript are indistinguishable in the output and only the transcript
   survives the next ruleset edit. Membership is now quoted, and both readings are stated side by side: 13 stored entries
   for 13 unique contexts on 2026-12-01, and 13 stored for 12 unique on 2026-11-21 — the
   earlier reading is where a required context (`Mutation gate (contracts)`) was missing
   from the list this file carried.

Unverifiable from here: per-name conclusions and trigger behaviour can only be
confirmed against live runs, and the 422 behaviour described above depends on
the API version the repo's host is running.
