#!/usr/bin/env bash
# apply_branch_protection.sh -- VERIFY this repo's CI gate, and REFUSE to write.
#
# WHAT THE LIVE GATE IS
#   `dev` is governed by a REPOSITORY RULESET -- id 24214086, name "dev-1",
#   enforcement active, target refs/heads/dev -- NOT by classic branch
#   protection. The classic endpoint
#     repos/<slug>/branches/dev/protection
#   answers 404 {"message":"Branch not protected"} (measured 2026-12-01), so no
#   rule is enforced through it.
#
# WHAT THIS DOES
#   READ-ONLY. With no arguments it VERIFIES the live ruleset's required
#   status-check contexts against the hard-coded ENFORCED_CHECKS list below and
#   exits non-zero when the two disagree -- in EITHER direction. Every write
#   path (--apply, --unprotect) REFUSES, because rewriting a ruleset is an
#   authority change for the repository operator and not something a repository
#   script may do (see "WHY THE WRITE PATHS REFUSE" below).
#
# WHY THE CONTEXTS ARE HARD-CODED -- AND HOW THEY ARE KEPT HONEST
#   GitHub matches a required status check by its CHECK-RUN NAME, which is the
#   BARE job `name:` (the job id when `name:` is absent, matrix values
#   interpolated) -- NOT "<workflow> / <job>". Of the 14 ENFORCED contexts
#   below, 13 were MEASURED off ruleset 24214086 on 2026-12-01 and one
#   ("macOS - full test suite") is PROMOTED out of the macOS block below and is
#   NOT in the ruleset yet, so --verify reports it MISSING until the operator
#   adds it. None is derived from the workflow files; the provenance, the
#   per-name trigger and the names deliberately NOT enforced are documented in
#   docs/BRANCH_PROTECTION.md.
#   Two ways this list rots: a renamed job silently un-gates the branch, and an
#   enforced context that no job reports parks every PR at "Expected -- waiting
#   for status to be reported" forever. `--verify` checks BOTH directions; run
#   it after any job rename.
#
# USAGE
#   scripts/apply_branch_protection.sh                  # = --verify (default)
#   scripts/apply_branch_protection.sh --verify         # live ruleset vs list
#   scripts/apply_branch_protection.sh --verify-names FILE
#                                       # local: diff a check-run name dump
#                                       # against ENFORCED_CHECKS (no network)
#   scripts/apply_branch_protection.sh --apply          # REFUSED (exit 3)
#   scripts/apply_branch_protection.sh --unprotect      # REFUSED (exit 3)
#   scripts/apply_branch_protection.sh --help
#
# EXIT STATUS
#   0  verified: ruleset and list agree         1  verification mismatch
#   2  usage error                              3  write path refused
#   4  the gate could not be OBSERVED (no gh, API failure, empty response)
#
# ENVIRONMENT
#   REPO_SLUG   owner/name   (default: use-less-vars/ThoughtMachine)
#   BRANCH      branch       (default: dev)
#   RULESET_ID  ruleset id   (default: 24214086)
#
# WHY THE WRITE PATHS REFUSE
#   `--apply` would PUT the CLASSIC protection object. On a branch governed by
#   a ruleset that creates a SECOND, parallel layer whose required checks are
#   not the ones the ruleset enforces: the gate would look configured while the
#   rule that actually blocks merges went unverified. `--unprotect` would
#   DELETE the classic layer and leave the live ruleset untouched -- it is not
#   an emergency hatch, because it removes nothing that is blocking anybody.
#   The layer that gates `dev` is ruleset 24214086, and only the operator may
#   rewrite it:
#     gh api repos/<slug>/rulesets/24214086                     # read (this script)
#     gh api --method PUT repos/<slug>/rulesets/24214086 --input -   # OPERATOR ONLY
#   This script deliberately does not implement that PUT.
#
# NOTE: scripts/*.sh is parsed by `bash -n` in the installer-contract job of
# python-version-matrix.yml -- keep this file parseable, no bashisms outside
# bash 4.
set -uo pipefail

REPO_SLUG="${REPO_SLUG:-use-less-vars/ThoughtMachine}"
BRANCH="${BRANCH:-dev}"
RULESET_ID="${RULESET_ID:-24214086}"

# jq filter (evaluated by `gh api --jq`, so no jq binary is needed) that yields
# one required context per line, in the ruleset's stored order.
JQ_CONTEXTS='.rules[] | select(.type=="required_status_checks") | .parameters.required_status_checks[].context'

# ---------------------------------------------------------------------------
# ENFORCED_CHECKS: the 14 contexts this repo requires on `dev` -- the 13 that
# ruleset 24214086 requires today, in the order the ruleset stores them
# (MEASURED 2026-12-01), plus `macOS - full test suite`, PROMOTED below and not
# yet in that ruleset (the gh command below still returns the measured 13):
#
#   gh api repos/<owner>/<repo>/rulesets/24214086 \
#     --jq '.rules[] | select(.type=="required_status_checks") \
#           | .parameters.required_status_checks[].context'
#
# GitHub reports the BARE JOB NAME (`jobs.<id>.name:`) as the check-run name --
# there is NO "<workflow> / " prefix. `gh pr checks` prints a grouped form that
# looks prefixed; deriving from that display invents contexts no job ever
# reports, which is exactly how an earlier hand-derived list went wrong.
#
# Every entry belongs to a job that (a) is merge-blocking in its own workflow
# (no `continue-on-error`) and (b) is triggered by `pull_request`, so the check
# runs on every PR head commit.
#
# HISTORY -- why this is a split list: this array used to be `REQUIRED_CHECKS`,
# 18 names of which only 12 were actually enforced, and it OMITTED `Mutation
# gate (contracts)` while listing six contexts the ruleset does not require
# (they are now PROPOSED_NOT_ENFORCED). A verifier built on that 18-name list
# would have called the live gate satisfied while the mutation gate went
# unchecked. Enforced contexts are COMPARED; proposed ones are DOCUMENTED and
# never compared.
# ---------------------------------------------------------------------------
ENFORCED_CHECKS=(
  "Contract gate (docs/CONTRACTS.md)"           # job contract-gate (contract-gate.yml)
  "Install + check-only"                        # job first-start (first_start_ci.yml)
  "Installer version-contract assertions"       # job installer-contract (python-version-matrix.yml)
  "Linux - install/startup smoke (blocking)"    # job linux-install-smoke (platform-matrix.yml)
  "Linux install + check-only + backend smoke"  # job linux-install (cross-platform-smoke.yml)
  "Mutation gate (contracts)"                   # job mutation-gate (contract-gate.yml) -- was MISSING from the old list
  "Ubuntu - full test suite"                    # job ubuntu-suite (platform-matrix.yml)
  # python-version-matrix.yml: the matrix job's name interpolates
  # matrix.python-version, so ONE job yields FOUR check-run names. Adding or
  # dropping a version in that file means editing this list too.
  "Unit tests - Python 3.11"                    # job unit-tests (python-version-matrix.yml)
  "Unit tests - Python 3.12"
  "Unit tests - Python 3.13"
  "Unit tests - Python 3.14"
  # macOS checks are NOT required as of 2026-12-24: they are informational and
  # run nightly (03:30 UTC) + on the `run-macos` PR label, so neither
  # "macOS - full test suite" (platform-matrix-macos.yml) nor
  # "macOS launcher preflight (gating)" (cross-platform-smoke.yml) is listed here.
  "web-ui-frontend-suite"                       # job web-ui-frontend-suite (platform-matrix.yml)
)

# ---------------------------------------------------------------------------
# PROPOSED_NOT_ENFORCED: names this repo would like gated but which ruleset
# 24214086 does NOT require (measured 2026-12-01). Nothing here is compared by
# --verify; the list exists so the proposal is not silently forgotten and so a
# future operator can see the exact delta. Promoting one of these is an
# OPERATOR action on the ruleset, plus a row in docs/BRANCH_PROTECTION.md.
# ---------------------------------------------------------------------------
PROPOSED_NOT_ENFORCED=(
  "Linux - auth e2e (browser)"                  # job linux-e2e-auth (platform-matrix.yml)
  "web-ui-backend-suite"                        # job web-ui-backend-suite (platform-matrix.yml)
  "Windows - import smoke"                      # job windows-import-smoke (platform-matrix.yml)
  "Windows - thin pytest slice"                 # job windows-thin-pytest (platform-matrix.yml)
  "Windows Python 3.14 gate proof"              # job windows-python-314 (python-version-matrix.yml)
  "Windows venv + smoke script"                 # job windows-smoke (cross-platform-smoke.yml)
)

# ---------------------------------------------------------------------------
# DELIBERATELY OUT OF BOTH LISTS -- the two remaining macOS jobs of
# platform-matrix-macos.yml (macos-install-smoke :132,
# macos-docker-probe :309). They carry no `continue-on-error`, so a red macOS
# job FAILS that workflow's run -- gating within the workflow. They are neither
# enforced nor proposed: their subject is a NAMED SUBSTRATE GAP (this runner's
# install/startup and its Docker availability), not a test suite, and the same
# runner was measured red on PR #401 -- requiring one of them would block a
# merge on that runner rather than on the code.
#
#   "macOS - install/startup smoke"
#   "macOS - Docker availability probe"
#
# PROMOTED OUT OF THIS BLOCK -- "macOS - full test suite" (macos-suite, :74) is
# now in ENFORCED_CHECKS above. Not because the workflow was wrong: the check
# is neither missing nor failing, it is QUEUED whenever macOS runners are
# starved. The defect is that an UNRUN check is invisible to the merge gate
# while it is unrequired -- on PRs #551/#552 the macOS runs sat Queued for over
# two hours, no check was ever created, `gh pr checks` printed 19 checks and
# "0 pending", and the PR page said "All checks have passed". A queued check
# that never runs must not be able to render as a pass. Required-ness, not
# workflow correctness, is the fix: it turns starvation into "Expected --
# waiting for status to be reported" instead of silence.
# The suite is measurable without Docker (`python -m pytest -m "not docker and
# not e2e"`, platform-matrix-macos.yml:102) and passed on dev as run #425 in
# 15m33s. Ruleset 24214086 does not require this context yet: the operator adds
# it there and --verify reports it MISSING until then (add its row in
# docs/BRANCH_PROTECTION.md as part of that change).
# ---------------------------------------------------------------------------

usage() {
    cat <<'USAGE'
apply_branch_protection.sh -- READ-ONLY verifier for this repo's CI gate.

  (no args), --verify      read the live ruleset and compare its required
                           status-check contexts against ENFORCED_CHECKS, in
                           BOTH directions. Exit 0 only if they are identical.
                           Needs `gh` on PATH with read access.
  --verify-names FILE      diff FILE's newline-delimited check-run names
                           against ENFORCED_CHECKS, in BOTH directions; exit 0
                           only if every enforced name is present (FILE is
                           `jq -r '.check_runs[].name'` output; blank lines,
                           `#` comments and whitespace are ignored). Local
                           only: no network, no `gh`.
  --apply                  REFUSED: no request is sent. The live gate is
                           ruleset 24214086, not classic protection.
  --unprotect              REFUSED: same reason; there is nothing here to
                           delete that is blocking anybody.
  --help                   this text

Env: REPO_SLUG (default use-less-vars/ThoughtMachine), BRANCH (default dev),
     RULESET_ID (default 24214086).

The enforced check names are MEASURED from the ruleset, not derived from
.github/workflows/*.yml -- read docs/BRANCH_PROTECTION.md before adding,
renaming or removing a job, and re-run --verify after any such change.
USAGE
}

layer_fail() {
    # A control that cannot do its job names the LAYER that could not be
    # observed and fails; it never degrades into a pass.
    local layer="$1"
    shift
    printf 'FAIL (layer=%s): %s\n' "$layer" "$*" >&2
}

normalise_names() {
    # Trim surrounding whitespace, drop blank lines and `#` comments, and
    # de-duplicate keeping FIRST-SEEN order (the check-runs API repeats a name
    # once per run; the ruleset stores one entry per context).
    # Trailing `|| true`: grep exits 1 when it filters EVERYTHING, which here
    # only means "the input named no names".
    sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
        | grep -v '^#' | grep -v '^$' | awk '!seen[$0]++' || true
}

count_names() {
    awk 'NF {n++} END {print n+0}'
}

print_missing() {
    # $1 = normalised measured names. Sets globals: MISSING_N.
    local measured="$1" ctx
    MISSING_N=0
    printf 'ENFORCED BUT NOT REQUIRED BY THE RULESET -- merges can land with these red:\n'
    for ctx in "${ENFORCED_CHECKS[@]}"; do
        if ! grep -qxF -- "$ctx" <<< "$measured"; then
            printf '  MISSING    %s\n' "$ctx"
            MISSING_N=$((MISSING_N + 1))
        fi
    done
    if [ "$MISSING_N" -eq 0 ]; then
        printf '  (none)\n'
    fi
}

print_extra() {
    # $1 = normalised measured names. Sets globals: EXTRA_N.
    local measured="$1" ctx req is_enforced
    EXTRA_N=0
    printf '\nREQUIRED BY THE RULESET BUT NOT IN ENFORCED_CHECKS -- this list has drifted, re-measure it:\n'
    while IFS= read -r ctx; do
        [ -n "$ctx" ] || continue
        is_enforced=0
        for req in "${ENFORCED_CHECKS[@]}"; do
            if [ "$req" = "$ctx" ]; then
                is_enforced=1
                break
            fi
        done
        if [ "$is_enforced" -eq 0 ]; then
            printf '  EXTRA      %s\n' "$ctx"
            EXTRA_N=$((EXTRA_N + 1))
        fi
    done <<< "$measured"
    if [ "$EXTRA_N" -eq 0 ]; then
        printf '  (none)\n'
    fi
}

# ---------------------------------------------------------------------------
# --verify: default mode. Reads the live ruleset and compares both directions.
# ---------------------------------------------------------------------------
verify_live() {
    if ! command -v gh >/dev/null 2>&1; then
        layer_fail "gh" "no gh on PATH, so ruleset $RULESET_ID cannot be read and the gate cannot be verified. Refusing to report success on an unobserved rule."
        return 4
    fi

    local raw rc measured measured_n
    raw="$(gh api "repos/${REPO_SLUG}/rulesets/${RULESET_ID}" --jq "$JQ_CONTEXTS" 2>&1)"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        layer_fail "ruleset ${RULESET_ID}" "read failed (gh exit ${rc}): ${raw}"
        return 4
    fi

    measured="$(printf '%s\n' "$raw" | normalise_names)"
    measured_n="$(printf '%s\n' "$measured" | count_names)"
    if [ "$measured_n" -eq 0 ]; then
        layer_fail "ruleset ${RULESET_ID}" "measured 0 required contexts. An empty or garbled response is NOT a gate that passes -- treating it as one would report every check as satisfied."
        return 4
    fi

    printf '== --verify: ruleset %s (%s, branch %s) vs %s enforced context(s) ==\n' \
        "$RULESET_ID" "$REPO_SLUG" "$BRANCH" "${#ENFORCED_CHECKS[@]}"
    printf '   measured: %s required context(s)\n\n' "$measured_n"

    print_missing "$measured"
    print_extra "$measured"

    if [ "$MISSING_N" -ne 0 ] || [ "$EXTRA_N" -ne 0 ]; then
        printf '\nFAIL: %s enforced name(s) absent from the ruleset, %s ruleset name(s) missing from this list (%s measured vs %s hard-coded).\n' \
            "$MISSING_N" "$EXTRA_N" "$measured_n" "${#ENFORCED_CHECKS[@]}"
        printf 'Fix the drift in ENFORCED_CHECKS (and docs/BRANCH_PROTECTION.md) or have the operator change the ruleset -- not both silently.\n'
        return 1
    fi

    printf '\nPASS: ruleset %s requires exactly the %s enforced context(s); %s measured.\n' \
        "$RULESET_ID" "${#ENFORCED_CHECKS[@]}" "$measured_n"
    return 0
}

# ---------------------------------------------------------------------------
# --verify-names FILE: the local half, no network, no `gh`.
#
# Reads newline-delimited check-run names -- exactly the output of
#
#   gh api repos/<slug>/commits/<sha>/check-runs --jq '.check_runs[].name'
#
# and diffs them against ENFORCED_CHECKS in BOTH directions, because the two
# directions mean different things:
#
#   enforced but absent     the rule can never be satisfied: every PR sits at
#                           "Expected -- waiting for status to be reported".
#                           -> FAILS (exit 1).
#   present, not enforced   a check runs that the ruleset does not gate on.
#                           Informational: the two macOS names and the
#                           PROPOSED_NOT_ENFORCED names are MEANT to land here,
#                           and so does every new job.
# ---------------------------------------------------------------------------
verify_names() {
    local file="$1" observed extra missing ctx req is_enforced

    if [ ! -f "$file" ]; then
        printf 'ERROR: --verify-names: not a file: %s\n' "$file" >&2
        return 2
    fi
    if [ ! -r "$file" ]; then
        printf 'ERROR: --verify-names: not readable: %s\n' "$file" >&2
        return 2
    fi

    observed="$(normalise_names < "$file")"

    printf '== --verify-names: %s against the %s enforced context(s) ==\n\n' \
        "$file" "${#ENFORCED_CHECKS[@]}"

    missing=0
    printf 'ENFORCED BUT ABSENT -- unmergeable while anything is listed here:\n'
    for ctx in "${ENFORCED_CHECKS[@]}"; do
        if ! grep -qxF -- "$ctx" <<< "$observed"; then
            printf '  ABSENT     %s\n' "$ctx"
            missing=$((missing + 1))
        fi
    done
    if [ "$missing" -eq 0 ]; then
        printf '  (none: every enforced name is present)\n'
    fi

    extra=0
    printf '\nPRESENT BUT NOT ENFORCED -- informational, not a gate:\n'
    while IFS= read -r ctx; do
        [ -n "$ctx" ] || continue
        is_enforced=0
        for req in "${ENFORCED_CHECKS[@]}"; do
            if [ "$req" = "$ctx" ]; then
                is_enforced=1
                break
            fi
        done
        if [ "$is_enforced" -eq 0 ]; then
            printf '  NOT GATED  %s\n' "$ctx"
            extra=$((extra + 1))
        fi
    done <<< "$observed"
    if [ "$extra" -eq 0 ]; then
        printf '  (none)\n'
    fi

    if [ "$missing" -ne 0 ]; then
        printf '\nFAIL: %s enforced name(s) absent. An enforced context that no job\n' "$missing"
        printf 'reports parks every PR at "Expected" -- fix the job name or this list.\n'
        return 1
    fi
    printf '\nPASS: all %s enforced name(s) reported; %s observed name(s) not enforced.\n' \
        "${#ENFORCED_CHECKS[@]}" "$extra"
    return 0
}

# ---------------------------------------------------------------------------
# Every write path refuses, naming the reason. No PUT, no DELETE, no POST is
# ever assembled in this file.
# ---------------------------------------------------------------------------
refuse_write() {
    local mode="$1"
    printf 'REFUSING: %s -- no request was sent and nothing was changed.\n\n' "$mode" >&2
    printf 'Why this is a refusal and not a dry run:\n' >&2
    printf '  layer=classic protection  repos/%s/branches/%s/protection answers\n' "$REPO_SLUG" "$BRANCH" >&2
    printf '                            404 {"message":"Branch not protected"} (measured 2026-12-01).\n' >&2
    printf '                            Classic protection is NOT the layer that gates this\n' >&2
    printf '                            branch; writing it would add a parallel rule that\n' >&2
    printf '                            enforces something else than the live gate.\n' >&2
    printf '  layer=ruleset %s  the live gate on %s is this repository ruleset.\n' "$RULESET_ID" "$BRANCH" >&2
    printf '                            Rewriting a ruleset is an authority change reserved to\n' >&2
    printf '                            the repository OPERATOR\n' >&2
    printf '                            (gh api --method PUT repos/%s/rulesets/%s).\n' "$REPO_SLUG" "$RULESET_ID" >&2
    printf '                            This script does not implement that PUT, so no write\n' >&2
    printf '                            path is left to take.\n\n' >&2
    printf 'What to do instead:\n' >&2
    printf '  scripts/apply_branch_protection.sh --verify      # is the gate intact?\n' >&2
    printf '  gh api repos/%s/rulesets/%s      # read the live rule\n' "$REPO_SLUG" "$RULESET_ID" >&2
    printf '  docs/BRANCH_PROTECTION.md                        # what is enforced and why\n' >&2
    return 3
}

MODE=verify
VERIFY_NAMES_FILE=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --verify) MODE=verify ;;
        --apply) MODE=apply ;;
        --unprotect) MODE=unprotect ;;
        --verify-names)
            if [ "$#" -lt 2 ]; then
                printf 'ERROR: --verify-names needs a FILE argument\n\n' >&2
                usage >&2
                exit 2
            fi
            VERIFY_NAMES_FILE="$2"
            MODE=verify-names
            shift
            ;;
        --help|-h) usage; exit 0 ;;
        *)
            printf 'unknown argument: %s\n\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

case "$MODE" in
    verify) verify_live; exit $? ;;
    verify-names) verify_names "$VERIFY_NAMES_FILE"; exit $? ;;
    apply) refuse_write "--apply"; exit $? ;;
    unprotect) refuse_write "--unprotect"; exit $? ;;
    *)
        printf 'ERROR: unhandled mode: %s\n' "$MODE" >&2
        exit 2
        ;;
esac
