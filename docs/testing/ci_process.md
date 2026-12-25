# CI and Branch Process

> **Branches push to origin before merge. Merge to `dev` only after CI is green on the pushed branch.**

This rule closes an enforcement gap: a branch can be merged locally without ever
being pushed, so CI never runs on it and the merge to `dev` lands unverified.
Pushing the branch first guarantees that the exact revision being merged has
already run and passed CI on origin.

## What runs on a PR

There are **six** workflows, all in `.github/workflows/`. Nineteen jobs between them
report twenty-two check-run names (`unit-tests` expands over four matrix values).
Thirteen of those names are required contexts in the repository ruleset; that list
lives in `docs/BRANCH_PROTECTION.md`, measured from the ruleset API, and it is the only
file to trust for membership.

Every workflow triggers on `pull_request` and on `push` limited to `dev` and `master`,
with one exception: `contract-gate.yml` runs only for PRs whose **base is `dev`**, plus
`workflow_dispatch`.

**Correction (measured 2026-12-05, at HEAD):** two things in the paragraph above. (a) "runs only for PRs whose **base is `dev`**, plus `workflow_dispatch`" is both self-cancelling ("only … plus") and an understatement of the exception: the measured `on:` block of `.github/workflows/contract-gate.yml` (`:30-33`) is `pull_request: branches: [dev]` plus `workflow_dispatch`, with **no `push:` trigger at all** — it is the exception in two ways, not one. The other five workflows do carry `push: branches: [dev, master]`. (b) Re-verified unchanged: **six** workflows in `.github/workflows/`, **nineteen** jobs between them (2+3+1+3+7+3 = 19), which is what `:12-13` claims.

| Workflow | Jobs | Notes |
| --- | --- | --- |
| `contract-gate.yml` | `contract-gate`, `mutation-gate` | both gating; reports `Contract gate (docs/CONTRACTS.md)` (`:44`) and `Mutation gate (contracts)` (`:148`); PRs into `dev` only, plus dispatch |
| `cross-platform-smoke.yml` | `linux-install`, `windows-smoke`, `macos-launcher` | all gating; `macos-launcher` is NOT a required context and runs on PRs only when the PR is labelled `run-macos` |
| `first_start_ci.yml` | `first-start` | gating |
| `platform-matrix.yml` | `ubuntu-suite`, `linux-install-smoke`, `linux-e2e-auth`, `windows-import-smoke`, `windows-thin-pytest`, `web-ui-backend-suite`, `web-ui-frontend-suite` | 7 jobs, all gating |
| `platform-matrix-macos.yml` | `macos-suite`, `macos-install-smoke` | both gating; neither is a required context (`macos-docker-probe` was removed 2026-12-24) |
| `python-version-matrix.yml` | `unit-tests` (Python 3.11–3.14), `installer-contract`, `windows-python-314` | all gating |

Both macOS jobs gate — the job-level `continue-on-error` was removed — and neither is a
required context, so a red macOS job fails `platform-matrix-macos.yml`'s run without
blocking a merge. **Policy as of 2026-12-24: macOS is NOT a required PR check.** The macOS
jobs run on push to `dev`, on the nightly schedule (03:30 UTC), on `workflow_dispatch`, and
on a PR carrying the `run-macos` label; the PR path runs only `macOS - full test suite`
(`macos-suite`), `macos-install-smoke` is non-PR only (`if: github.event_name !=
'pull_request'`), and the Docker availability probe was removed 2026-12-24. The same is true of the six names in
`scripts/apply_branch_protection.sh`'s `PROPOSED_NOT_ENFORCED` array: they run, they can
be red, and the ruleset does not gate on them (`docs/BRANCH_PROTECTION.md` lists them by
name).

So a PR on any branch is covered by the workflows above. A **push** to any branch other than
`dev` or `master` runs nothing at all — which is the reason for the push-then-merge
rule above: an unpushed branch has no CI result, and a locally-merged branch never
gets one. Each workflow also sets `concurrency: group: <workflow>-${{ github.ref }}`
with `cancel-in-progress: true`, so a new push supersedes the previous run on the
same ref.

## Which jobs can fail a merge

"Cannot fail a merge" below has two distinct meanings, and they are worth keeping
apart:

- **Advisory job**: `continue-on-error: true` in the workflow file. Its failure is
  recorded but does not fail the workflow run. **This has no instance in the tree** —
  `grep -rn 'continue-on-error' .github/workflows/` returns only comments, every macOS
  job that carried it has lost it, and no job here can go red while concluding green.
  The category stays defined only because older prose refers to it.
- **Required status check**: a repository ruleset (or classic branch protection). That
  configuration lives in GitHub's settings, not in the tree, so which checks are
  **required** cannot be read off the YAML — it is measured with `gh api` and recorded
  in `docs/BRANCH_PROTECTION.md`. What follows here is only what the YAML enforces.

Gating (a failure fails its own workflow run):

- `cross-platform-smoke.yml` — `linux-install`, `windows-smoke`, `macos-launcher`.
- `platform-matrix.yml` — `ubuntu-suite`, `linux-install-smoke`,
  `windows-import-smoke`, `windows-thin-pytest`, `web-ui-frontend-suite` (the
  Vitest suite in `web_ui/frontend`).
- `python-version-matrix.yml` — `unit-tests`, `installer-contract`,
  `windows-python-314`.
- `first_start_ci.yml` — `first-start`.
- `platform-matrix-macos.yml` — `macos-suite`, `macos-install-smoke`
  (gating since the job-level `continue-on-error` was removed; neither is in
  `REQUIRED_CHECKS`; informational on PRs, `run-macos` label re-enables).

There is no advisory job in the tree, so the list above is the complete set of gating
jobs. `web-ui-backend-suite` — formerly the one advisory job, because
`web_ui/backend/tests/` sits outside the main `testpaths` and is run as a separate suite
— now gates its workflow; what it does **not** do is gate a merge, since it is not one
of the thirteen required contexts.

## What each job proves, and what it does not

Test-count claims are guarded: every pytest job in `platform-matrix.yml` first runs
`scripts/ci_assert_collected.py --expected <N>`, which fails the job if the
collection count drops (an empty selection cannot pass silently). The
`python-version-matrix.yml` unit lane has no such floor.

- **`ubuntu-suite`** — the authoritative suite: the full test tree minus the
  `docker` and `e2e` markers. Proves the Docker-free, host-only test suite on Linux.
  Does not prove anything Docker-gated, and does not prove the installer or startup.
- **`linux-install-smoke`** — the only job that walks the whole path: real
  `install.sh`, real `start_thoughtmachine.sh` on free ports, then one live turn
  through the running backend. Proves clone → install → start → answer, on Linux
  only.
- **`linux-install`** (cross-platform-smoke) — real `install.sh`, the full
  `--check-only` preflight (checked non-vacuous by
  `scripts/assert_check_only_not_vacuous.sh --expect-docker`), then the backend is
  started and `/api/health` must return 200. Proves installer + preflight + a served
  health endpoint on Linux. Does not prove the frontend, the test suite, or any
  other platform — `install.sh` only has to exit 0.
- **`windows-smoke`** — runs `install_thoughtmachine.bat` under real `cmd.exe` up to
  the --- Node.js --- banner (deliberately killed there), then venv + imports +
  `scripts/smoke_windows.ps1`, which polls `/api/health`. Proves the batch file's
  Python section parses and executes and the backend boots on Windows. Does not
  prove the batch file completes, and runs no pytest.
- **`windows-import-smoke`** / **`windows-thin-pytest`** — import of
  `web_ui.backend.server` only, and a thin Docker-free slice of four test files.
  Neither is the suite.
- **`macos-launcher`** — gating, and the only macOS job that exercises the launch
  paths. Three assertions: the port check uses the `lsof` fallback and reports a
  real verdict; `--check-tools` marks `ss`
  critical and the launcher prints its Darwin skip marker; `--check-docker` reports
  a usable Docker or a named reason. Proves the launcher code paths. **Does not
  prove the application starts** — there is no uvicorn, no `/api/health`. That
  assertion is omitted deliberately (its preflight depends on venv/node/vault/locale
  state that cannot be proven deterministically), and the macOS Docker substrate
  (Docker Desktop + VirtioFS) is not asserted anywhere — `macos-docker-probe` was removed 2026-12-24.
- **`macos-suite`** — the same suite as `ubuntu-suite`, gating (no
  `continue-on-error`). It is not in `REQUIRED_CHECKS`, so it cannot block a merge.
  What changed is that it gates the run: it can no longer conclude green while red, and that was the mask.
  Policy (2026-12-24): informational on PRs — runs on push to `dev`, nightly 03:30 UTC,
  `workflow_dispatch`, and a PR labelled `run-macos`.
- **`macos-install-smoke`** — gating install/start attempts that bypass the
  launcher and call `uvicorn` directly. The installer failure path is still
  swallowed inside its step
  (`INSTALLER_EXIT=... (non-fatal: the next step rebuilds the venv if this left none)`),
  but that tolerance is paid for one step later: `Fallback - ensure a usable
  environment` re-tests `-x .venv/bin/python` and builds the venv when the
  installer left none, so the step ends with the artefact present or red. The
  health probe now asserts: `/api/health` must answer within 30 attempts at 2s
  intervals, otherwise the step exits non-zero, naming the port, the attempt
  count and the window and stating that the backend was launched but never
  reachable. `/api/health/containers` stays informational and says so in the log
  (Docker presence is not asserted on macOS since `macos-docker-probe` was removed 2026-12-24; asserting it here would
  report "Docker missing" as "macOS startup broken"). A green run here now means
  the environment existed and the backend answered `/api/health`; it does not
  prove the installer exited 0.
- **`unit-tests`** (python-version-matrix) — the Linux suite on Python 3.11, 3.12,
  3.13 and 3.14, `fail-fast: false` so every version reports.
- **`installer-contract`** — static assertions about the installers themselves:
  shell syntax, that `install_thoughtmachine.sh` probes 3.14 first and pins
  `Python.Python.3.14`, that the `.bat` treats 3.14 as a floor rather than a ceiling,
  and a CRLF guard on the batch files. Proves the version contract, not that the
  installers run.
- **`first-start`** — real install + full `--check-only` on a pristine
  `debian:13` container. Docker is absent by contract there
  (`--expect-no-docker`), so this proves the installer and preflight on a clean
  Debian with no Docker; it proves no Docker-usable path and does not start the app.

## Gaps worth naming

- macOS is gated by one job, and that job cannot see whether the app starts. A macOS
  start-up regression has no RED to land on.
- Windows has no test-suite coverage — an import check and four test files.
- The frontend suite used to run only advisory: `web-ui-frontend-suite`
  (`platform-matrix.yml`) runs `npm ci` and the Vitest suite and asserts a
  collected-test floor. **This gap is closed.** The job is now blocking (no
  `continue-on-error`), so a red frontend run fails the workflow, and it uploads
  vitest-report.json as an artifact on failure. Still open: whatever `install.sh`
  does with Node is unasserted beyond "the installer exited 0".
- Docker-marked and `e2e`-marked tests are excluded from every suite job except
  `linux-install-smoke`, which runs one of them on Linux only.

- **Python 3.15 is not on the matrix, and cannot be yet**: `fast-json-repair>=0.2.0` (pinned in
  `requirements.txt`) declares `Requires-Python >=3.11,<3.15`, so a 3.15 leg fails at `pip install`
  before any test runs. The allow-failure 3.15 experiment (#850) was closed for that reason on
  2026-12-25; the supported set stays 3.11–3.14. [PLAN] add the 3.15 leg when the dependency
  publishes 3.15 wheels for it — nothing in this repo blocks it.
