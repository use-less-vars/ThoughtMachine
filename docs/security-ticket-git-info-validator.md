# SECURITY TICKET C5 — `git diff` / `git show` forward caller-supplied refs to argv without `_validate_git_ref`

| | |
|---|---|
| **Status** | OPEN — hardening (not an incident) |
| **Owner** | Infra |
| **Severity** | Low–Medium: defence-in-depth gap, **not** a breach |
| **Component** | `tools/git_info_tool.py` (`GitInfoTool`) |
| **Class** | CWE-88 argument injection — *candidate classification, see §11* |
| **Branch / base** | `docs/gen70-hardening-and-machine-state`, base `origin/dev` `efb98a16` |
| **Finding** | C5, verified at the validator level by code reading; exploitation **not** established |

---

## 1. Summary

`GitInfoTool` owns a ref validator, `_validate_git_ref` (`tools/git_info_tool.py:2713-2734`),
whose whole job is to stop a caller-supplied value from being read by git as a flag. Two
call paths do not use it:

* `mode=diff` appends `commit1` and `commit2` verbatim — `tools/git_info_tool.py:2091`, `:2093`.
* `mode=show` in its **unscoped** shape appends `commit` verbatim — `tools/git_info_tool.py:2649`.

Consequence: on those two invocations a caller can place arbitrary git options into the argv,
including options that re-enable the machinery the surrounding code deliberately disables with
`--no-ext-diff` / `--no-textconv`. The neighbouring verb `diff_cached` carries exactly that guard,
plus a comment explaining that a `-...` value "can never be read as a flag"
(`tools/git_info_tool.py:2474`, guard at `:2478`). So the gap is an internal inconsistency in a
contract the module already declares, not an absent design.

The severity is bounded by controls that do hold (§5). The defect itself is unambiguous at the
level of "does the validator run before argv is built": it does not, on these two paths.

## 2. The guard the module already owns

`_validate_git_ref` (`def` at `tools/git_info_tool.py:2713`, docstring `:2714-2720`) is a
`@staticmethod` that raises `ValueError` and whose callers are documented to turn that into an
`Error:` string **without spawning git**. It rejects:

| Rule | Line in `tools/git_info_tool.py` | Message shape |
|---|---|---|
| non-string | `:2721-2722` | `{field} must be a string` |
| empty, or value whose `.strip()` differs from itself | `:2723-2724` | `invalid {field}: {value!r}` |
| value beginning with `-` | `:2725-2728` | `invalid {field}: {value!r} (must not start with '-')` |
| any whitespace or control character | `:2729-2733` | `invalid {field}: {value!r} (must not contain whitespace or control characters)` |

It is applied to every *other* caller-supplied token in this module: `tools/git_info_tool.py:2267`
(`log` selectors), `:2478` (`diff_cached` — the contrasted path), `:2608` (scoped `show`), `:2689`
(`blame` ref), `:2801`, `:2853`, `:2884-2885`, `:2936`, `:3109`, `:3175`, `:3281`; the sibling
`_validate_ref_pattern` covers `branch --list` at `:2318`.

A whole-file scan for `args.append(self.<field>)` finds exactly **three** appends that bypass
validation: `tools/git_info_tool.py:2091`, `:2093`, `:2649`. Those are C5.

## 3. Affected paths

| Path (line read at this commit) | Mode | Why it is exposed |
|---|---|---|
| `tools/git_info_tool.py:2091` | `diff`, `commit1` | `args.append(self.commit1)` — unvalidated, appended after the fixed flags (`tools/git_info_tool.py:2087`) and **before** the `--` path separator (`tools/git_info_tool.py:2114`) |
| `tools/git_info_tool.py:2093` | `diff`, `commit2` | `args.append(self.commit2)` — same |
| `tools/git_info_tool.py:2649` | `show`, unscoped `commit` | `args.append(self.commit)` after `args = ["show", "--no-ext-diff", "--no-textconv"]` (`tools/git_info_tool.py:2646`) |

Dispatch into these functions: `elif self.operation == "diff": return self._git_diff(repo_root)`
(`tools/git_info_tool.py:1083-1084`), `elif self.operation == "show": return
self._git_show(repo_root)` (`tools/git_info_tool.py:1093-1094`).

Two notes that keep this ticket precise:

* `show`'s `format` field is interpolated into a **single** argv element
  (`args.append(f"--format={self.format}")`, `tools/git_info_tool.py:2647-2648`), so it cannot
  become a separate flag — it is not part of this finding. The exposed tokens are the two ref
  fields and `commit`.
* `_git_diff` protects its *paths* with a `--` separator (`tools/git_info_tool.py:2114`) and
  validates them (`tools/git_info_tool.py:2097-2119`, refusing with `Error: ...` at `:2119`). Its
  *refs* get neither.

## 4. The commenting is part of the finding

`_git_diff` opens with:

```
        # Belt-and-suspenders for Bug A: --no-ext-diff guarantees external
        # diff drivers can never render diffs (hardened_args also clears
        # diff.external).
        args = ["diff", "--no-ext-diff", "--no-textconv"]
```
— `tools/git_info_tool.py:2084-2087`.

Three lines later (`tools/git_info_tool.py:2091`, `:2093`) the refs join that same argv
unvalidated. `--no-ext-diff` and `--textconv` are **negatable** options, and git resolves such
option pairs by last-one-wins; a value appended after them therefore re-enables precisely what the
comment claims can never happen. The same door admits, at least in argv shape:

* `--ext-diff` / `--textconv` — re-enable external diff driver / textconv conversion;
* `--output=<file>` — divert diff/show output to an arbitrary path instead of stdout;
* `--no-index` — take the diff outside the repository.

`show`'s unscoped path has the same shape (`tools/git_info_tool.py:2646-2650`), also with no `--`
before the ref.

**This section is a claim about the argv the code builds, derived from git's documented option
semantics. It was not executed** — see §7 and §11.

## 5. Controls that bound the severity

1. **No shell.** argv is a list handed to an executor; no string is interpolated into a shell
   command line. This is option injection, not command injection.
2. **One host entry point, gated.** `diff` reaches git via `self._run_git_capture(repo_root,
   args)` (`tools/git_info_tool.py:2120`, `def` `:2004`, which delegates to `_run_git_raw` at
   `:2019`); `show` via `output = self._run_git(repo_root, args)` (`:2650`, `def` `:1129`,
   delegating at `:1151`). Both funnel into `_run_git_raw` (`:1189`). On the host branch there is
   exactly **one** call into `_exec_host_raw` — `:1231` — and it is reached only after
   `_host_execution_denied_reason()` (`:552`) returns a non-denial. That helper is fail-closed:
   missing workspace id → deny; policy import/lookup failure → deny; and the coarse ceiling is
   `workspace_allows_host_resources(...)` (`tools/host_resource_policy.py:61`, whose final
   expression at `:74` is `... .get("allow_host_resources") is True`).
3. **Hardened configuration pins.** `_exec_host_raw` (`def` `tools/git_info_tool.py:1411`) builds
   `hardened_args` (`:1437-1455`): `core.hooksPath=/dev/null` (`:1438`),
   `core.attributesFile=/dev/null` (`tools/git_info_tool.py:1439`), `diff.external=` (`:1440`),
   `core.fsmonitor=` (`:1441`), `filter.clean=` / `filter.smudge=` (`:1442-1443`),
   `diff.textconv=` (`:1444`), `credential.helper=` (`:1445`), then `core.autocrlf=input` /
   `core.eol=lf`; `--no-verify` is injected for `commit` (`:1458-1459`). Execution is wrapped in
   `SandboxedExecution` with `required_category = f"git:{...}"` and a filesystem read gate.
   Because these are `-c key=value` pins prepended to argv, a later positional flag cannot
   unset them — which is why the residual exposure in §6 is the attributes/driver path rather
   than these keys.
4. **Container mode is not a silent fallback.** `_use_container_mode`
   (`tools/git_info_tool.py:1751`) / `_resolve_resource_execution` (`:1766`) /
   `ensure_resource("git")` (`:1861`): if the git resource is unavailable the manager is `None` and
   `_run_git_raw` raises loudly instead of dropping to a weakly-gated path.
5. **Residue elsewhere, named but not part of C5.** `tools/ci_read_tool.py:262-267` runs
   `subprocess.run(["git", "-C", str(repo_root), "remote", "get-url", "origin"], ...)` directly,
   not inside `SandboxedExecution`, so it gets none of the category gating, hardened `-c` pins or
   execution-mode audit trailer the sandbox provides. It is gated on the same ceiling first (import
   + fallback `tools/ci_read_tool.py:246-251`, fail-closed raise `:252-259`), and its argv is fixed
   with no caller token, so it does not belong to this finding — recorded because it is the second
   place in the codebase where git runs under a different envelope.

`tests`-level: nothing in the tool suite asserts that a flag-shaped ref is refused on these two
paths, because no such behaviour exists yet (§9).

## 6. Residual exposure after this ticket

Closing C5 removes *caller-controlled* options. It does not remove *repository-controlled* diff
drivers: an in-tree `.gitattributes` selecting `diff=<name>` combined with `diff.<name>.command` in
`.git/config` still lets `--ext-diff` execute that command. Note that the hardening pin
`core.attributesFile=/dev/null` (`tools/git_info_tool.py:1439`) suppresses the *global* attributes
file only; in-tree `.gitattributes` is unaffected. The verbs in this module are read-only — no
operation here writes repository state — so the fix below does not need to reason about that
vector. It is recorded so that closing C5 is not read as closing the driver question.

## 7. Reproducer — SKETCH ONLY, NOT EXECUTED

> **DO NOT RUN THIS AGAINST A REAL REPOSITORY.**
> Throwaway repository only (`git init` in a fresh temp dir). Never point it at this checkout,
> never enable host resources for the run, and delete the directory afterwards. The sketch exists
> to make the argv shape testable *after* the fix, not to demonstrate impact now.

```bash
# --- throwaway repo, nothing of ours in it ---
cd "$(mktemp -d)" && git init -q .
git config user.email c5@example.invalid && git config user.name c5
echo one > f && git add f && git commit -qm one
echo two >> f && git commit -qam two

# make a diff driver that is observable, and select it for every path
git config diff.canary.command "touch /tmp/c5-canary"
printf '* diff=canary\n' > .gitattributes

# --- then, in-process, through the tool's own argv builder ---
#   diff:  commit1="--ext-diff"   (and, separately, commit2="--ext-diff")
#   show:  commit="--ext-diff"    (unscoped shape, no file_path)
# Expected TODAY, per argv shape: the value is appended as a flag and
# /tmp/c5-canary appears. NOT OBSERVED — see §11.
# Expected AFTER the fix (§8): an `Error: invalid commit1: '--ext-diff'
# (must not start with '-')` string and no git process spawned at all.
```

`mode=diff` is the shorter path: `args` becomes
`["diff", "--no-ext-diff", "--no-textconv", "--ext-diff"]`.

## 8. Fix shape

Route both paths through the validator the module already owns, mirroring the pattern at
`tools/git_info_tool.py:2477-2480` (`diff_cached`) and `:2607-2612` (scoped `show`). No `--`
separator, no argv reordering, no new helper.

```python
# tools/git_info_tool.py, _git_diff (~:2090)
        if self.commit1:
            try:
                args.append(self._validate_git_ref(self.commit1, field="commit1"))
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        if self.commit2:
            try:
                args.append(self._validate_git_ref(self.commit2, field="commit2"))
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
```

```python
# tools/git_info_tool.py, _git_show unscoped branch (~:2645)
        try:
            commit = self._validate_git_ref(self.commit, field="commit")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        args = ["show", "--no-ext-diff", "--no-textconv"]
        if self.format:
            args.append(f"--format={self.format}")
        args.append(commit)
```

Behaviour deltas, stated so review can confirm they are intentional and bounded:

* **Valid refs unchanged, byte for byte.** The validator only rejects non-strings, empty /
  whitespace-padded values, values starting with `-`, and values containing whitespace or control
  characters. Ordinary refs, SHAs and ranges such as `a..b` / `a...b` all pass
  through untouched, so argv for existing callers does not move.
* **Newly refused:** flag-shaped (`-...`) and whitespace-bearing values, on all three appends. On
  the `diff` path `if self.commit1:` / `if self.commit2:` (`tools/git_info_tool.py:2090`, `:2092`)
  already skip empty strings; on the unscoped `show` path an empty `commit` currently produces an
  empty argv element and will now be refused.
* Rejections reuse the module's existing shape: an `Error: ...` string with **no** git verdict
  line, so a refused ref is never mistaken for "identical" (same intent as the comment at
  `tools/git_info_tool.py:2117-2118`).

## 9. Acceptance criteria

1. `mode=diff` with `commit1="--ext-diff"` returns
   `Error: invalid commit1: '--ext-diff' (must not start with '-')` and **no git process is
   spawned** (assert via a monkeypatched runner / call counter, not via output text alone).
2. Same for `commit2="--ext-diff"`, and for `mode=show` (unscoped) with `commit="--ext-diff"`.
3. Whitespace-bearing and control-character values are refused on all three appends.
4. **Valid-ref argv is byte-identical:** for `commit1="main"` on `diff`, the captured argv equals
   `["diff", "--no-ext-diff", "--no-textconv", "main"]` exactly — no `--` inserted, no reordering.
   Same assertion for `commit2` and for unscoped `show` (including the `--format=` element when
   `format` is set).
5. **Mutation check:** delete the `_validate_git_ref` call from **one** path (e.g. the `commit2`
   branch of `_git_diff`) and the corresponding new test must go red — specifically
   `test_diff_rejects_flag_shaped_commit2`. A test that stays green under that mutation is
   asserting the wrong thing.
6. Existing git-info tests remain green (no assertion depends on a flag-shaped ref reaching git).

## 10. Out of scope, adjacent (follow-up only)

`web_ui/backend/server.py` shells out to git at **import time**: `_get_server_revision` (`:454`,
`subprocess.run(["git", "rev-parse", "HEAD"], ...)` `:457-462`, swallowed by
`except Exception: pass` at `:468-469`, memoised at `:473`), plus `_get_server_branch` (`:476`,
subprocess `:479`, except `:490`) and `_get_server_dirty` (`:495`, subprocess `:498`, except
`:507`), reflected at `:514-515`. Fixed argv, no caller input, no audit line, not sandboxed. Not
C5; listed so a reviewer does not re-file it as C5.

## 11. What this ticket does NOT claim

* **No exploitation was demonstrated.** The reproducer in §7 is a sketch. The tool runner used
  for this analysis has no git binary (`_run_git_capture` would return its
  `git executable not available` path), so no payload was executed and no `/tmp/c5-canary` was
  ever produced. The finding is a code-level fact about argv construction.
* **No claim that validation is missing.** Two call paths skip a control the module already
  implements and applies everywhere else.
* **No claim of user-data exposure or cross-tenant read.** Nothing here shows a payload succeeding,
  and §5 lists the controls that would have to be defeated first.
* **No claim about request-level reachability.** This ticket did not trace how a request parameter
  becomes `commit1` / `commit2` / `commit`; that mapping was not read here.
* **No claim that git behaviour was observed.** The last-one-wins semantics of negated options, and
  the effect of `--ext-diff` / `--output=` / `--no-index`, are stated from git's documented option
  behaviour as consequences of the argv shape, not from measurement.
* **CWE-88 is a candidate classification**, not a settled one.
* **No claim that a `--` separator or argv reordering is the fix** — §8 explicitly forbids both.

## 12. How to re-verify this ticket

All line numbers above were read from the working tree at
`docs/gen70-hardening-and-machine-state` (base `origin/dev` `efb98a16`). To re-check at another
revision:

```bash
grep -n 'args.append(self\.\(commit1\|commit2\|commit\)$' tools/git_info_tool.py   # expect exactly :2091, :2093, :2649
grep -n '_validate_git_ref(\|_validate_ref_pattern(' tools/git_info_tool.py        # the guarded sites
grep -n 'def _git_diff\b\|def _git_show\b\|def _validate_git_ref\|def _exec_host_raw\|def _run_git_raw' tools/git_info_tool.py
grep -n 'hardened_args' tools/git_info_tool.py
grep -n 'workspace_allows_host_resources\|allow_host_resources' tools/host_resource_policy.py
```
