# The security boundary

**Rule of this document:** every claim carries a root — a file and line, a commit, or a
command whose output was seen. A claim without a root is not a claim; delete it.
**Last reconciled:** 2026-12-01 against dev `c1d30960`.

## The invariant

The boundary is a **container envelope** and a **per-call gate**. Neither is a setting and
neither is a snapshot. The envelope is a birth certificate: changing it means a different
container, not an edited flag. The gate is re-evaluated on every tool call from what is on
disk at that moment, not from what a session was told when it started.

## What the boundary actually is

**1. The container envelope.** Pinned by test, not by intent:
`tests/test_container_create_spec.py:252-268` asserts `network_mode == "none"`,
`cap_drop == ["ALL"]`, `security_opt == ["no-new-privileges:true"]`, `read_only is True`,
`mounts == []`; `:259`, `:275-284` assert `mem_limit == DEFAULT_MEM_LIMIT`, the free-use cap `"2g"` (`512m` is now only the git-resource ceiling and the visual-render cap, `agent/config/defaults.py:151`, `:158`). A weaker recipe presented at exec
time is denied rather than downgraded: exit 126, empty stdout, `exec_calls == []`
(`tests/test_container_exec_hardening_drift.py:197-247`). What was asked for and what was
recorded are both checked (`tests/test_container_record_hook.py:416-423`).

**2. The gate is per call, from disk.** `agent/core/tool_executor.py:815`, `:829` read the
authority for the tool being executed from the filesystem on each call and delegates to
`security/security_gate.py:1133`, whose disk read is `:1072` (invoked `:1220`, fail-closed at `:1223-1241`). There is no cached permission set that a session
carries forward.

**3. The kill switch is absolute for a real stop.** `agent/core/tool_executor.py:417-418`
re-reads the stop signal before each batch of tool calls, `:433` refuses the batch once the
signal is set, and `:445-455` records a skipped result for every remaining call. The single
exemption is the paused notice -- one named tool may ride a `'PAUSED'` signal (`:419-432`),
matched by value and never by truthiness, so a real stop (`True`) is never exempt. Pinned by
`tests/test_tool_executor.py:1126` (`test_real_stop_still_refuses_respond`), whose own
comment at `:1139` reads: "The kill switch is absolute: nothing terminal ran."

**4. Git runs inside the container when the execution catalog says so.** `tests/security/test_git_execution_mode.py:36-37,
:46-53, :55-61, :118-129` pins the decision; `tests/test_git_write_tool.py:254-277,
:283-309` pins that there is **no silent host fallback** (it raises "containerized git
execution unavailable" instead). Caveat, stated because it is a real gap in the proof:
these are decision-layer tests, mock-based (`:19`). No test drives a real `docker run`.

## Three things the tree taught us

**1. The gate answered about the wrong tool.** A helper tool existed to paginate large
results. It declared only `filesystem: read`. It also accepted a tool *name* and
instantiated that class out of `tools.TOOL_CLASSES`, then ran it. A stock filesystem-only
profile could therefore execute `ContainerRemoveTool` and `HostBashTool`: the gate asked
about the tool the model named, and a different tool did the work
(`docs/ARCHITECTURE_MACHINE_MODEL.md:286-295`; filed at `:298-299`; three attempts at
`8aa17e0d`, `0c125856`, `4a4bd692`, `:301-317`). **Lesson:** the declared category of the
entry point is not evidence about what will execute.

**2. There was once a host path, and while it existed the boundary was the host OS.**
`docs/audit_resource_container_isolation_2026_08_13.md:35` records git running as a
subprocess **on the host** whenever container mode was off, with hooks actively neutralised
there (`core.hooksPath=/dev/null`, `--no-verify`), verdict "GAP — MEDIUM (host fallback
executes outside the container boundary)". `:37` records the shape of the safe mode:
"Container mode: yes, hooks run … the resource container IS the security boundary".
`:43` names the weak path: "boundary = host OS". **Honesty note:** this entry describes a
state that the docs record, not a dated event — there is no commit sha for the removal of
that path, because the workspace container ships no git binary and the read-only git tool
exposes no pickaxe search. Recorded, therefore, as a state with no history.

**3. Correction, dated 2026-12-01: the tool-wrapping guard is parked, not enforced.**
Earlier drafts of this document stated that C75's AST guard closed the wrapping hole of
lesson 1. It does not. `.thoughtmachine/knowledge/project/PRIORITIES.md:518`: "The AST
no-tool-wrapping guard is parked, not enforced." The guard lives at
`.thoughtmachine/working_docs/tool_no_wrapping_guard.py`, outside `tests/`, so default
collection ignores it (`pyproject.toml:51-52`); the repo has no `.pre-commit-config.yaml`
and `.github/` holds no reference to it (`PRIORITIES.md:519-523`). Its activation home,
`tests/test_tool_no_wrapping.py`, has never existed on `dev` (`PRIORITIES.md:524`).
**Do not quote a violation count from this document.** Two censuses exist and disagree: the
guard's own header (`:13-16`) claims 13 open violations (5 x (a), 7 x (b), 1 x (c)) and "3
of its 4 tests fail"; `PRIORITIES.md:525-527` records that the guard has five tests, not
four, and that a static scan finds 12 x rule (a), 0 x (b), 1 x (c) - "~2 of 5 failing" -
while stating the exact pass/fail is UNVERIFIABLE without execution. Both agree on the part
that matters: **rule (a), "no `tools/**` module imports another tool", is violated about a
dozen times in shipped code, and the only instrument that would catch it sits in a scratch
directory that nothing runs.** Wrapping is therefore guarded by convention and review, not
by a gate. Treat any claim that the class of lesson 1 is mechanically closed as unproven.

## What this boundary does not cover yet

- **Authority snapshots.** What the user is shown about permissions can outlive the
  permissions themselves. See `docs/DESIGN_AUTHORITY_RECONCILER.md`.
- **The merge gate has a named bypass.** Ruleset 24214086 grants `bypass_actors` to the
  repository role, and the API reports `current_user_can_bypass: "always"`: an admin can
  merge a red change, every time. The gate constrains everyone who is not an admin.
- **C75 is parked** (lesson 3 above).
- **Containerised git is proven at the decision layer only**, not by a real `docker run`.

## How to falsify this document

Break any one of these and this document is wrong: delete a field assertion from
`tests/test_container_create_spec.py`; make `tool_executor.py:815` or `:829` read a cached set instead of disk; set the kill switch without the refusal at `:433` firing; or find a
code path where git falls back to the host without raising.
