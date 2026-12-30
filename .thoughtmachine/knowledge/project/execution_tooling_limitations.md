---
tier: 2
title: Execution tooling limitations ledger
owner: infra
last_verified: 2026-12-16
verified_against: [scripts/kb_size_baseline.json, tools/docker_code_runner.py, tools/git_write_tool.py, tools/knowledge_base.py, infra/container_manager.py, agent/config/defaults.py, resources/default_dockerfile.txt, .gitignore]
expires_when: never
---

[MEASURED] This ledger records nineteen limits of the execution tooling that each
cost real work, one line of what was measured and one of the fix. All line numbers
in this file are as of bd1b6e6a unless an entry names its own. Expiry (front matter
may hold only a date or `never`): the file expires when
`resources/default_dockerfile.txt` sets `TMPDIR` (item 1), the code-runner timeout
path drains its output (item 2), and worktrees are registered with host-relative
paths so both namespaces resolve them (item 8).

## 1. /var/tmp is not writable inside code execution

[MEASURED] `infra/container_manager.py:2372-2378` mounts two tmpfs mounts and no
others: `/tmp` (options from `agent/config/defaults.py:235`,
`EXEC_TMPFS_OPTIONS = "rw,noexec,nosuid,size=512m"`) and `/home/agent`
(`rw,exec,size=256M`). No repository code sets `TMPDIR`. `/var/tmp` therefore lives
on the read-only container rootfs: `mkdir` under it fails `EROFS`, which surfaces as
a vitest `ENOENT`. Workaround that works today: `TMPDIR=/tmp`. The same limitation
is already recorded at `docs/gen80-engineer-report.md:92`.

[PLAN] Set `TMPDIR=/tmp` in the shipped default Dockerfile
`resources/default_dockerfile.txt` (18 lines; today it carries only
`ENV HOME=/home/agent` at :13), so the fix does not depend on every caller
remembering it.

## 2. The code-runner timeout path drops the output

[MEASURED] `infra/container_manager.py:3012-3018`: on timeout the container is
killed and dropped (`:3012-3017`) BEFORE its output is drained, and only then is
`TimeoutError` raised; `tools/docker_code_runner.py:529-537` turns that into
`exit_code=-2`, `timed_out=True`, `stdout=""`. The interrupt path already does the
right thing: `_drain_partial_output` (`:2866-2906`) and `_interrupted_payload`
(`:2908-2940`). The ~280s per-call ceiling is NOT in this repository (no occurrence
of 280; `DockerCodeRunner.timeout` defaults to 30 at
`tools/docker_code_runner.py:141-144`) - it is a host/harness ceiling.

[PLAN] Drain the timeout path exactly the way the interrupt path already drains, so
a timed-out run still returns the output it produced. Practical consequence: run
verification as ONE command per invocation, because a kill loses the evidence of
earlier steps.

## 3. git_write has no cherry_pick, by design

[MEASURED] `tools/git_write_tool.py:196-197` documents the deliberate omission:
"Deliberately NOT exposed on the WRITE surface (design §C, §E6): fetch, reset,
clean, config, cherry-pick, rebase, and any ref/branch deletion". The operation
enum is 14 ops at `:211-219` and the dispatch at `:523-548`; the file is 1744
lines.

[PLAN] Either replay a commit as blob reconstruction through the existing
read/write surface, or add one narrow `cherry_pick` operation - this is an
operator decision, not a housekeeping one.

## 4. Lane isolation (the convention this file exists to enforce)

[MEASURED] One `/workspace` checkout shares one `.git`, and three lanes were told
to "work from the main checkout". Measured consequence: `/workspace` sat on branch
`fix/worker-panel-surface-truth` at f4ab2169 with 7 files uncommitted, and that
shared tree is what left PR #705 red (a partial commit of 2 of 9 files was built
against the old code). The workspace KB also anchors to the MAIN checkout by
design, so KB appends from any lane land in `/workspace/.thoughtmachine/knowledge`
- that is expected, not a lane violation.

[PLAN] The main checkout stays on `dev` and read-only; one git worktree per lane
(`.worktrees/<lane>` with its own branch). `git_write worktree_add` without
`branch=` leaves a DETACHED HEAD (measured: `.worktrees/dev-diag` detached at
f3ccde6f), so always create the branch first and pass `branch=`.

## 5. No visual output channel for a worker

[MEASURED] A worker's code runner returns text: the `DockerCodeRunner` envelope
is `success`/`exit_code`/`stdout`/`stderr`/`command`/`duration`/`timed_out`
(`tools/docker_code_runner.py:84-94`), and there is no field in it for a frame.
A tool result cannot carry one either - `ToolResultBlock.content` is a `str`
with no image part (`agent/core/ir.py:80-90`). A renderer does exist:
`VisualTool` (`tools/visual_tool.py:276`) screenshots one workspace file to a
PNG under `artifacts/visual/` (`:84`) and returns it BY REFERENCE - path, byte
size, MIME type - disclosing that "image delivery to the model awaits the
IR/provider prerequisite (ToolResultBlock image parts plus adapter support)"
(`:16-19`, `:96-101`). Images reach the model on ONE path only, a user message
(`agent/core/agent.py:1767`) carrying an operator-pasted screenshot
(`web_ui/backend/image_ingest.py:7`); no tool result path attaches one. So a
worker cannot see what it rendered, and "does this look right" is an operator
judgment.

[PLAN] This is a known ceiling, not a sprint item - no fix is proposed here. A
worker cannot self-verify appearance, so every UI task must end with an
operator look.

## 6. `git_read log` with `file_path` and no `commit` returns empty

[MEASURED] `git_read` `log` given `file_path` and NO `commit` returns an EMPTY
result instead of erroring; the same call with `commit=HEAD` returns the log
correctly. Observed live in this project's agent sessions; the exact tool path
that produces the empty result was not traced, so no line number is claimed
here.

[PLAN] Pick one behaviour at `log` dispatch: treat a missing `commit` as `HEAD`,
or refuse with a message naming the missing `commit` argument.

## 7. Backend selection reads mutable instance state

[MEASURED] `GitReadTool._host_commit_hook_dirs` assigns
`self._resolved_workspace_path = workspace_root` (`tools/git_info_tool.py:1383`)
as the side effect of a getter-ish helper. On a tool that has a resolved
workspace id this flips `_use_container_mode()` (`:1751`, which reads that
attribute at `:1762`) from False to True MID-OPERATION: a host-mode `commit`
runs its `add`/`commit` on the host sandbox while a later `git status` probe in
the same operation dispatches to the container backend and raises
`DockerException` in unit tests with no docker daemon. Generalised class:
backend selection derived from mutable instance state that unrelated helpers
can write.

[PLAN] A predicate like `_use_container_mode()` must be decided ONCE per
operation - either stop that assignment and pass the root explicitly, or
snapshot the backend choice at dispatch entry so no mid-operation mutation can
reroute a later subprocess.

## 8. Worktree paths do not resolve across the container/host mount split

[MEASURED] `/workspace` inside the container is a bind mount of the host
checkout `~/PycharmProjects/ThoughtMachine-dev`, and both namespaces share one
`.git`. A worktree created by the container-side `git_write worktree_add` is
therefore registered in `.git/worktrees/<lane>/gitdir` with the CONTAINER path
(`/workspace/.worktrees/<lane>`), which the host cannot resolve: the host's
`git worktree list` prints live trees as `prunable`. Measured consequence:
`git worktree prune` run on the host removed the admin entry for
`.worktrees/gates-lane` while its directory and branch ref survived, and
`git -C .worktrees/gates-lane` now fails with "not a git repository" (dangling;
`.worktrees/kb-lane` is dangling the same way). Inventory at 2026-12-16: 30
worktree entries - 12 under `.worktrees/`, 19 under `wt/`, plus two host-only
trees (`~/tm-rb`, `~/PycharmProjects/ThoughtMachine-addendum`); the bare repo is
`~/PycharmProjects/ThoughtMachine`.

[PLAN] Register worktrees with host-relative paths so both namespaces resolve:
`git config worktree.useRelativePaths true` (git >= 2.48) pinned in the
workspace bootstrap, or create the worktree from the host. A prune tool must
refuse any entry that fails to resolve while its basename exists under a known
alternate mount: unresolvable is not dead.

[PLAN] `git_write worktree_remove` must refuse a worktree that holds ignored-but-present
files unless `force` names them, and the refusal must return the ignored inventory.
Measured 2026-12-18 on `.worktrees/a1-kb-baseline-fold`: the tree was git-clean, yet 328
files under its gitignored `.thoughtmachine/` (working_docs/ticket-*.md and friends) would
have been deleted by a removal and no git-level check reports them. Once implemented, the
tear-down order is: refuse and list the inventory, then let the caller re-issue with
`force` naming the paths it accepts losing.

## 9. Under squash merges, ancestry is not evidence: compare content

[MEASURED] Every PR lands on `dev` as one squashed commit (`#704`-`#709` are
single commits, not merges), so `git branch --merged dev` is not a cleanup list.
Measured 2026-12-16: it named 3 of ~30 local branches
(`fix/provider-read-timeout`, `feat/worker-hierarchy-panel`,
`docs/brief-sysprompt-amendments`) and omitted branches whose work had already
been squashed into `dev`. The sound test is content:
`git diff <branch> dev -- <paths that branch touched>` empty means
content-merged.

[PLAN] Cleanup compares content, never ancestry, and deletes a branch only when
that diff is empty AND its worktree is clean. An unclean worktree is never
auto-removed: `wt/provider-timeout` is content-merged yet holds 4 modified
tracked files (+106/-4) that exist in no commit - an operator ruling, not a
script decision.

## 10. KB writes land in the primary checkout from any working directory

[MEASURED] `KnowledgeBaseTool` resolves the workspace root to the PRIMARY
checkout, so an append issued while a lane worktree is the working directory is
written to `/workspace/.thoughtmachine/knowledge/...` and appears in NO lane
diff - it sits uncommitted in the primary checkout, where a commit made from the
lane cannot see it.

[PLAN] KB writes are primary-checkout-only, and they ride in the commit of the
worktree that has them in its tree: copy the entry into the lane checkout and
commit it there deliberately (this is how the two friction entries written on
2026-12-16 reached the commit that carries items 8 and 9).

## 11. Three smaller notes carried from this session

[MEASURED] The worker sandbox shell is `/bin/sh -> dash`: `ls -l /bin/sh` prints
`lrwxrwxrwx 1 root root 4 Feb  4  2025 /bin/sh -> dash` and
`readlink -f /bin/sh` prints `/usr/bin/dash`. Bash-only syntax is therefore not
available in worker shell commands; every command must be POSIX sh.

[MEASURED] The `measure_text` layout primitive was not found: a repo-wide
`grep -rn "def measure_text" .` over the checkout at 2026-12-16 returns 0
matches, and the bare string `measure_text` matches no file in the tree. The
nearest real primitive is `render_addendum_block(session) -> str`
(`agent/core/llm_client.py:137`), which takes a session and returns the
addendum's entry texts joined into one prompt block (or `''` when there are
none); its size is measured only as `"block_chars": _count(rendered_block)`
(`web_ui/backend/addendum_routes.py:678`), a character count of that string.

[PLAN] When the token ceiling forces a finish, nothing has checkpointed the
in-flight design: the fix is an automatic WorkingDocument write at the cap
(logged, not built).

## 12. `kb_audit --ratchet-record` rewrote every ceiling from its own checkout

[MEASURED] A `--ratchet-record` run issued from a LINKED WORKTREE silently
LOWERED the ceilings of unrelated, already-recorded KB files, because the record
path rewrites every entry from the on-disk bytes of whichever checkout it runs
in. Observed twice: `project/DISPATCH/README.md` 934 -> 925,
`project/MAIN_ONBOARDING.md` 16993 -> 16984, `project/ORIENTATION.md`
6839 -> 6821, `project/roadmap.md` 42200 -> 42184.

[MEASURED] The same path REFUSED to bless a NEW KB file when git was unavailable
(`TrackedPathsError`, fail-closed): tracked-ness cannot be decided inside the
container.

[MEASURED] Fixed with this entry: `--ratchet-record` is now NARROW - it only ADDS
entries for files with no ceiling yet (size from disk) and HOLDS every existing
ceiling (`kb_audit: HELD <path> at <ceiling> bytes ...`), exiting non-zero when
anything was held. Lowering is deliberate via `--ratchet-down <path>`; an
explicit change up or down is `--ratchet-bless <path>` (or `--ratchet-force`).
The tracked/local split for newly added paths DEFERS to the host
(`kb_audit: DEFERRED the tracked/local split ...` on stderr, ceilings land in
the tracked half), with `tests/test_kb_baseline_tracked_guard.py` as the
authoritative host-side check.

[PLAN] The friction ledger carries the same finding as
`kb_ratchet_record_not_narrow`.

## 13. A baseline write from a linked worktree still stamped unmeasured ceilings

[MEASURED] Even with the narrow record, `scripts/kb_size_baseline.json` is ONE file
shared by every checkout: a `--ratchet-record`, `--ratchet-down`, `--ratchet-bless`
or `--split-baseline` run from a LINKED worktree writes ceilings the primary never
measured, and nothing afterwards says which of the two copies is real.

[MEASURED] Fixed in this commit: `refuse_linked_worktree_write(path, action)` in
`scripts/kb_audit.py` is the FIRST statement of `write_baseline`, `lower_baseline`
and `split_baseline`. Detection reads the filesystem only (a linked worktree's
`.git` is a FILE holding `gitdir: <primary>/.git/worktrees/<name>`; a primary
checkout's `.git` is a DIRECTORY; no `.git` at all is not a refusal), so it holds
where no git binary exists. The refusal is fail-closed: `EXIT_INCOMPLETE`,
`kb_audit: REFUSED ... NOTHING was written` on stderr naming the PRIMARY checkout to
re-run from, fired before either half or a `.tmp` is touched. The anchor is the
baseline's OWNER root (`<repo>/scripts/`), not the cwd, so `--baseline
<primary>/scripts/kb_size_baseline.json` from a lane still writes the primary's file;
reads (`--json`, a plain audit) still work in a lane. Pinned by
`tests/test_kb_audit_worktree_write_guard.py` (10 tests).

## 14. Two closed points: no test owed, no action owed

[MEASURED] The gate-1 / gate-4 container-namespace question is CLOSED: both gates are
container-safe by construction (gate 1 keeps git porcelain-v1 RELATIVE paths; gate
4's branchless `worktree_add` refusal compares no paths), so a container-namespace
test for them would be vacuous -- the real same-shape holes were the two
worktree-list comparisons, fixed in the gate-2 alias follow-up.

[MEASURED] The four `DECLARED_KB_OVERAGE` exemptions in
`tests/test_kb_size_ratchet.py` (`bugs_and_fixes`, `PRIORITIES`,
`development_guides`, `operator_observations`) stand until 2027-03-31 and
`friction.jsonl` has no absolute cap: a standing exemption, no action pending an
operator ruling.

[MEASURED] Follow-up to item 13 (2026-12-16): inside the container the PRIMARY checkout's `/workspace/.git` is a 0-byte regular FILE, not a `gitdir:` pointer and not a directory (measured: `ls -ld` shows `-rw-rw-r-- ... /workspace/.git`, `head -c 200` prints nothing), while `.worktrees/<name>/.git` is a real 82-byte `gitdir: /home/jojo/PycharmProjects/ThoughtMachine/.git/worktrees/<name>`.
[INFERRED] Because `linked_worktree_of` requires a `gitdir:` line, the empty stub is NOT classified as a linked worktree, so the refusal guard leaves container-side /workspace baseline writes ALLOWED and refuses only real `/workspace/.worktrees/*` lanes — the earlier "REFUSED - . is a LINKED WORKTREE" line seen from /workspace came from a RELATIVE baseline path invoked with cwd in a lane, not from the primary.

## 15. Blank `script` shadowed `command` (FIXED in #737); `workdir=` was never a field (REFUTED)

[MEASURED] The blank-script half is FIXED in `8634637c` (PR #737, "a blank script no
longer shadows command; neither runnable -> refuse"): `DockerCodeRunner._script_is_present`
(`tools/docker_code_runner.py:225-231`) treats `None`, `''` and whitespace-only as ABSENT,
so a blank `script` no longer shadows `command` (the dispatch at
`tools/docker_code_runner.py:386-393` takes `command` unless `_script_is_present()`), and
the after-validator `validate_command_or_script` (`tools/docker_code_runner.py:205-223`)
REFUSES when neither field is non-blank: "Either 'command' or 'script' must be provided
with a non-blank value: both are missing or blank, so there is nothing to run." Measured on
this checkout: `DockerCodeRunner(script='  ')` raises that ValueError, and
`DockerCodeRunner(script='   ', command='echo hi')` validates with
`_script_is_present() == False`.

[REFUTED] The other half - "`DockerCodeRunner` ignores `workdir=`" - as written. There is
no `workdir` field to ignore: `ToolBase` is `ConfigDict(extra="forbid")` (`tools/base.py:46`)
and `DockerCodeRunner(workdir='/tmp', script='echo hi')` raises `extra_forbidden` on
`('workdir',)`. The real field is `working_dir` (`tools/docker_code_runner.py:150`), and it
is honoured end to end: the runner normalises it into a `workdir` (`:346-371` - default
`/workspace`, refusing `..` traversal and absolute paths outside `/workspace`), passes
`workdir=workdir` to `manager.exec(...)` (`:480-485`), which forwards it in `exec_kwargs`
(`infra/container_manager.py:2687-2691`) and splats that into
`container.exec_run(**exec_kwargs)` (`:2723`). "Ran in the PRIMARY checkout" is what a call
that never set `working_dir` looks like: `workdir=` is refused outright at validation
(`ToolBase` `extra="forbid"`, `tools/base.py:46`), and an unset `working_dir` gets the
default `/workspace` (`tools/docker_code_runner.py:346`).

[PLAN] Nothing is open on this item. Callers pass `working_dir=` (not `workdir=`) plus a
non-blank script or command, and a combination the runner cannot honour now fails loudly
instead of running a no-op. Line numbers are as of `c6c5b4a0`.

## 16. `git_read check_ignore` reports the .gitignore verdict (LANDED in #738)

[MEASURED] The requested operation LANDED in `4b34a0d2` (PR #738, "feat(git_read):
check_ignore operation - which .gitignore rule ignores PATH (or re-includes it)"):
`git_read operation="check_ignore"` takes `path=` and reports the matching rule plus one
verdict line. The read surface is therefore now 20 operations
(`tools/git_info_tool.py:638-642`: status, diff, diff_cached, log, branch, branch_list,
show, remote, blame, config, rev_parse, show_ref, for_each_ref, ls_tree, cat_file,
merge_base, stash_list, reflog, show_file, check_ignore), with its own
`_GIT_OPERATION_FIELDS` entry `"check_ignore": frozenset({"path"})` (`:108`), so any other
argument is refused rather than dropped. The argv is fixed and built at `:3410`:
`args = ["check-ignore", "-v", "--no-index", "--", rel]` - verbatim
`git check-ignore -v --no-index -- <path>`, no caller-supplied flags; dispatch at
`:1149-1150` into `_git_check_ignore` (`:3380`), which answers "verdict: not ignored (no
matching rule)" on exit 1 (`:3412-3415`) and refuses to report a verdict when git exits 0
without a verbose rule line (`:3422-3429`).

[MEASURED] The earlier warning - "nothing may cite `check_ignore` as available until the
implementing change lands" - is superseded: `check_ignore` IS available as of `4b34a0d2`,
so a lane may cite it and read the ignore verdict before a write instead of inferring it
afterwards from a staged-path list.

[INFERRED] The gap this entry recorded is closed. What remains is the general caution from
the old `[INFERRED]` paragraph: `git add` over a path list holding ignored entries still
stages the rest and reports success for the command, so the verdict now has to be READ
before the write - nothing in `git add` itself names the dropped files. Line numbers are as
of `c6c5b4a0`.

## 17. The KB domain lookup normalises on one side only (KB tool)

[MEASURED] Every `KnowledgeBaseTool` mode lowercases its `domain` argument
(`domain_name = self.domain.lower().replace(" ", "_")`, at
`tools/knowledge_base.py:1148` create, `:1339` read, `:1452` summary,
`:1589` append, `:1751` archive, `:1870` update) while `kb_schema.discover`
(`tools/kb_schema.py:355`) keys keep the REAL on-disk name (the key is
`relative.as_posix()[:-3]`, `:380`) and `kb_schema.resolve`
(`tools/kb_schema.py:387`) is case-sensitive (`if key in kb`, `:400`) - so
every KB file whose basename carried capitals (e.g. `project/LOG.md`) was
unreachable under ANY spelling of itself.

[MEASURED] The fix LANDED on dev as squash merge `f2f0438a` (PR #735; branch
`a1/kb-domain-case-insensitive`, tip `2ff694ba` before the merge): a module-level
`_kb_match_domain_key_ci(kb, name)` (`tools/knowledge_base.py:393`, docstring
`:394-409`, `key.casefold()` at `:415`) is retried only when the exact resolve
returns None, returns the REAL key, and returns None when two keys differ only in
case (`exact` matches at `:419`, ambiguity at `:422-423`; never guesses); the
workspace branch of `_resolve_domain_path` (`:871-886`, retry at `:878-880`)
then returns the real relative path (`:883`). The global-scope branch
(`:807-855`) is STILL case-sensitive: `system_path` is built as
`kb_root / "system" / f"{domain_name}.md"` (`:809`), `user_path` likewise
(`:842`), and both are probed with `.exists()` only (`:845-850`), with no
case-insensitive retry - while every mode lowercases the name first (`:757`,
and the read-only system-domain guard at `:757-758` probes the lowercased
name too), so a capitalised `system/` or `user/` domain stays unreachable.
Line numbers as of `8107054a`.

[PLAN] A shared normaliser - e.g. `kb_schema.domain_key(name) -> str` used by
BOTH the discovery side and every call site - would remove the whole class
rather than this instance, and would cover the global-scope branch
(`tools/knowledge_base.py:807-855`, still case-sensitive at `8107054a`) for
free; no such normaliser exists anywhere in the tree at that commit. Filed as a
plan only; no code in this change. KB v0.1 remains held.

## 18. Pausing `host_bash` abandons the wait, not the command

[MEASURED] Pausing a `host_bash` call returns `outcome: "paused"`, `exit_code:
null` and empty `stdout`/`stderr` while the command keeps running on the host.
The pause branch is `tools/host_bash_tool.py:386-400`: `stdout`/`stderr` carry
only what the abandoned wait had captured (`result.stdout or ""`, `:392-393`;
measured empty), `exit_code` is `None` (`:394`), `outcome` is `"paused"`
(`:396`) with `PAUSED_MESSAGE` (`:397`, defined `:69-71`: "the command was
paused; it continues on the host and its output is discarded"). Nothing is
killed: the tool only hands the thread's pause event to the port
(`pause_event=active_pause_event()`, `:356`, the port owning the slice loop at
`:353-355`), unlike the STOPPED branch (`:368-382`) which reports a killed
process group. Output written after the pause is discarded, and whether the
command ever completed cannot be determined from the agent side (measurement:
Agent 1 probe, 2026-12-17). An audit line does exist -
`self._audit_log("paused", "paused", cmd)` (`:387`, mapped at `:40`) - but it
records only that the wait was abandoned, never the eventual exit status. Line
numbers as of `8107054a`.

[PLAN] Options only, no code: (a) record the abandoned run on the pause path -
the host pid and, where the port can still reach it, the eventual exit status -
so a paused command can be reconciled afterwards instead of vanishing; (b)
refuse a pause for side-effecting commands, or require an explicit
acknowledgement that the command keeps running; (c) accept as residual, since
`PAUSED_MESSAGE` already states that the command continues and that its output
is discarded. Filed as a plan only; no code in this change.

## 19. `DockerCodeRunner` mounts the PRIMARY checkout, never the lane worktree

[MEASURED] The bind SOURCE of the code runner's `/workspace` mount is the
REGISTERED workspace root, not the tree the caller is editing.
`DockerCodeRunner.execute` resolves it with `self._resolve_workspace_root()`
(`tools/docker_code_runner.py:336`), which ignores a configured `worktree_root`
by design: the docstring at `tools/base.py:396-413` says "A configured
`worktree_root` no longer narrows anything" and gives the reason at
`:409-412` - "Narrowing only the write side is what let `ReadFile` read the
main checkout while `FileEditor` wrote a `.worktrees/<uuid>` tree that no
diff, commit, CI run or container mount could see." The body matches: the
worktree value is read only to be reported as ignored, and what is RETURNED is
`registered` (`tools/base.py:414-418`). That path is handed to the manager as
`workspace_path=workspace` (`tools/docker_code_runner.py:422-423`) and becomes
the mount source - `Mount(target="/workspace", source=self.workspace_path,
type="bind", read_only=(workspace_mode != "rw"))`
(`infra/container_manager.py:2391-2394`, with
`self.workspace_path = os.path.abspath(workspace_path).rstrip("/")` at `:904`) -
and the `.git` shadow spec is keyed on the same path
(`infra/container_manager.py:2379-2387`), where `dot_git` is built as
`os.path.join(str(workspace_path), ".git")` (`infra/container_create.py:134`)
and the mask target is `/workspace/.git` (`:99`). Inside that container
`working_dir` defaults to `/workspace` (`tools/docker_code_runner.py:346`), a
relative one is joined under it (`:371`), and an absolute one is accepted on
`rel_path.startswith("/workspace")` (`:360`). Consequence, derived from the code
path above: editing a lane worktree at `.worktrees/<lane>` and then running a
code-runner command with a relative path reads the PRIMARY checkout - the
stale/old file, or `No such file` for a file the lane added - and nothing in
the answer names the tree it came from: `_build_json_response`
(`tools/docker_code_runner.py:295-319`) emits only `success`, `exit_code`,
`stdout`, `stderr`, `command`, `duration`, `timed_out` and `error`. Workaround
that works today: `cd /workspace/.worktrees/<lane>` or set `working_dir`.

[MEASURED] Fix exists on branch `fix/docker-code-runner-stale-snapshot` at
`6fde96c3` (PR #750, unmerged at dev `2e3ac8f8` when this entry was written):
`_build_json_response` takes `workspace_root: str = "/workspace"` and
`working_dir: Optional[str] = None` and emits BOTH keys on every payload
(`tools/docker_code_runner.py:306-307`, `:324-325` there; the literal
`workspace_root = "/workspace"` is set once at `:339`), and all 9 call sites in
`execute` (`:343`, `:370`, `:384`, `:397`, `:420`, `:566`, `:580`, `:590`,
`:601`) pass a `workspace_root=`/`working_dir=` pair - `working_dir=None` on the
three refusals that precede an effective workdir (`:348-349`, `:375-376`,
`:389-390`), the effective `workdir` on the other six (`:402-403`, `:425-426`,
`:574-575`, `:585-586`, `:596-597`, `:606-607`).
`tests/test_docker_code_runner_tree_identity.py` pins it (11 test functions, 18
collected cases).

[PLAN] The report keys alone leave the wrong tree silent to the CONTAINER side,
and three paths would each accept a stale-source container, so the mount source
is the durable half. `_exec_live_isolation` (`infra/container_manager.py:459-499`)
ranks a container by the `/workspace` Destination alone - `live_ws = "rw" if
mount.get("RW") else "ro"` (`:497`), `"absent"` when no such Destination exists
(`:494-496`) - and never reads `mount.get("Source")`; `_config_matches`
(`:5565-5596`) compares only `Destination == "/workspace"` plus the RW boolean
(`:5585-5591`, `:5593-5596`); and `_reuse_container` (`:5347-5361`) reuses a
container by `docker_id` - `self.client.containers.get(container_id)` (`:5357`) -
with no comparison of the mount source at all. Planned, in order: (a) compare
the live `mount.get("Source")` against `self.workspace_path` in
`_exec_live_isolation` and `_config_matches`, and refuse a reuse whose source
differs; (b) replace the `startswith("/workspace")` prefix test at
`tools/docker_code_runner.py:360` with a path-component test, since as written
it also accepts `/workspace-evil`, which is not under `/workspace` at all; (c)
land the branch above so the payload announces the tree and the directory it
answered from. Filed as a plan only; no code in this change. Line numbers as of
`2e3ac8f8`.

[MEASURED] Landed: PR #750 squash-merged into dev as ca05f3c5 — "fix(docker_code_runner): every result names the tree and cwd it answered from (#750)", 2026-12-17 19:35:24 +0100.

## 2026-12-29 — host vitest invocation and cwd-relative paths [MEASURED]

[MEASURED] 2026-12-29 host JS/test invocation: on the host (repo root), `npx vitest run ...` pulled a cached NEWER vitest whose rolldown imports `styleText` from node:util -> SyntaxError and no tests run. Run the project-local binary instead: from web_ui/frontend use `./node_modules/.bin/vitest run <files>` (or `npx --no-install vitest run` in the agent-executor container, which worked: 3 files / 207 tests). Also: after `cd web_ui/frontend`, `cd ../../..` lands in `.worktrees/`, NOT the worktree root (`cd ../..`); a pytest run from the frontend dir died with "file or directory not found" and a later `gh pr create --body-file .thoughtmachine/pr-bodies/...` died with "no such file or directory" because the cwd was still the frontend dir. Give operator commands as self-contained `cd ~/PycharmProjects/ThoughtMachine-dev && ...` steps, never chained relative cds.

## 2026-12-29 — git availability for agents (no git in container, GitWriteTool has no rebase) [MEASURED]

[MEASURED] 2026-12-29 git availability for agents: the agent-executor container image has NO git binary (no /usr/bin/git, no git-core, no network) and /workspace/.git inside the container is a 0-byte file on a read-only mount; tm-resource-git:latest refuses exec ("Resource container access denied"); tools/git_write_tool.py:420-421,435-438 exposes no rebase/cherry-pick/reset/fetch. Consequence: an agent cannot rebase a branch or run any script that shells out to git (e.g. scripts/contract_path_tripwire.py --check exits 2 UNMEASURED in-container; use its run_check(changed=...) seam and say so). Ask the operator to run `git rebase dev` on the host; do not attempt ref surgery. DockerCodeRunner also fails today with a container-name/image collision ("agent-exec-ephemeral-... exists with image tm-resource-git:latest; cannot reuse with image agent-executor") -> use ContainerStartTool with an explicit name + ContainerExecTool. Worker file tools reject the /workspace prefix (workspace root is the host path /home/jojo/PycharmProjects/ThoughtMachine-dev).
