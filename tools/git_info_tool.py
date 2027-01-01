# tools/git_info_tool.py
from typing import Any, ClassVar, Dict, Literal, Mapping, Optional, List, Tuple, Union
from pydantic import Field
import ast
import codecs
import logging
import subprocess
import unicodedata
from pathlib import Path
from .base import ToolBase
from security.permission_axis import level_satisfies
from security.resource_catalog import entry_map_label, normalize_session_grant
from security.sandboxed_execution import SandboxedExecution
from agent.config.defaults import ALLOWED_GIT_PROTOCOLS
from agent.config.resource_catalog import catalog_entry


logger = logging.getLogger(__name__)

# Read-op hardening: the allowlisted for-each-ref format atoms, the characters
# that may never appear in an agent-supplied ref pattern/prefix/format (a shell
# could re-interpret them), and the allowlisted cat-file object types.
_FOR_EACH_REF_ALLOWED_TOKENS = frozenset({
    "refname", "refname:short", "objectname", "objectname:short",
    "objecttype", "subject",
})
_REF_PATTERN_FORBIDDEN = frozenset({";", "|", "&", "$", "`", ">", "<", "\n", "\r"})
_CAT_FILE_ALLOWED_TYPES = frozenset({"blob", "tree", "commit", "tag"})

# ``show_file`` line-window limits.  ``line_start``/``line_end`` are applied to
# the blob BEFORE the output budget truncates it, so the window has to be
# bounded on its own terms: otherwise a caller could ask for the whole file
# back through the range path and bypass the head-truncation notice entirely.
#: Lines returned when only ``line_start`` is given (no ``line_end``).
_SHOW_FILE_DEFAULT_SPAN = 200
#: Conservative characters-per-line used to convert the token budget to a span.
_SHOW_FILE_ASSUMED_LINE_CHARS = 80
#: Span cap applied when the tool has no usable token budget configured.
_SHOW_FILE_MAX_SPAN_FALLBACK = 2000

#: Hard ceiling on the bytes ``show_file(source="working")`` reads from disk.
#: The token budget is NOT a memory bound (``token_limit`` defaults to None), so
#: the READ itself is bounded: a larger file is decoded from this prefix only and
#: the header says so, instead of slurping an arbitrarily large file into memory.
_SHOW_FILE_MAX_READ_BYTES = 4 * 1024 * 1024

#: Fail-closed refusal returned by ``GitReadTool._exec_host_raw`` for a ``commit``
#: when the repository has hooks configured while host execution mode neutralizes
#: them (``core.hooksPath=/dev/null`` + ``--no-verify``).  A module constant so
#: the documented wording has exactly one home and tests can pin it byte-exactly.
_HOST_COMMIT_HOOKS_REFUSAL = (
    "Error: refusing commit: repository hooks are configured "
    "(.githooks/pre-commit) but host execution mode neutralizes "
    "them (core.hooksPath=/dev/null, --no-verify); hooks cannot "
    "be enforced on the host. Use container mode, or remove the "
    "configured hooks to accept the bypass."
)

#: Bounded depth for the ancestor walk that looks for a configured
#: ``.githooks/pre-commit`` between the repository root and the workspace root.
_MAX_HOOK_ANCESTOR_STEPS = 8

#: Cap on the changed-path list rendered by ``diff`` with ``name_only=True``.
#: A capped list must never read as the whole change set: the renderer then
#: reports ``complete: false`` and says how many paths it withheld.
_NAME_ONLY_MAX_PATHS = 2000

#: Arguments that ROUTE a read call rather than describe what it asks for.
#: ``operation`` selects the verb, ``working_dir`` the repository, and
#: ``workspace_id``/``tool`` are injected/registry plumbing (``tool`` is the
#: tool's own name field). None of them is an unhonoured argument.
_GIT_ROUTING_FIELDS = frozenset({
    "operation", "working_dir", "workspace_id", "tool",
})

#: The arguments each READ verb actually honours.  A field the caller sets
#: explicitly but this table does not list for its verb is REFUSED (see
#: ``GitReadTool._unhonoured_args``) instead of being silently dropped -- an
#: accepted-then-ignored argument produces an answer that looks scoped and is
#: not, which is the failure mode this table exists to prevent.  ``show_file``
#: also honours ``token_limit`` (through ``_show_file_default_span``).
_GIT_OPERATION_FIELDS: Dict[str, frozenset] = {
    "status": frozenset(),
    "diff": frozenset({"commit1", "commit2", "file_path", "name_only"}),
    "diff_cached": frozenset({"file_path", "commit1"}),
    "log": frozenset({
        "author", "branch", "commit", "file_path", "grep", "max_count",
        "ref", "since", "until",
    }),
    "branch": frozenset({"all_branches", "pattern"}),
    "branch_list": frozenset({"all_branches"}),
    "show": frozenset({
        "commit", "file_path", "format", "line_start", "line_end",
    }),
    "remote": frozenset(),
    "blame": frozenset({"file_path", "line_start", "line_end", "ref"}),
    "config": frozenset({"config_name"}),
    "rev_parse": frozenset({"ref", "abbrev"}),
    "show_ref": frozenset({"pattern"}),
    "for_each_ref": frozenset({"format", "prefix"}),
    "ls_tree": frozenset({"path", "recursive", "treeish"}),
    "cat_file": frozenset({"object", "type"}),
    "merge_base": frozenset({"a", "b", "is_ancestor"}),
    "stash_list": frozenset(),
    "reflog": frozenset({"limit", "ref"}),
    "show_file": frozenset({
        "source", "ref", "path", "line_start", "line_end", "token_limit",
    }),
    "check_ignore": frozenset({"path"}),
    "worktree_list": frozenset(),
}

#: Field-name mix-ups worth naming in the refusal: the caller reached for the
#: argument that means this, but named it for a DIFFERENT verb.  A refusal that
#: only says "not honoured" leaves the caller to guess; these say what to pass.
_GIT_FIELD_HINTS: Dict[Tuple[str, str], str] = {
    ("show", "ref"): "a scoped file read takes commit=<revision>",
    ("show", "treeish"): "a scoped file read takes commit=<revision>",
    ("show", "path"): "a scoped file read takes file_path=",
    ("diff", "ref"): "a comparison takes commit1=/commit2=",
    ("diff", "a"): "a comparison takes commit1=/commit2=",
    ("diff", "b"): "a comparison takes commit1=/commit2=",
    ("diff", "commit"): "a comparison takes commit1=/commit2=",
    ("diff", "treeish"): "a comparison takes commit1=/commit2=",
    ("rev_parse", "commit"): "a revision read takes ref=",
    ("reflog", "commit"): "a revision read takes ref=",
    ("ls_tree", "ref"): "a tree listing takes treeish=",
    ("ls_tree", "commit"): "a tree listing takes treeish=",
    ("cat_file", "ref"): "an object read takes object=",
    ("cat_file", "commit"): "an object read takes object=",
    ("merge_base", "commit1"): "a merge base takes a=/b=",
    ("merge_base", "commit2"): "a merge base takes a=/b=",
    ("show_ref", "prefix"): "a ref listing takes pattern=",
    ("for_each_ref", "pattern"): "a ref listing takes prefix=",
}

#: Operations whose ``source:`` label CANNOT be derived into a single named
#: layer, with the one-line reason printed instead of a plausible default.
_UNNAMED_SOURCE_REASONS: Dict[str, str] = {
    "show": (
        "a show result is a commit patch or N scoped blob reads, "
        "not one compared source"
    ),
}


def _derive_source_label(
    operation: Optional[str],
    *,
    commit1: Optional[str] = None,
    commit2: Optional[str] = None,
    ref: Optional[str] = None,
    path: Optional[str] = None,
    source: Optional[str] = None,
    rule_source: Optional[str] = None,
) -> str:
    """Return the ``source:`` label naming what was ACTUALLY compared.

    The trailer used to print ONE constant for every ``diff``, so a commit
    RANGE that compared two trees still claimed ``working-tree-vs-index``: a
    measurement whose root was a rumour.  The label is now derived from the
    operation AND the arguments that reached git:

    * ``diff`` no commits -> ``working-tree-vs-index``
    * ``diff`` commit1+commit2 -> ``<commit1>..<commit2>`` (as passed)
    * ``diff`` one commit -> ``<commit>..working-tree``
    * ``diff_cached`` -> ``index-vs-<commit1 or HEAD>``
    * ``show_file`` committed -> ``<ref>:<path>`` (``HEAD:<path>`` if ref unset)
    * ``show_file`` working -> ``working:<path>``
    * ``check_ignore`` with a matched rule -> ``ignore-rule:<source>`` (the
      ``.gitignore``-style file git named in its verbose output)

    Anything else returns ``unknown (<one-line reason>)`` -- NEVER a plausible
    default.

    Pure function: no git call, no filesystem, no subprocess, so it is
    testable without a ``git`` binary.
    """

    def _unknown(reason: str) -> str:
        return f"unknown ({' '.join(str(reason).split()) or 'no reason available'})"

    op = operation if isinstance(operation, str) else ""
    c1 = commit1 if isinstance(commit1, str) and commit1 else None
    c2 = commit2 if isinstance(commit2, str) and commit2 else None
    if op == "diff":
        if c1 and c2:
            return f"{c1}..{c2}"
        if c1:
            return f"{c1}..working-tree"
        if c2:
            return f"{c2}..working-tree"
        return "working-tree-vs-index"
    if op == "diff_cached":
        return f"index-vs-{c1 or 'HEAD'}"
    if op == "show_file":
        rel = path if isinstance(path, str) and path else None
        if rel is None:
            return _unknown("show_file without a resolved path names no source")
        if source == "committed":
            named_ref = ref if isinstance(ref, str) and ref else "HEAD"
            return f"{named_ref}:{rel}"
        if source == "working":
            return f"working:{rel}"
        return _unknown(
            f"show_file source={source!r} is neither 'working' nor 'committed'"
        )
    if op == "check_ignore":
        named_rule_source = (
            rule_source if isinstance(rule_source, str) and rule_source else None
        )
        if named_rule_source is None:
            return _unknown("check_ignore without a matched rule names no source")
        return f"ignore-rule:{named_rule_source}"
    if op in _UNNAMED_SOURCE_REASONS:
        return _unknown(_UNNAMED_SOURCE_REASONS[op])
    return _unknown(f"operation {op!r} has no derived compared source")


class GitUnavailableError(FileNotFoundError):
    """The git executable could not be run (missing binary / unspawnable).

    Raised by ``GitReadTool._git_repo_root`` so that "git is unavailable" is
    never reported as "not a git repository".

    Subclasses ``FileNotFoundError`` deliberately: ``GitWriteTool`` (which
    shares ``_git_repo_root``) only catches
    ``(subprocess.TimeoutExpired, TimeoutError, FileNotFoundError)`` around its
    call, so this keeps that call site fail-closed without modification.
    """


class GitSpawnError(RuntimeError):
    """``git`` never started: the exec failed before the binary could run.

    Raised when a run fails with a POSIX 127 but produces NO diagnostic output
    at all. A shell that cannot find ``git`` says so ("git: not found"), so a
    bare 127 is not evidence about the binary -- it is what an exec that never
    reached a shell reports (a working directory that does not exist in the
    execution environment, a container that vanished). Reporting it as "git
    executable not available" blamed the installation for the caller's path.

    Deliberately NOT a ``GitUnavailableError``: the message prefix for that one
    ("git executable not available: ...") is exactly the misattribution this
    class exists to prevent. Both tool preambles catch it before it can be
    mistaken for a repository or an installation problem.
    """


def _git_run_indicates_missing_git(exit_code: int, stderr: Optional[str]) -> bool:
    """True when a failed ``git`` run CARRIES EVIDENCE of a missing executable.

    Distinguishes "git could not be found" from "git ran and this is not a
    repository" (e.g. exit 128 with "fatal: not a git repository") and from
    "git never started" (a bare 127 with empty stderr, see
    ``_git_run_indicates_spawn_failure``), so the three failure modes are never
    reported with the same message.

    The exit CODE alone is not evidence: 127 is also what a failed spawn
    reports, so only the stderr text decides. ``exit_code`` is kept in the
    signature because every caller has it and a code-blind rule must stay
    visibly code-blind.
    """
    text = (stderr or "").strip().lower()
    return (
        "not found" in text
        or "command not found" in text
        or "no such file or directory" in text
    )


def _git_run_indicates_spawn_failure(exit_code: int, stderr: Optional[str]) -> bool:
    """True when git never started: a bare 127 with NO diagnostic output.

    Sibling of ``_git_run_indicates_missing_git``, reached only when that
    predicate found no evidence. An exec that fails before a shell runs emits
    127 with empty stdio, which says nothing about the binary: the layer that
    failed is the spawn (usually an unusable ``workdir``).
    """
    return exit_code == 127 and not (stderr or "").strip()


def _migrate_legacy_git_execution_mode(agent_config: Optional[dict]) -> None:
    """Pop the retired ``git_execution_mode`` session/agent-config key.

    The git execution mode is now taken from the resource catalog's ``git``
    entry (``execution_mode``); the legacy ``git_execution_mode`` config key can
    no longer influence resolution, so a stale persisted value is popped on
    read.  A legacy ``"host"`` value used to force a host fallback, so it is
    surfaced with a WARNING that names it rather than being silently lost --
    the same retire-tolerant-on-read pattern used for ``use_container_registry``.
    """
    if not isinstance(agent_config, dict):
        return
    stale = agent_config.pop("git_execution_mode", None)
    if stale == "host":
        logger.warning(
            "Ignoring legacy git_execution_mode=%r; the git execution mode is "
            "now taken from the resource catalog 'git' entry's execution_mode "
            "field.",
            stale,
        )


#: Environment variables EVERY git invocation pins, on BOTH execution paths.
#: They are the hardening floor, not configuration: a session-supplied
#: ``git_environment`` entry is layered UNDER them by
#: :func:`merge_git_environment`, so the seam can never disable e.g. the null
#: system gitconfig.
#:
#: A value of ``None`` means "pin this variable to ABSENT": the key is removed
#: from the merged mapping (see :func:`merge_git_environment`) rather than set
#: to an empty/placeholder value.  Absence is the only value the seam cannot
#: exploit -- neither git nor a probe can distinguish it from a variable the
#: session never mentioned, and no empty-value edge case in git can resurrect
#: it.
#:
#: Threat model for the three ``GIT_SSH_COMMAND`` / ``GIT_DIR`` /
#: ``GIT_WORK_TREE`` pins -- all three are environment-only INJECTIONS that
#: bypass every argv-level hardening pin:
#:   * ``GIT_SSH_COMMAND`` is *arbitrary command execution*: git runs it as
#:     ``$GIT_SSH_COMMAND <host> <command>`` the moment any remote-transport
#:     verb runs (fetch/push/ls-remote/clone), with no shell-metacharacter
#:     filter in between and no argv pin able to neutralise it.  Pinned to the
#:     bare builtin transport (``"ssh"``); NOT to the empty string, because an
#:     empty ``GIT_SSH_COMMAND`` is treated by git as a command with no argv[0]
#:     (the exec fails, but relying on that failure mode is a needless
#:     dependency on git's error handling for a security control).
#:   * ``GIT_DIR`` re-points git at *another repository* -- ``GIT_DIR=/etc``
#:     or ``GIT_DIR=/other/workspace/.git`` makes every read (including
#:     ``show_file``) answer from a foreign gitdir while the tool still
#:     believes it is confined to ``repo_root``.  Pinned to ABSENT so git
#:     discovers the repository from the ``cwd`` the tool pins.
#:   * ``GIT_WORK_TREE`` does the same for the working tree -- it can point
#:     ``git show``/``ls-files``/``status`` at a directory the caller cannot
#:     read, or make a write land outside the repository.  Pinned to ABSENT.
GIT_ENV_PINS: dict = {
    "GIT_PAGER": "cat",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_SSH_COMMAND": "ssh",
    "GIT_DIR": None,
    "GIT_WORK_TREE": None,
}


def normalize_git_environment(git_environment: Any) -> dict:
    """Return a validated ``{plain str: plain str}`` copy of a seam mapping.

    One normaliser for the whole seam: the setter writes through it and BOTH
    read paths (host and container) read through it, so an entry is either
    accepted everywhere or dropped everywhere -- the two backends cannot drift
    on what a session is allowed to configure.

    A non-mapping value (``None``, a string, a list) yields ``{}``.  An entry
    whose key or value is not an exact ``str`` is dropped rather than
    stringified: this dict becomes part of a child process environment, and
    ``str(Secret)`` is a mask, so coercing a ``Secret`` would hand git ``***``.
    Only the offending key NAME is logged, never a value.

    Args:
        git_environment: The raw seam value, typically
            ``agent_config["git_environment"]``.

    Returns:
        A new ``dict``; never the caller's mapping.
    """
    if not isinstance(git_environment, dict):
        return {}
    normalized: dict = {}
    for key, value in git_environment.items():
        # ``type(...) is str``, not ``isinstance``: ``Secret`` IS a str subclass
        # and forwards cleanly here, only to collapse to its mask inside the
        # child environment. Exact type keeps the seam mask-free.
        if type(key) is str and type(value) is str:
            normalized[key] = value
        else:
            logger.warning(
                "Ignoring invalid git_environment entry (key=%r, type=%s); "
                "only plain str keys and values are forwarded to git",
                key if isinstance(key, str) else type(key).__name__,
                type(value).__name__,
            )
    return normalized


def merge_git_environment(git_environment: Any) -> dict:
    """Return the child-env additions: the seam layered UNDER the pins.

    ``GIT_ENV_PINS`` are applied LAST, so a session-supplied entry for the same
    key loses: a string pin overwrites the seam's value, and a ``None`` pin
    DELETES the key outright, so the seam's value never reaches the child
    process at all (neither host nor container path).  This is the single place
    the composition rule lives; both ``_exec_host_raw`` and
    ``_exec_container_raw`` call it.
    """
    merged = normalize_git_environment(git_environment)
    for key, value in GIT_ENV_PINS.items():
        if value is None:
            # Pinned to ABSENT (e.g. GIT_DIR / GIT_WORK_TREE).
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def resolve_git_execution_mode(
    agent_config: Optional[dict],
    workspace_metadata: Optional[dict],
    resolved_workspace_path: Optional[str],
    resolved_workspace_id: Optional[str],
) -> str:
    """Resolve the effective git execution mode for diagnostics.

    Mirrors ``GitReadTool._git_execution_mode`` / ``_use_container_mode`` so
    the decision is observable outside the tool (e.g. CheckSystem).

    The mode is the ``execution_mode`` of the resource catalog's ``git`` entry
    (``"container"`` | ``"host"``).  The retired session/agent-config key
    ``git_execution_mode`` (and the workspace-metadata key of the same name)
    no longer influence resolution -- a stale config value is popped on read by
    ``_migrate_legacy_git_execution_mode`` (logged when it was ``"host"``).

    Returns:
        "containerized": git runs inside the workspace resource container.
        "host": git runs on the host inside the hermetic sandbox.
        "unavailable": no resolvable workspace to run against.
    """
    _migrate_legacy_git_execution_mode(agent_config)

    entry = catalog_entry("git") or {}
    mode = entry.get("execution_mode")
    effective_mode = mode if mode in ("container", "host") else "container"

    if not resolved_workspace_path:
        return "unavailable"
    if effective_mode == "host" or not resolved_workspace_id:
        return "host"
    return "containerized"


def _decode_status_path(token: str) -> bytes:
    """Decode a porcelain-v1 path token (C-quoted OR raw UTF-8) to bytes."""
    if len(token) >= 2 and token.startswith('"') and token.endswith('"'):
        try:
            return token[1:-1].encode("latin-1").decode("unicode_escape").encode("latin-1")
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass
    return token.encode("utf-8")


def _nfc_key(path_bytes: bytes) -> bytes:
    """NFC-normalize a path; BOTH comparison sides use this (symmetric)."""
    try:
        return unicodedata.normalize("NFC", path_bytes.decode("utf-8")).encode("utf-8")
    except UnicodeDecodeError:
        return path_bytes


def _reconcile_status_paths(output: str) -> str:
    """Collapse Unicode-equivalent delete/untracked pairs in porcelain v1.

    When ONE logical path is spelled Unicode-equivalently but byte-distinct in
    the index and the worktree, git reports it twice (a `` D`` for the index
    spelling plus a ``??`` for the worktree spelling); the two rows are dropped
    together. Pairing is keyed on git's own index-derived deletion report, never
    a platform setting, so an unpaired ``??`` always survives.
    """
    parsed, deletions, untracked = [], set(), set()
    for line in output.splitlines():
        if len(line) < 4 or line[2] != " ":
            parsed.append(("", b"", line))
            continue
        status = line[:2]
        path_bytes = _decode_status_path(line[3:])
        if status == "??":
            key = _nfc_key(path_bytes)
            untracked.add(key)
        elif status.strip() == "D":
            key = _nfc_key(path_bytes)
            deletions.add(key)
        else:
            key = b""
        parsed.append((status, key, line))
    paired = deletions & untracked
    if not paired:
        return output
    return "\n".join(
        line
        for status, key, line in parsed
        if not (key in paired and (status == "??" or status.strip() == "D"))
    )


class GitReadTool(ToolBase):
    """
    Read-only git repository inspection tool.

    Operations: status, diff, diff_cached, log, branch, branch_list, show,
    remote, blame, config, rev_parse, show_ref, for_each_ref, ls_tree,
    cat_file, merge_base, stash_list, reflog, show_file, check_ignore,
    worktree_list.
    Write operations (commit, init, clone, branch_delete,
    branch_create, checkout, stage, unstage) live in ``GitWriteTool``
    (tools/git_write_tool.py), which gates every write on the session
    ``git_write`` permission (``session_permissions['git_write']`` / the
    effective ``git_write`` grain) and the agent's ask policy; this tool
    intentionally exposes no write surface.

    Parameters:
        working_dir: repository root (defaults to workspace root).
        file_path: single path or list of paths, used by diff, diff_cached,
            log, blame, restore_path, and show (a scoped ``show`` returns the
            file's CONTENT at ``commit``, never a diff of it).
        all_branches: include remote branches for branch / branch_list.
        pattern: ref pattern for show_ref, and the ``--list`` filter of
            branch. Validated before git runs: a leading ``-`` or a shell
            metacharacter is refused.
        ref: ref read by rev_parse (default HEAD); the same field scopes log,
            reflog, blame and show_file(source="committed"). A commit SHA or
            ref name, never ``-...``; a value carrying its own ``:`` selector
            is refused where the tool builds ``<ref>:<path>`` itself.
        path: single path, REQUIRED by ``check_ignore`` (the only argument that
            verb honours) and optional for ls_tree / show_file. ``check_ignore``
            answers "is PATH ignored by git, and by which rule?" by running
            ``git check-ignore -v --no-index -- <path>``: the verbose rule
            ``<source>:<linenum>:<pattern>`` plus a ``verdict:`` line reading
            ``verdict: ignored``, ``verdict: re-included (negated rule)`` (the
            matched pattern is a ``!`` negation) or ``verdict: not ignored (no
            matching rule)`` (git exit 1). ``--no-index`` means a TRACKED file
            still reports its matching rule. Any other exit code (128 for a
            fatal error) is reported as a git error carrying stderr, never as
            "not ignored".

    Explicit surface: no raw git flags are accepted from the agent. Every
    invocation is assembled from fixed argv lists and hardened internally;
    --no-verify, -c/--config/core.hooksPath, credential/filter/textconv
    configuration and hooks are never taken from agent input (the execution
    backends inject their own hardening flags). Execution mode and failure
    diagnostics are reported per call for EVERY operation via two trailing
    lines: ``execution_mode: <mode>`` (containerized | host | unavailable)
    and ``failure_reason: <reason>`` (why a containerized resource could not
    be used, or ``none``). Argument-validation errors keep their historical
    byte-exact form (no trailer).
    """

    # Stable tool identifier: used in LLM schemas, preset lists and the
    # /api/tools endpoint. The internal ``tool`` Literal field below is
    # excluded from the LLM schema and kept unchanged for backward
    # compatibility with legacy callers.
    name: ClassVar[str] = "git_read"

    # Bound resource: git operations run inside the hidden git resource
    # container, so execution requires the ``git:read`` grain (checked by
    # security_gate.check_requires_resource against RESOURCE_REGISTRY).
    requires_resource: ClassVar[Optional[str]] = "git"

    # ------------------------------------------------------------------
    # Private runtime state. Leading-underscore attributes are assignable in
    # Pydantic v2 (same pattern as ToolBase._logger): they are not validated
    # fields, so they never conflict with extra="forbid".
    # ------------------------------------------------------------------
    _resource_manager: Optional[Any] = None
    _resolved_workspace_path: Optional[str] = None
    _resolved_workspace_id: Optional[str] = None
    _last_mode: Optional[str] = None
    _last_execution_mode: Optional[str] = None
    _last_failure_reason: Optional[str] = None
    # Per-call ``git -c`` pins for the COMMIT AUTHOR IDENTITY, resolved by
    # ``GitWriteTool._git_commit`` from the workspace config (``git_identity``).
    # Each entry is a ``key=value`` string; the execution backends expand it to
    # ``-c key=value`` BEFORE the git subcommand (git accepts ``-c`` only in
    # that position) and are cleared by the commit flow straight after the
    # call, so a reused tool instance never leaks one commit's identity into
    # the next. Empty/None for every other operation, so all non-commit git
    # invocations are byte-identical to before.
    _commit_identity_config: Optional[List[str]] = None

    def _host_execution_denied_reason(self) -> Optional[str]:
        """Return a deny reason when the workspace ceiling blocks host git.

        Host-side git execution remains gated on the workspace top-level
        ``allow_host_resources`` key (see ``tools.host_resource_policy``).
        With no resolvable workspace id there is no workspace ceiling to
        consult, so the legacy host path is DENIED fail-closed: an unbound
        workspace id is a production-reachable state, and allowing host git
        there would bypass the workspace policy entirely.  Any policy-lookup
        failure is likewise fail-CLOSED: a helper import/read error DENIES
        host execution rather than silently allowing it, matching the rest
        of the permission layer
        (``tools.host_resource_policy.workspace_allows_host_resources`` whose
        reader returns ``False`` on error, and the
        ``security_gate.get_effective_permissions`` host_bash override which
        bans on any reader error).
        """
        ws_id = self._resolved_workspace_id or getattr(self, "workspace_id", None)
        if not ws_id:
            return (
                "GitReadTool: host-side git execution denied; no workspace id "
                "is bound to this session, so no host-resource policy can be "
                "resolved for host-side git"
            )
        try:
            from tools.host_resource_policy import workspace_allows_host_resources

            allowed = workspace_allows_host_resources(ws_id)
        except Exception:
            return (
                "GitReadTool: host-side git execution denied; the "
                "allow_host_resources policy could not be resolved for "
                f"workspace {ws_id} (workspaces/{ws_id}/config.json)"
            )
        if allowed:
            return None
        return (
            "GitReadTool: host-side git execution requires "
            "allow_host_resources: true in the workspace config "
            f"(workspaces/{ws_id}/config.json)"
        )

    def _git_placement_decision(self):
        """Return the ONE resource-placement decision for git, or ``None``.

        ``security.resource_placement.placement_decision`` is the single place
        the placement, ceiling, kill-switch and grant authorities are
        combined; this method only supplies git's inputs.  ``None`` is
        returned when no workspace id is bound to this call: there is no
        workspace ``config.json`` to read, so the placement layer has nothing
        to say and the pre-existing host/container routing applies unchanged.
        """
        ws_id = self._resolved_workspace_id or getattr(
            self, "workspace_id", None
        )
        if not ws_id:
            return None
        from security.resource_placement import placement_decision

        return placement_decision(
            "git", ws_id, getattr(self, "effective_permissions", None)
        )

    def _container_denied_reason(self) -> Optional[str]:
        """Return the container-denial wording when the grant DENIES it.

        A DEFINITIVE denial only: the resolved effective grant for this call
        carries ``container=False``.  The wording is the container manager's
        own (``CONTAINER_POLICY_DENIED_DETAIL``), never a copy, so the refusal
        a host-fallback git call reports and the refusal the container layer
        raises cannot drift apart.

        An UNAVAILABLE policy check (``capabilities_required``) is NOT a
        denial -- ``None`` is returned and the container is still attempted,
        so a host-fallback host without the capability disk keeps working.
        Opt-in: with no ``session_permissions`` the check is skipped.
        """
        if not self.session_permissions:
            return None
        effective = self.effective_permissions or {}
        if effective.get("container") is not False:
            return None
        try:
            from infra.resource_container_manager import (
                CONTAINER_POLICY_DENIED_DETAIL,
            )

            return CONTAINER_POLICY_DENIED_DETAIL
        except Exception:
            from agent.core.tool_signal_classes import (
                FALLBACK_CONTAINER_DENIED_DETAIL,
            )

            return FALLBACK_CONTAINER_DENIED_DETAIL

    def _kill_switch_state(self) -> str:
        """Return the workspace host-resource kill-switch state ("on"/"off").

        "on"  -> the workspace ceiling allows host-side git execution.
        "off" -> host execution is denied (fail-closed) for this workspace.
        """
        return "off" if self._host_execution_denied_reason() else "on"

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        """Return dynamic permission categories based on the git operation.

        This tool is read-only: every operation, including ``remote``, requires
        only ``git:read``. ``remote`` runs ``git remote -v`` and never contacts
        a remote, so it needs no network egress.
        """
        return ["git:read"]

    tool: Literal["GitInfoTool"] = "GitInfoTool"

    
    operation: Literal[
        "status", "diff", "diff_cached", "log", "branch", "branch_list",
        "show", "remote", "blame", "config",
        "rev_parse", "show_ref", "for_each_ref", "ls_tree", "cat_file",
        "merge_base", "stash_list", "reflog", "show_file", "check_ignore",
        "worktree_list",
    ] = Field(
        description="Git read operation to perform: status, diff, diff_cached, log, "
        "branch, branch_list, show, remote, blame, config, rev_parse, "
        "show_ref, for_each_ref, ls_tree, cat_file, merge_base, stash_list, "
        "reflog, show_file, check_ignore, worktree_list. check_ignore takes "
        "path=<path> and "
        "reports the matching ignore rule (source:linenum:pattern) plus a "
        "verdict: ignored | re-included (negated rule) | not ignored (no "
        "matching rule). worktree_list takes NO arguments and reports every "
        "worktree of the repository (path, head, branch, locked, prunable)."
    )
    
    # Common parameters
    working_dir: Optional[str] = Field(
        default=None,
        description="Path to git repository root (defaults to workspace root)"
    )

    workspace_id: Optional[str] = Field(
        default=None,
        description="Workspace identifier resolved by the ToolExecutor "
        "(used for container-backed git execution)"
    )
    
    # Operation-specific parameters
    commit1: Optional[str] = Field(
        default=None,
        description="First commit reference for diff operation (default: HEAD)"
    )
    commit2: Optional[str] = Field(
        default=None,
        description="Second commit reference for diff operation (default: working tree)"
    )
    file_path: Optional[Union[str, List[str]]] = Field(
        default=None,
        description="File path(s) for diff, diff_cached, log, blame, stage, unstage, "
        "restore_path, or commit (selective commit) operations. Accepts a single "
        "path (string) or multiple paths (list of strings)."
    )
    name_only: bool = Field(
        default=False,
        description="diff only: return the LIST of changed paths instead of a "
        "patch. The tool adds --name-only to its fixed argv (it is not a "
        "caller-supplied flag) and reports the path count plus a 'complete' "
        "flag, so a capped list is never mistaken for the whole change set."
    )

    
    # Log parameters
    max_count: Optional[int] = Field(
        default=50,
        description="Maximum number of commits to show for log operation"
    )
    since: Optional[str] = Field(
        default=None,
        description="Show commits more recent than specified date for log operation"
    )
    until: Optional[str] = Field(
        default=None,
        description="Show commits older than specified date for log operation"
    )
    author: Optional[str] = Field(
        default=None,
        description="Filter commits by author for log operation"
    )
    grep: Optional[str] = Field(
        default=None,
        description="Filter commits by commit message pattern for log operation"
    )
    
    # Branch parameters
    all_branches: bool = Field(
        default=False,
        description="Include remote branches for branch operation"
    )
    branch: Optional[str] = Field(
        default=None,
        description="Branch name for branch_create and checkout operations"
    )
    
    # Show parameters
    commit: Optional[str] = Field(
        default="HEAD",
        description="Commit reference for show operation, and the revision "
        "restore_path restores the named paths FROM (default: HEAD)"
    )
    format: Optional[str] = Field(
        default=None,
        description="Format string for show operation (e.g., '%H %s')"
    )
    
    # Blame / show_file parameters
    line_start: Optional[int] = Field(
        default=None,
        description=(
            "Start line number for blame and show_file operations. For "
            "show_file, line_start alone returns _SHOW_FILE_DEFAULT_SPAN (200) "
            "lines from there."
        )
    )
    line_end: Optional[int] = Field(
        default=None,
        description=(
            "End line number for blame and show_file operations. For "
            "show_file it must be given together with line_start (a bare "
            "line_end is refused)."
        )
    )
    
    # show_file parameters
    source: Literal["working", "committed"] = Field(
        default="working",
        description=(
            "show_file ONLY: where the file bytes come from. 'working' (the "
            "DEFAULT) reads the file from disk exactly as it is now; "
            "'committed' reads the blob at ref (history, NOT the working "
            "tree). Every result names the source it used -- and the ref, for "
            "'committed' -- so a caller never has to guess whether it saw "
            "disk or history."
        ),
    )

    # Commit parameters
    message: Optional[str] = Field(
        default=None,
        description="Commit message for commit operation"
    )

    # Clone parameters
    clone_url: Optional[str] = Field(
        default=None,
        description="Remote URL to clone from (required for clone operation)"
    )
    clone_target: Optional[str] = Field(
        default=None,
        description="Target directory for clone operation (default: derived from URL)"
    )

    # Config parameters
    config_name: Optional[str] = Field(
        default=None,
        description="Config name to retrieve (if not specified, list all configs)"
    )

    # rev_parse parameters
    ref: Optional[str] = Field(
        default="HEAD",
        description="Ref for rev_parse (default HEAD); also scopes log, "
        "reflog, blame and show_file(source='committed'). A commit SHA or "
        "ref name, never '-...', and never a value carrying its own ':' "
        "selector."
    )
    abbrev: bool = Field(
        default=False,
        description="Use --abbrev-ref for rev_parse."
    )

    # show_ref parameters
    pattern: Optional[str] = Field(
        default=None,
        description="Ref pattern for show_ref and the --list filter of "
        "branch (optional). A leading '-' or a shell metacharacter is "
        "refused before git runs."
    )

    # for_each_ref parameters
    prefix: Optional[str] = Field(
        default=None,
        description="Ref prefix for for_each_ref (optional)."
    )

    # ls_tree parameters
    treeish: Optional[str] = Field(
        default="HEAD",
        description="Tree-ish for ls_tree (default HEAD)."
    )
    recursive: bool = Field(
        default=False,
        description="Recurse subtrees for ls_tree (-r)."
    )
    path: Optional[str] = Field(
        default=None,
        description="Single path to scope ls_tree, and the REQUIRED path for "
        "check_ignore: is this path ignored by git, and by which .gitignore "
        "rule? check_ignore reports the matched rule plus one verdict line: "
        "'verdict: ignored', 'verdict: re-included (negated rule)' for a "
        "'!'-negated pattern, or 'verdict: not ignored (no matching rule)'."
    )

    # cat_file parameters
    object: Optional[str] = Field(
        default=None,
        description="Object name/ref for cat_file."
    )
    type: Optional[str] = Field(
        default=None,
        description="Object type for cat_file: blob|tree|commit|tag "
        "(default pretty-print -p)."
    )

    # merge_base parameters
    a: Optional[str] = Field(
        default=None,
        description="First ref for merge_base operation."
    )
    b: Optional[str] = Field(
        default=None,
        description="Second ref for merge_base operation."
    )
    is_ancestor: bool = Field(
        default=False,
        description="Use --is-ancestor for merge_base (exit 1 = not an "
        "ancestor)."
    )

    # reflog parameters (reuses the ``ref`` field)
    limit: Optional[int] = Field(
        default=20,
        description="Maximum number of reflog entries (clamped to 1..1000)."
    )

    def _validate_repo_root(self, repo_root: Path) -> Path:
        """
        Ensure the git repository root stays inside the workspace.

        Resolves the workspace through the same registry mechanism used by
        ``_validate_path`` (``_resolve_registry_workspace``). Returns the
        resolved ``repo_root`` when it is inside the workspace; raises
        ``ValueError`` otherwise. When no workspace can be resolved (no
        session, no ``workspace_path``), no restriction is applied.
        """
        repo_root = Path(repo_root).expanduser().resolve()
        ws_path = self._resolve_workspace_root()
        if not ws_path:
            return repo_root

        ws_abs = Path(ws_path).expanduser().resolve()
        try:
            repo_root.relative_to(ws_abs)
        except ValueError:
            raise ValueError(
                f"Git repository {repo_root} is outside the workspace {ws_abs}"
            ) from None
        return repo_root

    def _normalise_working_dir(self, working_dir: str) -> str:
        """Accept the workspace's OWN container mount as a valid working_dir.

        An agent that speaks container paths (``/workspace`` and anything
        below it) must be able to target the very workspace it is bound to;
        the ``working_dir`` param is otherwise host-pathed, so ``/workspace``
        was rejected as "outside workspace". A clean mount path is mapped back
        to the canonical host workspace root through the existing
        ``_from_container_path`` helper, so behaviour is identical to passing
        that host path.

        Anything that is not an unambiguous mount path is returned UNCHANGED
        so the existing validator still rejects it with its byte-for-byte
        message: host paths, ``/workspace``-lookalikes (e.g. ``/workspaceX``)
        and -- critically -- any ``..`` escape such as
        ``/workspace/../outside``.
        """
        raw = str(working_dir).strip()
        mount = (getattr(self, "container_workspace_path", None) or "/workspace")
        mount = mount.rstrip("/") or "/workspace"
        if not raw.startswith("/"):
            return working_dir
        # Classify lexically: reject any '..' and any boundary that is not the
        # mount itself nor a descendant of it (drops redundant separators and
        # a trailing slash in the process).
        segs = [s for s in raw.split("/") if s not in ("", ".")]
        if any(s == ".." for s in segs):
            return working_dir
        norm = "/" + "/".join(segs)
        if norm != mount and not norm.startswith(mount + "/"):
            return working_dir
        ws_path = self._resolved_workspace_path or self._resolve_workspace_root()
        if not ws_path:
            return working_dir
        self._resolved_workspace_path = ws_path
        try:
            return str(self._from_container_path(norm))
        except (ValueError, TypeError):
            return working_dir

    def _unhonoured_args(self) -> List[str]:
        """Fields the caller explicitly set that this operation does not honour.

        Explicitly-set means ``model_fields_set``: the silent fallback this
        guards against IS a default, so a value-vs-default comparison could
        never see it.  Intersected with the tool's own declared fields because
        ``model_fields_set`` also carries ToolBase-injected plumbing
        (session_id, effective_permissions, ...) and plain attribute
        assignments.  Returns [] for an unknown operation so the existing
        "Unknown operation" error is never preempted.
        """
        accepted = _GIT_OPERATION_FIELDS.get(self.operation)
        if accepted is None:
            return []
        explicit = (
            set(self.model_fields_set) & _GIT_READ_OWN_FIELDS
        ) - _GIT_ROUTING_FIELDS
        return sorted(explicit - accepted)

    def _unhonoured_args_refusal(self, offenders: List[str]) -> str:
        """Render the refusal for unhonoured arguments (``Error: <verb>: ...``)."""
        parts = []
        for field in offenders:
            hint = _GIT_FIELD_HINTS.get((self.operation, field))
            parts.append(f"{field} ({hint})" if hint else field)
        return (
            f"Error: {self.operation}: does not honour {', '.join(parts)}; "
            f"see the operation list for the arguments it takes. "
            f"Nothing was run."
        )

    def execute(self) -> str:
        # Reset per-call runtime state (tool instances may be reused).
        self._resource_manager = None
        self._resolved_workspace_path = None
        self._resolved_workspace_id = None
        self._last_execution_mode = None
        self._last_failure_reason = None

        # Refuse arguments this operation does not honour BEFORE anything is
        # resolved or run: an accepted-then-ignored argument yields an answer
        # that looks scoped and is not, and the refusal must not depend on the
        # repository being readable.
        _unhonoured = self._unhonoured_args()
        if _unhonoured:
            return self._truncate_output(
                self._unhonoured_args_refusal(_unhonoured)
            )

        try:
            # Determine working directory
            if self.working_dir:
                # Validate working_dir is within workspace. The workspace's
                # own container mount (/workspace and below) is accepted (see
                # _normalise_working_dir); genuine violations are still
                # rejected here with their byte-exact message.
                try:
                    validated_working_dir = self._validate_path(
                        self._normalise_working_dir(self.working_dir)
                    )
                except ValueError as e:
                    return self._truncate_output(f"Error: {e}")
                repo_root = Path(validated_working_dir).expanduser().resolve()
                # Resolve the registry workspace (if any) so container-backed
                # git execution can map host paths to /workspace. Only
                # registry-resolved workspaces enable container mode; the
                # deprecated workspace_path fallback and direct test callers
                # keep the legacy host execution path.
                ws_id, ws_path = self._resolve_registry_workspace_info()
                if ws_path:
                    self._resolved_workspace_id = ws_id
                    self._resolved_workspace_path = ws_path
            elif getattr(self, 'session_id', None) or getattr(self, 'workspace_path', None):
                # === Resolve workspace path from registries (primary) ===
                ws_id, ws_path = self._resolve_registry_workspace_info()
                if ws_path:
                    self._resolved_workspace_id = ws_id
                    self._resolved_workspace_path = ws_path

                # Fallback to deprecated AgentConfig.workspace_path
                if not ws_path:
                    ws_path = getattr(self, 'workspace_path', None)
                    if ws_path:
                        logging.warning(
                            "GitReadTool falling back to deprecated AgentConfig.workspace_path")

                if ws_path:
                    repo_root = Path(ws_path).expanduser().resolve()
                else:
                    repo_root = Path.cwd()
            else:
                repo_root = Path.cwd()

            # Security: the git repository root must stay inside the
            # workspace. ``rev-parse --show-toplevel`` below can re-point
            # repo_root, so it is re-validated after the override too.
            try:
                repo_root = self._validate_repo_root(repo_root)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")

            # A repo_root that does not exist must be refused BY NAME, before
            # any git exec runs. Otherwise the container backend's spawn fails
            # for the missing cwd (exit 127 with EMPTY stderr), and
            # _git_run_indicates_missing_git reads a bare 127 as "the git
            # binary is absent" -- so a typo'd directory was reported as
            # "git executable not available: git command failed (exit code
            # 127): no output", blaming the git installation for a bad path and
            # reading as though the tool had silently run in another checkout
            # (the workspace root). Never fall back: name the directory.
            if not repo_root.is_dir():
                detail = (
                    "does not exist"
                    if not repo_root.exists()
                    else "is not a directory"
                )
                return self._truncate_output(
                    f"Working directory {detail}: {repo_root}"
                )

            # Validate git repository. _git_repo_root() re-points repo_root to
            # the actual repository root (via `git rev-parse
            # --show-toplevel`) when <repo_root>/.git is absent; in container
            # mode the returned /workspace path is reverse-mapped to the host
            # path before re-validation.
            try:
                resolved_root = self._git_repo_root(repo_root)
            except GitSpawnError as e:
                # git never STARTED (a bare 127 with no output): name the spawn
                # layer, never the binary -- the binary may be perfectly fine
                # and the working directory may be the problem.
                return self._truncate_output(
                    f"git could not be started: {e}"
                )
            except GitUnavailableError as e:
                # The git binary is missing / could not be spawned: an
                # availability failure, NOT a "not a repository" condition.
                return self._truncate_output(
                    f"git executable not available: {e}"
                )
            except (subprocess.TimeoutExpired, TimeoutError) as e:
                # A hung git binary is also an availability failure; never
                # report it as "not a git repository".
                return self._truncate_output(
                    f"git executable not available (timed out): {e}"
                )
            except FileNotFoundError as e:
                # Defensive parity with the previous spawn-error handling: an
                # unwrapped "git not found" is still an availability failure.
                return self._truncate_output(
                    f"git executable not available: {e}"
                )
            if resolved_root is None:
                return self._truncate_output(f"Not a git repository: {repo_root}")
            repo_root = resolved_root
            # The resolved root may sit ABOVE the workspace (a repo
            # that contains the workspace); reject it before any git
            # operation runs against it.
            try:
                repo_root = self._validate_repo_root(repo_root)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")

            # Surface the effective git execution mode (containerized vs
            # host fallback) for diagnostics; log it when determined and
            # again whenever it changes across calls on a reused instance.
            mode = resolve_git_execution_mode(
                getattr(self, "agent_config", None),
                self._workspace_metadata(),
                self._resolved_workspace_path,
                self._resolved_workspace_id,
            )
            if mode != getattr(self, "_last_mode", None):
                logger.info(
                    "GitReadTool git execution mode: %s (operation=%s, workspace_id=%s)",
                    mode,
                    self.operation,
                    self._resolved_workspace_id or "none",
                )
                self._last_mode = mode
            # Record the effective execution mode for per-call reporting
            # (surfaced via _with_mode() on the new operation outputs).
            self._last_execution_mode = mode

            # Execute operation
            if self.operation == "status":
                return self._git_status(repo_root)
            elif self.operation == "diff":
                return self._git_diff(repo_root)
            elif self.operation == "log":
                return self._git_log(repo_root)
            elif self.operation == "branch":
                return self._git_branch(repo_root)
            elif self.operation == "diff_cached":
                return self._git_diff_cached(repo_root)
            elif self.operation == "branch_list":
                return self._git_branch_list(repo_root)
            elif self.operation == "show":
                return self._git_show(repo_root)
            elif self.operation == "remote":
                return self._git_remote(repo_root)
            elif self.operation == "blame":
                return self._git_blame(repo_root)
            elif self.operation == "config":
                return self._git_config(repo_root)
            elif self.operation == "rev_parse":
                return self._git_rev_parse(repo_root)
            elif self.operation == "show_ref":
                return self._git_show_ref(repo_root)
            elif self.operation == "for_each_ref":
                return self._git_for_each_ref(repo_root)
            elif self.operation == "ls_tree":
                return self._git_ls_tree(repo_root)
            elif self.operation == "cat_file":
                return self._git_cat_file(repo_root)
            elif self.operation == "merge_base":
                return self._git_merge_base(repo_root)
            elif self.operation == "stash_list":
                return self._git_stash_list(repo_root)
            elif self.operation == "reflog":
                return self._git_reflog(repo_root)
            elif self.operation == "show_file":
                return self._git_show_file(repo_root)
            elif self.operation == "check_ignore":
                return self._git_check_ignore(repo_root)
            elif self.operation == "worktree_list":
                return self._git_worktree_list(repo_root)
            else:
                return self._truncate_output(f"Unknown operation: {self.operation}")
        
        except Exception as e:
            if isinstance(e, (RuntimeError, PermissionError)):
                # Hard security errors (permission denials) are re-raised
                # instead of swallowing into a generic string.
                raise
            return self._truncate_output(f"Error executing git operation: {e}")
    
    def _run_git(
        self,
        repo_root: Path,
        args: List[str],
        timeout: int = 30,
    ) -> str:
        """Run git command and return output.

        ``_run_git_raw`` selects the backend: the workspace resource container
        when container mode is active and the git resource is available,
        otherwise the hardened host backend (config/catalog host mode). There
        is NO silent fallback: an unavailable OR degraded container resource
        raises RuntimeError, so the host backend (which injects ``--no-verify``
        / ``core.hooksPath=/dev/null``) can never silently bypass the QA gate.
        """
        # Defense-in-depth: never run git with a cwd outside the workspace.
        # Raises ValueError (handled by execute()'s caller) if repo_root
        # escapes the workspace. execute() already validates before calling
        # _run_git, so this only fires for direct callers.
        self._validate_repo_root(repo_root)

        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root,
                args,
                timeout=timeout,
            )
            if exit_code != 0:
                self._note_failure("git_exit_nonzero")
                return f"Git command failed (exit code {exit_code}):\n{stderr}"
            # §E3: git routes hook stdout to its own stderr (run_hook_ve sets
            # stdout_to_stderr=1), so a successful commit otherwise hides the
            # pre-commit hook result. Record it instead of discarding stderr.
            if args and args[0] == "commit" and stderr:
                if stdout and not stdout.endswith("\n"):
                    stdout += "\n"
                return stdout + stderr
            return stdout
        except subprocess.TimeoutExpired:
            # Fail closed: a timeout must surface as an exception, never as a
            # returned string. Callers parse return values as branch names or
            # refs; a returned "timed out" string would be treated as a valid
            # branch and open a security gate. Raising escapes both gates.
            raise
        except TimeoutError:
            # Fail closed, same reason as TimeoutExpired above.
            raise
        except FileNotFoundError:
            self._note_failure("git_not_found")
            return "Git command not found (git may not be installed)"
        except PermissionError:
            # Fail closed: a denied git:read/git:write permission must surface
            # to the caller, not be swallowed into a generic error string.
            raise
        except RuntimeError:
            # Fail closed: container-mandatory execution must surface as a
            # hard error rather than degrade to the host backend (which
            # injects --no-verify / core.hooksPath=/dev/null).
            raise
        except Exception as e:
            self._note_failure("git_execution_error")
            return f"Error running git command: {e}"

    def _run_git_raw(
        self,
        repo_root: Path,
        args: List[str],
        timeout: int = 30,
    ) -> tuple:
        """Execute git in the active execution mode.

        Returns ``(exit_code, stdout, stderr)``. Dispatches between the host
        hermetic sandbox and the workspace resource container based on
        ``_use_container_mode()``. No path validation is performed here --
        that lives in ``_run_git`` so internal callers (e.g.
        ``_git_repo_root``) do not re-validate.

        Host mode (``_use_container_mode()`` is False) is a first-class,
        config/catalog-selected mode: ``_run_git_raw`` runs the hardened host
        backend directly, gated by the host-resource kill switch
        (``_host_execution_denied_reason``).

        Container mode is self-healing: ``_resolve_resource_execution()``
        consults ``ensure_resource("git")`` at execution time and honors the
        ACTUAL resource mode. There is NO silent fallback: an unavailable
        resource OR a resource that degraded (docker/image outage) raises a
        LOUD RuntimeError naming the resource and the reason, so a broken
        container can never silently bypass the container QA gate / hooks.
        """
        placement = self._git_placement_decision()
        if placement is not None and not placement.allowed:
            # The one placement decision refused (placement / ceiling /
            # kill switch / grant).  Fail closed before any branch runs.
            self._last_execution_mode = "unavailable"
            self._last_failure_reason = "placement_refused"
            raise RuntimeError(placement.reason)
        pinned_container = bool(
            placement is not None
            and placement.allowed
            and placement.pinned_by_workspace
            and placement.placement == "container"
        )
        if not self._use_container_mode():
            if pinned_container:
                # The workspace pinned placement 'container': there is NO host
                # path, so the catalog's execution_mode cannot move this call
                # onto the host and the host kill switch is irrelevant.
                ws_id = self._resolved_workspace_id or getattr(
                    self, "workspace_id", None
                )
                self._last_execution_mode = "unavailable"
                self._last_failure_reason = "container_unavailable"
                logger.error(
                    "GitReadTool: git is pinned to placement 'container' by "
                    "workspaces/%s/config.json resource_placement but no "
                    "container path is active (operation=%s)",
                    ws_id,
                    self.operation,
                )
                raise RuntimeError(
                    "GitReadTool: containerized git execution unavailable: "
                    "no container path is active for this call "
                    "(failure_reason: container_unavailable); 'git' is pinned "
                    f"to placement 'container' by workspaces/{ws_id}/config.json "
                    "resource_placement, so host git is unreachable "
                    "(layer: placement)"
                )
            # Host mode: config/catalog selects host execution. Fail closed on
            # the workspace host-resource kill switch.
            denied = self._host_execution_denied_reason()
            if denied:
                self._last_execution_mode = "unavailable"
                self._last_failure_reason = denied
                raise RuntimeError(denied)
            self._last_execution_mode = "host"
            self._last_failure_reason = None
            logger.info(
                "GitReadTool effective git execution mode: host "
                "(operation=%s, workspace_id=%s)",
                self.operation,
                self._resolved_workspace_id or "none",
            )
            return self._exec_host_raw(repo_root, args, timeout=timeout)

        denied = self._container_denied_reason()
        if denied:
            # DEFINITIVE denial from the resolved grant: refuse from the grant
            # alone -- no resource manager, no Docker, no provisioning.
            mode = {
                "mode": "unavailable",
                "detail": f"container resources disabled/denied: {denied}",
                "failure_reason": "policy_denied",
            }
            manager = None
        else:
            mode, manager = self._resolve_resource_execution()
        effective = mode.get("mode")
        detail = mode.get("detail", "")
        failure_reason = mode.get("failure_reason")
        if effective == "containerized" and manager is not None:
            logger.info(
                "GitReadTool effective git execution mode: containerized "
                "(operation=%s, workspace_id=%s)",
                self.operation,
                self._resolved_workspace_id or "none",
            )
            self._last_execution_mode = "containerized"
            self._last_failure_reason = failure_reason
            return self._exec_container_raw(
                repo_root, args, timeout=timeout, manager=manager
            )
        # "unavailable" OR degraded ("host_fallback"): the container cannot
        # run git here. Fall through to the hardened host backend when the
        # workspace ceiling allows host resources, naming the reason (never
        # silently); otherwise refuse naming BOTH layers and touching no
        # container client.
        host_denied = self._host_execution_denied_reason()
        if pinned_container:
            # A container-placement resource has no code path that can reach
            # the host: the workspace pinned 'container', so a container
            # outage is a loud refusal and NEVER a host fallback -- not even
            # when allow_host_resources is true.
            ws_id = self._resolved_workspace_id or getattr(
                self, "workspace_id", None
            )
            self._last_execution_mode = "unavailable"
            self._last_failure_reason = failure_reason or "container_unavailable"
            refusal = (
                f"GitReadTool: containerized git execution unavailable: {detail} "
                f"(failure_reason: {self._last_failure_reason}); 'git' is "
                f"pinned to placement 'container' by workspaces/{ws_id}/"
                "config.json resource_placement, so host git is unreachable "
                "(layer: placement)"
            )
            logger.error(
                "GitReadTool git resource unavailable (%s); placement 'container' "
                "is pinned by the workspace -- refusing rather than falling back "
                "to the host (operation=%s)",
                detail,
                self.operation,
            )
            raise RuntimeError(refusal)
        if not host_denied:
            fallback_reason = failure_reason or "host_fallback"
            logger.warning(
                "GitReadTool git resource unavailable (%s); falling back to "
                "the host git backend (operation=%s, failure_reason=%s)",
                detail,
                self.operation,
                fallback_reason,
            )
            self._last_execution_mode = "host"
            self._last_failure_reason = fallback_reason
            return self._exec_host_raw(repo_root, args, timeout=timeout)
        logger.error(
            "GitReadTool git resource unavailable and host port denied: %s "
            "(operation=%s)",
            detail,
            self.operation,
        )
        self._last_execution_mode = "unavailable"
        self._last_failure_reason = failure_reason or "container_unavailable"
        refusal = f"GitReadTool: containerized git execution unavailable: {detail}"
        if failure_reason:
            refusal += f" (failure_reason: {failure_reason})"
        raise RuntimeError(f"{refusal}; host git port denied: {host_denied}")

    def _git_environment(self) -> dict:
        """Read half of the ``git_environment`` seam.

        Reads ``agent_config["git_environment"]`` -- the key the container path
        has always consulted -- through :func:`normalize_git_environment`.  A
        missing ``agent_config`` (legacy/direct callers) or a non-mapping seam
        reads as ``{}``, so no entry is ever guessed at.
        """
        config = getattr(self, "agent_config", None)
        if not isinstance(config, dict):
            return {}
        return normalize_git_environment(config.get("git_environment"))

    def set_git_environment(self, git_environment: Optional[dict]) -> dict:
        """Write half of the ``git_environment`` seam (W3b).

        ``git_environment`` stops being inert here (design L63): the setter
        stores the mapping under ``agent_config["git_environment"]``, the same
        key ``_exec_container_raw`` already read, so a value set once is seen
        by both the host and the container path.

        Entries are normalised BEFORE they are stored, so an invalid entry (a
        ``Secret`` value, a non-``str`` key) is refused at write time instead of
        becoming a silent no-op -- or a mask -- at read time.  An empty/absent
        mapping clears the seam.  The hardening pins are applied at READ time by
        :func:`merge_git_environment` and always win, so this seam can never
        weaken the git invocation.

        Args:
            git_environment: Mapping of extra env vars for the git process, or
                ``None``/empty to clear the seam.

        Returns:
            The normalised mapping that is now stored (``{}`` when cleared).
        """
        config = getattr(self, "agent_config", None)
        if not isinstance(config, dict):
            config = {}
            self.agent_config = config
        normalized = normalize_git_environment(git_environment)
        if normalized:
            config["git_environment"] = normalized
        else:
            config.pop("git_environment", None)
        return dict(normalized)

    def _identity_config_args(self) -> List[str]:
        """Return the staged ``-c`` argv pairs for the commit identity.

        Reads the per-call ``_commit_identity_config`` staged by
        ``GitWriteTool._git_commit``. Returns ``[]`` unless a commit identity
        is in flight, so every non-commit invocation is unaffected. The pairs
        are emitted as ``["-c", "key=value", ...]`` -- the only position git
        accepts ``-c`` in is before the subcommand.
        """
        pairs = getattr(self, "_commit_identity_config", None) or []
        identity_args: List[str] = []
        for pair in pairs:
            if isinstance(pair, str) and pair:
                identity_args.extend(["-c", pair])
        return identity_args

    def _host_commit_hook_dirs(self, repo_root: Path) -> List[Path]:
        """Directories whose ``.githooks/pre-commit`` the host guard must honour.

        Host execution neutralizes hooks, so the guard has to find EVERY
        configured hook that could apply to this commit.  It used to consult
        ``self._resolved_workspace_path`` alone -- which ``execute()`` resets on
        entry and only re-populates from a session-registry lookup, leaving it
        ``None`` for callers that bind the deprecated ``workspace_path``.  On
        those paths the guard was consulted but DISARMED.  Resolve the
        workspace here, late, with one fixed precedence: the already-resolved
        attribute, then an explicitly bound ``workspace_path`` (the caller's
        declaration of which workspace this commit belongs to -- it must beat
        the narrower ``worktree_root``/registry answer that
        ``_resolve_workspace_root`` prefers, so the guard can never re-target
        itself at a different repository than the one named), then that shared
        resolver.  Honour ``repo_root`` itself plus every directory between it
        and the workspace root -- a hook configured at any of them is a hook
        the host path would silently bypass.
        """
        candidates: List[Path] = []
        seen = set()

        def _add(directory) -> None:
            if not directory:
                return
            try:
                resolved = Path(directory).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                resolved = Path(directory)
            key = str(resolved)
            if key not in seen:
                seen.add(key)
                candidates.append(resolved)

        # PRECEDENCE: an explicitly bound ``workspace_path`` is the caller's
        # declaration of WHICH workspace this commit belongs to, so it outranks
        # every narrower or ambient root (``worktree_root``, registry lookup)
        # that ``_resolve_workspace_root`` would otherwise prefer.  Two reasons:
        # security code must never silently re-target itself at a different
        # repository than the one it was named, and honouring the DECLARED
        # (wider) root is strictly more fail-closed -- the ancestor walk below
        # then still reaches a ``.githooks`` sitting inside a narrower worktree.
        workspace_root = getattr(self, "_resolved_workspace_path", None)
        if not workspace_root:
            workspace_root = getattr(self, "workspace_path", None)
        if not workspace_root:
            try:
                workspace_root = self._resolve_workspace_root()
            except (OSError, ValueError):
                # An unresolvable/invalid worktree must not DISARM the guard;
                # there is simply no workspace root left to honour.
                workspace_root = None
        if workspace_root:
            self._resolved_workspace_path = workspace_root

        workspace_real = None
        if workspace_root:
            try:
                workspace_real = Path(workspace_root).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                workspace_real = Path(workspace_root)
        _add(workspace_real)
        _add(repo_root)

        if workspace_real is not None:
            try:
                current = Path(repo_root).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                current = Path(repo_root)
            steps = 0
            while steps < _MAX_HOOK_ANCESTOR_STEPS and current != current.parent:
                parent = current.parent
                if parent != workspace_real and workspace_real not in parent.parents:
                    # The ancestor left the workspace: nothing above it belongs
                    # to this workspace, so stop here.
                    break
                _add(parent)
                current = parent
                steps += 1
        return candidates

    def _exec_host_raw(
        self, repo_root: Path, args: List[str], timeout: int = 30
    ) -> tuple:
        """Run git on the host inside the hermetic sandbox."""
        # §E3 host-mode parity: host execution neutralizes hooks
        # (core.hooksPath=/dev/null + --no-verify), silently bypassing
        # configured repository hooks. Fail closed when hooks are actually
        # configured (design §E3: fail closed only when hooks are
        # configured-but-unenforceable).
        if args and args[0] == "commit":
            try:
                hooks_configured = any(
                    (directory / ".githooks" / "pre-commit").is_file()
                    for directory in self._host_commit_hook_dirs(repo_root)
                )
            except OSError:
                # Fail closed: a hook that cannot be probed cannot be proven
                # absent, and host execution bypasses whatever it cannot see.
                hooks_configured = True
            if hooks_configured:
                return (1, "", _HOST_COMMIT_HOOKS_REFUSAL)
        # Hardened args, applied to EVERY git invocation: hooks are
        # neutralized (core.hooksPath=/dev/null), external diff drivers /
        # textconv filters, fsmonitor helpers and credential helpers are
        # disabled so ambient or repo-local config cannot inject
        # executable behavior.
        hardened_args = [
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.attributesFile=/dev/null",
            "-c", "diff.external=",
            "-c", "core.fsmonitor=",
            "-c", "filter.clean=",
            "-c", "filter.smudge=",
            "-c", "diff.textconv=",
            "-c", "credential.helper=",
            # EOL policy: system gitconfig is nulled (GIT_CONFIG_SYSTEM=/dev/null),
            # so on Windows a system core.autocrlf=true would be silently dropped
            # and a git-windows checkout could rewrite line endings; pin EOL
            # handling explicitly (all -c pins precede the subcommand).
            "-c", "core.autocrlf=input",
            "-c", "core.eol=lf",
        ]
        # commit additionally skips pre-commit/commit-msg hooks via
        # --no-verify as a second line of defense.
        if args and args[0] == "commit":
            args = [args[0], "--no-verify"] + args[1:]

        # Workspace commit-identity pins (empty unless a commit staged them).
        # Emitted BEFORE the hardened pins above so that a hardening pin always
        # wins on a key collision -- workspace config can never weaken the
        # hardened invocation.
        identity_args = self._identity_config_args()

        executor = SandboxedExecution(
            session_permissions=self.session_permissions,
            workspace_id=getattr(self, "workspace_id", None),
            logger=getattr(self, "_logger", None) or logging.getLogger(__name__),
        )
        # Permission gate: enforce git:read/git:write ONLY when session
        # permissions are present (the ToolExecutor always injects them,
        # falling back to DEFAULT_SESSION_PERMISSIONS; legacy/direct
        # callers without permissions keep the hermetic-environment
        # guarantees but skip the gate). An 'ask' level defers outward to
        # the ToolExecutor's outer ask/prompt flow -- SandboxedExecution
        # treats 'ASK' as denied, so the category must be left unset here
        # or the host path would hard-deny before the user is ever asked.
        required_category = None
        if self.session_permissions is None:
            # Fail closed: an unresolved (None) session must never reach the
            # host sandbox. Authorising on an unknown session is a bypass, and
            # no git subprocess may be spawned for such a call.
            logger.warning(
                "GitReadTool host-side git execution refused: "
                "session_permissions_unresolved (operation=%s)",
                self.operation,
            )
            raise RuntimeError(
                "GitReadTool: session_permissions_unresolved - refusing "
                "host-side git execution without resolved session permissions"
            )
        # ``None`` (an 'ask' policy on the entry this call spends) leaves the
        # category unset so the SandboxedExecution gate does not hard-deny a
        # call the outer ToolExecutor prompt already answered.
        required_category = self._git_requirement()

        # Filesystem grain binding (fail closed, read side): reading repository
        # content requires a read-capable effective ``filesystem`` grain. An
        # explicit ``filesystem: banned`` mirrors the operator ruling that a
        # banned filesystem makes repository content unreadable, so the git read
        # is refused even when git:read itself would be allowed. A missing
        # ``filesystem`` key defers to the out-of-band session mirror
        # (legacy/direct callers), preserving historical behaviour.
        if not self._filesystem_read_allowed():
            raise PermissionError(self._filesystem_read_gate_error())

        result = executor.run(
            ["git"] + identity_args + hardened_args + args,
            cwd=str(repo_root),
            timeout=timeout,
            required_category=required_category,
            # The git_environment seam, merged UNDER the hardening pins (W3b):
            # the host path used to hardcode these two keys and ignore the
            # seam entirely, which is exactly the inert gap design L63 names.
            extra_env=merge_git_environment(self._git_environment()),
        )
        return (result.returncode, result.stdout, result.stderr)

    def _exec_container_raw(
        self,
        repo_root: Path,
        args: List[str],
        timeout: int = 30,
        manager: Any = None,
    ) -> tuple:
        """Run git inside the workspace resource container.

        Only reached when a registry-derived workspace is present
        (``_use_container_mode()``), so host paths are mapped to
        ``/workspace/...`` before dispatch. The same git:read/git:write
        permission gate as the host path is enforced here (fail closed).
        ``manager`` may be supplied by the caller when it was already
        resolved via ``ensure_resource("git")``; otherwise it is obtained
        through ``_ensure_resource_container()`` (which raises a clear
        RuntimeError when the resource is unavailable).

        Raises:
            RuntimeError: when the exec reports ``status="interrupted"``, i.e. the
                operator cancelled the turn while the command was in flight.
                Cancellation FAILS CLOSED and never degrades to a returned tuple.
        """
        # Containerized commits run workspace-local hooks from the policy-owned
        # .githooks directory (mounted at /workspace/.githooks). The explicit
        # core.hooksPath override uses the container-mapped ABSOLUTE path so a
        # nested repository (whose root is not the workspace root) cannot
        # resolve the relative ".githooks" to some other directory; repo-local
        # .git/hooks is never consulted. No --no-verify here: the resource
        # container IS the security boundary, but hooks may only originate
        # from .githooks.
        if args and args[0] == "commit":
            hooks_dir = Path(self._resolved_workspace_path) / ".githooks"
            try:
                hooks_path = self._to_container_path(hooks_dir)
            except ValueError:
                # Defensive fallback: workspace path unresolvable → relative.
                hooks_path = ".githooks"
            args = ["-c", f"core.hooksPath={hooks_path}"] + args

        if manager is None:
            manager = self._ensure_resource_container()

        # Permission gate: enforce git:read/git:write ONLY when session
        # permissions are present (mirrors the host path). The gate hard-denies
        # only definitively-denied levels ('banned'/False/missing category -
        # the missing-category case stays fail-closed for legacy/direct
        # callers without effective_permissions). An 'ask' level is NOT
        # denied here: it defers to the ToolExecutor's outer gate, which owns
        # the interactive user-prompt flow.
        if self.session_permissions is None:
            # Fail closed: an unresolved (None) session must never reach the
            # resource container. Authorising on an unknown session is a bypass.
            logger.warning(
                "GitReadTool containerized git execution refused: "
                "session_permissions_unresolved (operation=%s)",
                self.operation,
            )
            raise PermissionError(
                "GitReadTool: session_permissions_unresolved - refusing "
                "containerized git execution without resolved session permissions"
            )
        level = self._get_operation_level(args)
        effective = self.effective_permissions or {}
        # The requirement names the ENTRY this call spends (an entry-map grant
        # is decided per entry), and is ``None`` when that entry's policy is
        # 'ask' -- the prompt belongs to the outer ToolExecutor gate.
        requirement = self._git_requirement()
        if requirement is not None:
            from security.security_gate import (
                _ceiling_denial_note,
                check_atomic_operation,
            )

            if not check_atomic_operation(
                requirement,
                effective,
                "GitReadTool",
                f"git {' '.join(args)}",
            ):
                note = _ceiling_denial_note("git", level, effective)
                raise PermissionError(
                    f"Permission denied: {requirement} required for this operation"
                    + (f" (workspace ceiling: {note})" if note else "")
                )

        # Filesystem grain binding (fail closed, read side, mirrors the host
        # path): reading repository content requires a read-capable effective
        # ``filesystem`` grain. An explicit ``filesystem: banned`` makes the
        # repository content unreadable, so the git read is refused even when
        # git:read itself would be allowed. A missing ``filesystem`` key defers
        # to the out-of-band session mirror (legacy/direct callers).
        if not self._filesystem_read_allowed():
            raise PermissionError(self._filesystem_read_gate_error())

        # NOTE: no --no-verify here. The resource container IS the security
        # boundary; hooks are restricted to the workspace .githooks dir via
        # the core.hooksPath override above (unlike the host path, which
        # neutralizes hooks entirely).
        # Same seam, same normaliser and same hardening pins as the host path
        # (W3b): the two backends must not drift on what a session may set.
        environment = merge_git_environment(self._git_environment())

        # EOL policy: system gitconfig is nulled (GIT_CONFIG_SYSTEM=/dev/null),
        # so on Windows a system core.autocrlf=true would be silently dropped and
        # a git-windows checkout could rewrite line endings; pin EOL handling
        # explicitly. These -c pairs MUST precede the subcommand.
        eol_args = ["-c", "core.autocrlf=input", "-c", "core.eol=lf"]

        # Workspace commit-identity pins (empty unless a commit staged them),
        # placed before the EOL pins so the latter always win on a collision.
        identity_args = self._identity_config_args()

        result = manager.exec(
            ["git"] + identity_args + eol_args + args,
            workdir=self._to_container_path(repo_root),
            environment=environment,
            timeout=timeout,
        )
        # Operator cancellation FAILS CLOSED (security, not diagnostics).  The
        # resource manager stops WAITING on the command and returns
        # status="interrupted" with exit_code=None/empty stdio (the command may
        # still be running inside the untouched container;
        # infra/resource_container_manager.py).  Returning that as a tuple made
        # a cancelled git call indistinguishable from a failed one -- and an
        # exit code of None reads as "0" to every `== 0` probe, so the write
        # path's duplicate/locked/dirty-worktree probes skipped their refusals
        # and a cancel was treated as permission to proceed.  Never return a
        # tuple on this path: raise, so every caller (and the ToolExecutor
        # above it) sees a hard, unmistakable error.
        if result.get("status") == "interrupted":
            reason = result.get("reason") or "unknown"
            raise RuntimeError(
                "git execution interrupted by operator cancellation "
                f"(reason: {reason}, command: git {' '.join(args)})"
            )
        return (result["exit_code"], result["stdout"], result["stderr"])

    def _git_repo_root(self, repo_root: Path) -> Optional[Path]:
        """Resolve the actual repository root, or None when not a repo.

        Fast path: ``<repo_root>/.git`` exists as a directory. Otherwise
        consult ``git rev-parse --show-toplevel``; in container mode the
        returned ``/workspace`` path is reverse-mapped to the host path.

        Returns ``None`` ONLY when git ran and reported that ``repo_root`` is
        not inside a repository. When the git executable itself cannot be run
        (missing binary, exit 127, or an unspawnable process) this raises
        ``GitUnavailableError`` instead, so an unavailable git is never
        conflated with a genuine "not a git repository" result.

        An ``exit_code`` of ``None`` (an exec that stopped waiting on a
        cancelled turn) is likewise a definitive ``None``: cancellation fails
        closed, it is never "inconclusive".
        """
        dot_git = repo_root / ".git"
        if dot_git.exists() and dot_git.is_dir():
            return repo_root

        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root, ["rev-parse", "--show-toplevel"], timeout=10
            )
        except (FileNotFoundError, PermissionError, OSError) as e:
            # The git binary could not be spawned at all -- not a repository
            # problem. Surface it as unavailability so the caller never emits
            # the misleading "Not a git repository" message.
            raise GitUnavailableError(
                f"git command could not be executed: {e}"
            ) from e
        if exit_code is None:
            # Fail CLOSED: no exit code means git never reported one (an exec
            # that stopped waiting on a cancelled turn).  "We do not know" is
            # a definitive NEGATIVE for "is this a git repository", never
            # "probably fine": treat it exactly like a failed rev-parse and
            # let the caller refuse with "Not a git repository".  Explicit,
            # because relying on `None != 0` being truthy is accidental.
            return None
        if exit_code != 0 or not stdout.strip():
            if _git_run_indicates_missing_git(exit_code, stderr):
                raise GitUnavailableError(
                    f"git command failed (exit code {exit_code}): "
                    f"{(stderr or '').strip() or 'no output'}"
                )
            if _git_run_indicates_spawn_failure(exit_code, stderr):
                # 127 with no output: the exec failed before git ran. This is
                # the spawn layer (an unusable workdir in the execution
                # environment), never a missing binary.
                raise GitSpawnError(
                    f"git could not be started (exit code {exit_code}, no "
                    f"diagnostic output) in working directory {repo_root}"
                )
            return None
        if self._use_container_mode():
            return self._from_container_path(stdout.strip())
        return Path(stdout.strip())

    def _git_execution_mode(self) -> str:
        """Return 'host' or 'container' for git execution.

        The mode is the ``execution_mode`` of the resource catalog's ``git``
        entry.  The retired session/agent-config key ``git_execution_mode`` and
        the workspace-metadata key of the same name no longer influence
        resolution (any stale config value is popped on read by
        ``_migrate_legacy_git_execution_mode``). Container mode additionally
        requires a registry-derived workspace (enforced by
        ``_use_container_mode()``).
        """
        _migrate_legacy_git_execution_mode(getattr(self, "agent_config", None))

        entry = catalog_entry("git") or {}
        mode = entry.get("execution_mode")
        return mode if mode in ("host", "container") else "container"

    def _workspace_metadata(self) -> dict:
        """Return metadata of the session's registered workspace.

        Best-effort: any registry failure or missing entry yields ``{}`` so
        execution-mode resolution can fall back to the default.
        """
        session_id = getattr(self, "session_id", None)
        if not session_id:
            return {}
        try:
            from session.session_registry import SessionRegistry
            from thoughtmachine.workspace_registry import WorkspaceRegistry

            session_info = SessionRegistry.get_default().get(session_id)
            if not session_info:
                return {}
            ws_id = session_info.get("workspace_id") if session_info else None
            if not ws_id:
                return {}
            entry = WorkspaceRegistry.get_default().get_workspace(ws_id)
            metadata = getattr(entry, "metadata", None)
            return dict(metadata) if metadata else {}
        except Exception:
            return {}

    def _use_container_mode(self) -> bool:
        """True when git must run inside the resource container.

        Container mode requires (a) the resource catalog ``git`` entry's
        ``execution_mode`` to be ``"container"`` AND (b) a registry-derived
        workspace (id + path). The registry requirement keeps deprecated
        ``workspace_path`` callers and direct test invocations on the host
        path, so tests without a docker daemon never enter container mode.
        """
        return (
            self._git_execution_mode() == "container"
            and bool(self._resolved_workspace_path)
            and bool(self._resolved_workspace_id)
        )

    def _resolve_resource_execution(self) -> tuple:
        """Resolve the ACTUAL git resource execution mode at runtime.

        Returns ``(mode_dict, manager_or_None)``. ``mode_dict`` carries
        ``mode`` (see the two vocabularies below) and ``detail``
        (human-readable reason). ``manager_or_None`` is the live
        ``ResourceContainerManager`` when the resolved mode is
        ``containerized``, else ``None``.

        Two vocabularies meet here. The config-selected (host) branch returns
        the tool-side vocabulary used by ``resolve_git_execution_mode``:
        ``"containerized" | "host" | "unavailable"``. The container-mode
        branch returns the infra/resource-manager vocabulary passed through
        UNCHANGED: ``"containerized" | "host_fallback" | "unavailable"`` -- so
        a docker/image outage surfaces as ``host_fallback`` (NOT ``host``),
        while a policy denial or unknown resource surfaces as ``unavailable``.

        Config-level ``_use_container_mode()`` decides whether the container
        path is *desired*; ``ensure_resource("git")`` then self-heals
        (auto-build image, recreate stale containers) and reports the mode
        that is actually achievable. ``_run_git_raw`` treats only
        ``containerized`` as usable and raises loudly on anything else.
        Never raises.
        """
        if not self._use_container_mode():
            return (
                {
                    "mode": "host",
                    "detail": "config selects host mode or no registry workspace",
                },
                None,
            )

        if self._resource_manager is None:
            if not self._resolved_workspace_path:
                return (
                    {
                        "mode": "unavailable",
                        "detail": (
                            "no registry workspace available for "
                            "container-backed git execution"
                        ),
                    },
                    None,
                )
            try:
                from security.security_gate import (
                    ContainerConfig,
                    get_workspace_capabilities,
                    resolve_container_config,
                )
                from thoughtmachine.container_record import LIFECYCLE_RESOURCE

                # Never fabricate a "default" workspace id (loading caps for a
                # made-up workspace is misleading).  With no real id we pass
                # ``capabilities=None`` so the resolver returns
                # ``ContainerConfigError("capabilities_required")`` and the
                # ``network_mode`` below stays the locked-down "none".
                workspace_id = (
                    self._resolved_workspace_id or self.workspace_id or None
                )
                capabilities = (
                    get_workspace_capabilities(workspace_id)
                    if workspace_id is not None
                    else None
                )
                expected = resolve_container_config(
                    self.session_permissions or {},
                    capabilities,
                    LIFECYCLE_RESOURCE,
                    session_id=getattr(self, "session_id", None),
                    workspace_id=workspace_id,
                    use_disk=True,
                )
                network_mode = (
                    expected.network_mode
                    if isinstance(expected, ContainerConfig)
                    else "none"
                )
            except Exception:
                network_mode = "none"

            from infra.resource_container_manager import ResourceContainerManager

            self._resource_manager = ResourceContainerManager(
                workspace_id=self._resolved_workspace_id
                or self.workspace_id
                or "default",
                workspace_path=self._resolved_workspace_path,
                network_mode=network_mode,
                session_permissions=self.session_permissions,
                session_id=getattr(self, "session_id", None),
            )

        try:
            from infra.resource_container_manager import (
                git_resource_provisioning_timeout_seconds,
            )

            result = self._resource_manager.ensure_resource(
                "git", timeout_seconds=git_resource_provisioning_timeout_seconds()
            )
        except Exception as e:
            # ensure_resource never raises by contract, but stay defensive:
            # an unexpected exception is an unavailable resource.
            return ({"mode": "unavailable", "detail": str(e)}, None)

        result = result or {}
        if result.get("mode") == "containerized":
            return (result, self._resource_manager)
        # host_fallback or unavailable (or unknown) -> no container to use.
        return (result, None)

    def _ensure_resource_container(self) -> Any:
        """Return the workspace git resource container.

        Thin wrapper over ``_resolve_resource_execution()`` for callers that
        need a live manager; raises ``RuntimeError`` with the detail when the
        resource is not containerized (policy denial, unknown resource,
        docker outage).
        """
        mode, manager = self._resolve_resource_execution()
        if mode.get("mode") != "containerized" or manager is None:
            raise RuntimeError(
                "GitReadTool: git resource container unavailable: "
                f"{mode.get('detail', 'unknown reason')}"
            )
        return manager

    def _to_container_path(self, host_path) -> str:
        """Map a host path inside the resolved workspace to ``/workspace/...``."""
        ws = Path(self._resolved_workspace_path).expanduser().resolve()
        try:
            rel = Path(host_path).expanduser().resolve().relative_to(ws)
        except ValueError:
            raise ValueError(
                f"Git repository {host_path} is outside the workspace {ws}"
            ) from None
        if not rel.parts:
            return "/workspace"
        return "/workspace/" + "/".join(rel.parts)

    def _from_container_path(self, container_path) -> Path:
        """Reverse-map a ``/workspace`` path to a host path."""
        ws = Path(self._resolved_workspace_path).expanduser().resolve()
        container_path = str(container_path).strip()
        if container_path == "/workspace":
            return ws
        if container_path.startswith("/workspace/"):
            return ws / container_path[len("/workspace/"):]
        return ws / container_path.lstrip("/")

    def _resolve_registry_workspace_info(self) -> tuple:
        """Resolve ``(workspace_id, root_path)`` from the session registries.

        Returns ``(None, None)`` when no session is present, no workspace is
        registered, or registry lookup fails (best-effort). Mirrors
        ``ToolBase._resolve_registry_workspace`` but also returns the
        workspace id, which container-backed git execution needs.
        """
        session_id = getattr(self, "session_id", None)
        if not session_id:
            return (None, None)
        try:
            from session.session_registry import SessionRegistry
            from thoughtmachine.workspace_registry import WorkspaceRegistry

            session_info = SessionRegistry.get_default().get(session_id)
            if not session_info:
                return (None, None)
            ws_id = session_info.get("workspace_id") if session_info else None
            if not ws_id:
                return (None, None)
            entry = WorkspaceRegistry.get_default().get_workspace(ws_id)
            if not entry:
                return (None, None)
            return (ws_id, entry.root_path)
        except Exception:
            return (None, None)
    
    def _required_git_entry(self) -> str:
        """The ONE declared ``git`` ENTRY this invocation spends.

        An entry-map session grant is decided PER ENTRY, so the in-tool
        re-check must name the entry the operation actually spends.  The
        retired scalar ``git:write`` is NOT that name:
        :func:`security.security_gate._atomic_entry_of` pins it to
        ``commit_on_feature_branches`` whatever the operation is, so a
        ``push`` would be authorized by a commit entry it never grants
        (fail-open) while a commit allowed through ``commit_all_branches``
        would be refused (fail-closed-wrong).  Every read-surface operation
        spends ``read``; ``GitWriteTool`` overrides this with the same
        convention ``get_required_categories`` uses.
        """
        if self._get_operation_level([]) == "read":
            return "read"
        # Non-write ops never reach here on the read surface; a write op on a
        # subclass that does not override this spends the weaker of the two
        # commit entries, never a silent skip.
        return "commit_on_feature_branches"

    def _git_requirement(self):
        """The ``git:<entry>`` requirement for this call, or ``None`` for 'ask'.

        ``None`` means "leave the category unset": both backends treat an
        ``ask`` grant as denied, so a category left in place would hard-deny a
        call whose prompt the outer ToolExecutor gate has already answered.

        An ENTRY-MAP grant names the ENTRY (:meth:`_required_git_entry`); a
        legacy SCALAR grant keeps its byte-identical ``git:<level>`` spelling
        (the tier path is scalar-only).
        """
        entry = self._required_git_entry()
        raw = (self.effective_permissions or {}).get("git")
        if isinstance(raw, Mapping):
            if normalize_session_grant("git", raw).get(entry, "deny") == "ask":
                return None
            return f"git:{entry}"
        if raw == "ask":
            return None
        return f"git:{self._get_operation_level([])}"

    def _get_operation_level(self, args: List[str]) -> str:
        """Return the permission level ('read'/'write') for a git invocation.

        Derived from the declared operation: anything that mutates repository
        state (commit/init/clone/push/branch_create/checkout/stage/unstage/
        worktree_add/worktree_remove/stash_push/stash_pop/stash_drop/
        restore_path) requires ``git:write``; everything else is
        ``git:read``. A push mutates
        the REMOTE repository (and writes remote-tracking refs locally), so it
        is a write-level operation like every other mutating verb. ``args`` is
        accepted for future operation-level granularity (e.g. write detection
        for internal helper invocations).
        """
        if self.operation in (
            "commit", "init", "clone", "push", "branch_create", "checkout",
            "stage", "unstage", "worktree_add", "worktree_remove",
            "branch_delete",
            "stash_push", "stash_pop", "stash_drop", "restore_path",
        ):
            return "write"
        return "read"

    def _filesystem_read_allowed(self) -> bool:
        """Fail-closed check that this git read call carries a read-capable
        effective ``filesystem`` grain.

        Reading repository content needs the session to be able to read the
        filesystem at all: an explicit ``filesystem: banned`` effective grant
        makes repository content unreadable, so the git read is refused. A
        missing ``filesystem`` key defers to the out-of-band session mirror
        (legacy/direct callers), preserving historical behaviour. ``read`` /
        ``write`` / ``full`` -- and ``ask`` (already prompted and approved by
        the outer ToolExecutor gate) -- are read-capable.
        """
        effective = self.effective_permissions or {}
        fs = effective.get("filesystem")
        if fs is None:
            return True
        if isinstance(fs, Mapping):
            # ENTRY MAP (the canonical shape): decided by the ordered
            # entry-policy layers -- ``level_satisfies`` is SCALAR-ONLY and
            # answers False for every mapping, which would refuse every
            # entry-map session.  ``is_worker=False``: an ``ask`` policy on
            # ``filesystem:read`` is read-capable, its prompt belonging to
            # the outer ToolExecutor gate (same ruling as the scalar
            # ``"ASK"`` branch below).
            from security.security_gate import _entry_ceiling_map
            from thoughtmachine.security import evaluate_entry_policy

            decision = evaluate_entry_policy(
                "filesystem",
                "read",
                effective,
                _entry_ceiling_map(effective),
                is_worker=False,
            )
            return decision.allowed or decision.prompt
        result = level_satisfies("filesystem", "read", fs)
        return result is True or result == "ASK"

    def _filesystem_read_gate_error(self) -> str:
        """Return the filesystem-grain denial message, naming the missing
        grain (``filesystem:read``) and the session's actual grain."""
        effective = self.effective_permissions or {}
        fs = effective.get("filesystem")
        # ``entry_map_label`` renders an ENTRY MAP as the grant-level label it
        # spells (never a raw mapping) and returns a legacy scalar unchanged.
        label = "none" if fs is None else str(entry_map_label("filesystem", fs)).lower()
        return (
            f"Error: git:read requires filesystem:read; "
            f"this session has filesystem:{label}"
        )

    def _git_status(self, repo_root: Path) -> str:
        """Run git status, reconciling Unicode-equivalent path spellings."""
        output = self._run_git(
            repo_root,
            ["status", "--porcelain=v1"],
        )
        if output.startswith("Git command failed"):
            # Try human-readable status
            output = self._run_git(repo_root, ["status"])
        else:
            output = _reconcile_status_paths(output)
        return self._with_mode(self._truncate_output(output))
    
    def _run_git_capture(
        self,
        repo_root: Path,
        args: List[str],
        timeout: int = 30,
    ) -> tuple:
        """Run git and return ``(exit_code, stdout, stderr)`` WITHOUT flattening.

        ``_run_git`` folds a non-zero exit into one string, which makes "git
        failed" indistinguishable from "git printed that text". A machine-
        readable diff verdict needs the exit code itself, so the diff verbs use
        this seam: the same backend, the same fail-closed exception policy as
        ``_run_git`` (a timeout or a permission denial is RE-RAISED, never
        reported as data), and ``(-1, "", reason)`` only when no git process
        could be started at all -- which the verdict renders as ``unknown``.
        """
        self._validate_repo_root(repo_root)
        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root,
                args,
                timeout=timeout,
            )
            return exit_code, stdout, stderr
        except subprocess.TimeoutExpired:
            # Fail closed, same reason as _run_git: a timeout must not be
            # reported as diff data.
            raise
        except TimeoutError:
            raise
        except FileNotFoundError as e:
            # No git executable: nothing ran, so the diff is UNKNOWN, not empty.
            return -1, "", f"git executable not available: {e}"
        except PermissionError:
            raise
        except RuntimeError:
            raise
        except Exception as e:
            return -1, "", f"error running git command: {e}"

    @staticmethod
    def _diff_scope(rels: List[str]) -> str:
        """The paths a diff was scoped to, comma-joined (``whole-repo`` if none)."""
        return ",".join(rels) if rels else "whole-repo"

    @staticmethod
    def _diff_verdict_line(
        rc: int,
        stdout: str,
        stderr: str,
        scope: str,
        source: str,
    ) -> str:
        """Render the FIRST line of a diff result as fixed ``key: value`` fields.

        ``identical: false`` = git produced hunks, ``true`` = git produced none,
        ``unknown`` = git did not answer (non-zero exit, or it could not be run).
        An empty output is therefore never ambiguous, and a failure can never be
        mistaken for a clean tree. ``rc`` is reported only when unknown (a
        successful run has no exit code worth reading), and ``stderr`` only when
        git actually wrote some: it is collapsed onto ONE line and cut at 200
        characters so the verdict stays parseable at a fixed position.
        """
        if rc != 0:
            line = (
                f"identical: unknown | scope: {scope} | source: {source}"
                f" | rc: {rc}"
            )
            cleaned = (stderr or "")
            for newline in ("\r\n", "\r", "\n"):
                cleaned = cleaned.replace(newline, " ")
            cleaned = cleaned[:200].rstrip()
            if cleaned:
                line += f" | stderr: {cleaned}"
            return line
        verdict = "false" if stdout.strip() else "true"
        return f"identical: {verdict} | scope: {scope} | source: {source}"

    def _git_diff(self, repo_root: Path) -> str:
        """Run git diff."""
        # Belt-and-suspenders for Bug A: --no-ext-diff guarantees external
        # diff drivers can never render diffs (hardened_args also clears
        # diff.external).
        args = ["diff", "--no-ext-diff", "--no-textconv"]
        if self.name_only:
            args.append("--name-only")
        if self.commit1:
            args.append(self.commit1)
        if self.commit2:
            args.append(self.commit2)
        else:
            # If only commit1 is specified, compare commit1 to working tree
            pass
        rels: List[str] = []
        if self.file_path:
            # Validate file paths are within workspace (list-safe)
            try:
                paths = self.file_path if isinstance(self.file_path, list) else [self.file_path]
                for p in paths:
                    if not isinstance(p, str):
                        raise ValueError(
                            f"Invalid file path type: {type(p).__name__} (expected str)"
                        )
                    # Compute absolute path relative to repo_root
                    file_abs = (repo_root / p).resolve()
                    validated_abs = self._validate_path(str(file_abs))
                    # Convert to path relative to repo_root for git
                    rels.append(str(Path(validated_abs).relative_to(repo_root)))
                # Single '--' marker, then all paths (not one marker per path)
                if rels:
                    args.append("--")
                    args.extend(rels)
            except ValueError as e:
                # A REFUSED path never reached git, so it carries no verdict: it
                # must not read as "identical" (git never said so).
                return self._truncate_output(f"Error: {e}")
        rc, stdout, stderr = self._run_git_capture(repo_root, args)
        if self.name_only:
            # ``--name-only`` already reports machine-readably (``changed_paths:``
            # / ``complete:``), and its consumers read every non-header line as a
            # changed PATH -- a verdict line here would be listed as a path. The
            # header keeps today's shape; only the source of the text changes.
            output = (
                f"Git command failed (exit code {rc}):\n{stderr}"
                if rc != 0 else stdout
            )
            rendered = self._render_name_only(output)
            truncated = self._truncate_output(rendered)
            if truncated != rendered:
                # The output budget cut the list as well: it must not claim to
                # be the whole change set.
                truncated = truncated.replace("complete: true", "complete: false", 1)
            return self._with_mode(truncated)
        # An empty ``git diff`` is ambiguous on its own: "nothing changed" and
        # "the named path matched nothing" look IDENTICAL -- and so does a git
        # that failed to answer at all. The verdict line states which one it was.
        # The label names the layer the ARGV actually compared: a commit range
        # compares two trees, not the working tree against the index.
        verdict = self._diff_verdict_line(
            rc, stdout, stderr, self._diff_scope(rels),
            _derive_source_label(
                "diff", commit1=self.commit1, commit2=self.commit2,
            ),
        )
        if rc != 0:
            body = f"Git command failed (exit code {rc}):\n{stderr}"
        elif stdout.strip():
            body = stdout
        else:
            body = self._empty_diff_hint(rels)
        return self._with_mode(self._truncate_output(f"{verdict}\n{body}"))

    def _render_name_only(self, output: str) -> str:
        """Render ``git diff --name-only`` output as an honestly-bounded list.

        A patch scraped for paths truncates at the output budget, so the
        scraped list silently under-reports the change set. This rendering
        states the path count and an explicit ``complete`` flag, and names the
        withheld remainder when the list had to be capped.
        """
        if output.startswith("Git command failed") or output.startswith("Error"):
            # A failed git must never be rendered as a (short) path list.
            return output
        paths = [line for line in output.splitlines() if line.strip()]
        total = len(paths)
        cap = _NAME_ONLY_MAX_PATHS
        complete = total <= cap
        shown = paths if complete else paths[:cap]
        lines = [
            f"changed_paths: {total}",
            f"complete: {'true' if complete else 'false'}",
        ]
        if not complete:
            lines.append(
                f"(list CAPPED at {cap} of {total} changed paths: the remaining "
                f"{total - cap} are NOT shown -- this is not the whole change set)"
            )
        if not shown:
            lines.append("(no changed paths)")
        return "\n".join(lines + shown)

    def _empty_diff_hint(self, rels: List[str]) -> str:
        """Explain an EMPTY ``git diff`` result: no changes vs. nothing matched.

        ``rels`` are the repo-relative paths the diff was scoped to (empty =
        whole tree). The two empty cases are different diagnoses and must not
        read the same:

        * scoped paths -> the named path(s) produced no hunk: either they are
          genuinely unchanged, or the name matched nothing (wrong
          spelling/case, untracked file, or the change is staged and belongs
          to ``diff_cached``);
        * no paths -> the whole tree matches the base ref.
        """
        base = self.commit1 or "HEAD"
        if self.commit2:
            base = f"{self.commit1 or 'HEAD'}..{self.commit2}"
        if rels:
            scope = ", ".join(rels)
            return (
                f"(no diff output) Nothing matched inside '{scope}' against "
                f"{base}: no hunk was produced. Check the path spelling/case "
                "and whether the file is untracked (git status); a STAGED "
                "change needs diff_cached instead."
            )
        return (
            f"(no diff output) No changes: the working tree matches {base}."
        )
    
    def _git_log(self, repo_root: Path) -> str:
        """Run git log, honouring ONE revision selector and a NAMED format.

        The argv names the date (``--date=iso``), the per-commit format
        (``--format=%H %ad %s``) and ``--shortstat``. It used to end in
        ``--oneline``, which renders only ``<sha> <subject>``: no date and no
        diffstat, so a caller could not see WHEN a commit landed or how large
        it was from a log it had explicitly asked to inspect.

        ``branch``, ``ref`` and ``commit`` are ONE selector, not three. The old
        code tested them in a fixed order and silently dropped the rest, so
        ``log(branch="main", commit="dev")`` returned history that looked
        scoped and was not. Two DIFFERENT values are now a loud error naming
        both; the SAME value given twice is still one revision. The selector
        reaches git as a single validated argv element (leading ``-``,
        whitespace and control characters are refused), so an unknown revision
        surfaces as the standard non-zero-exit error form, never a silent
        fallback to HEAD.
        """
        try:
            raw_max = self.max_count if self.max_count is not None else 50
            max_count = max(1, min(1000, int(raw_max)))
        except (TypeError, ValueError):
            return self._truncate_output("Error: max_count must be an integer")
        args = [
            "log",
            "--no-ext-diff",
            "--no-textconv",
            f"--max-count={max_count}",
            "--date=iso",
            "--format=%H %ad %s",
            "--shortstat",
        ]
        # ONE revision selector: branch / ref / commit all name it. "HEAD" is
        # the default of each field and means "not given" -- it is git's own
        # log default, so an omitted revision adds no argv element at all.
        selectors: List[tuple] = []
        if self.branch:
            selectors.append(("branch", self.branch))
        if self.ref and self.ref != "HEAD":
            selectors.append(("ref", self.ref))
        if self.commit and self.commit != "HEAD":
            selectors.append(("commit", self.commit))
        if len({value for _field, value in selectors}) > 1:
            asked = ", ".join(
                f"{field}={value!r}" for field, value in selectors
            )
            return self._truncate_output(
                "Error: log takes ONE revision selector; got "
                f"{asked}. Pass only one of branch/ref/commit."
            )
        if selectors:
            field, value = selectors[0]
            try:
                args.append(self._validate_git_ref(value, field=field))
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        if self.since:
            args.append(f"--since={self.since}")
        if self.until:
            args.append(f"--until={self.until}")
        if self.author:
            args.append(f"--author={self.author}")
        if self.grep:
            args.append(f"--grep={self.grep}")
        if self.file_path:
            # Validate file paths are within workspace (list-safe)
            try:
                paths = self.file_path if isinstance(self.file_path, list) else [self.file_path]
                rels = []
                for p in paths:
                    if not isinstance(p, str):
                        raise ValueError(
                            f"Invalid file path type: {type(p).__name__} (expected str)"
                        )
                    # Compute absolute path relative to repo_root
                    file_abs = (repo_root / p).resolve()
                    validated_abs = self._validate_path(str(file_abs))
                    # Convert to path relative to repo_root for git
                    rels.append(str(Path(validated_abs).relative_to(repo_root)))
                # Single '--' marker, then all paths (not one marker per path)
                if rels:
                    args.append("--")
                    args.extend(rels)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))
    
    def _git_branch(self, repo_root: Path) -> str:
        """Run git branch, honouring ``pattern`` as a ``--list`` filter.

        ``pattern`` is documented for show_ref and used to be DROPPED here
        entirely, so ``branch(pattern="fix/*")`` silently listed EVERY branch
        and the caller reading the output had no way to tell the filter had
        never been applied. It travels as its own argv element after ``--list``
        (never shell-interpreted) and is validated with the same ref-pattern
        rules as show_ref: a leading ``-`` or a shell metacharacter is refused
        before any git call.
        """
        args = ["branch"]
        if self.all_branches:
            args.append("-a")
        if self.pattern is not None:
            try:
                pattern = self._validate_ref_pattern(self.pattern, field="pattern")
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            args.extend(["--list", pattern])
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    @staticmethod
    def _serialized_path_array(value: str) -> Optional[List[str]]:
        """Return the paths spelled by a serialized path ARRAY, else ``None``.

        A one-element file path array is legal input, but some transports
        deliver it as the array's ``repr``/JSON text rather than as a list,
        so the array reaches the tool as a single string such as
        ``"['a.py']"``. Any such string is refused downstream anyway (its
        brackets are git pathspec magic), so decoding it here can only turn
        a previously-refused input into the named paths it actually spells --
        and each decoded path still passes every individual check.

        Returns ``None`` for anything that is not a fully literal bracketed
        sequence (``"*.py"``, ``"[E2E]"``, ordinary paths, junk), which are
        then validated as plain paths exactly as before.
        """
        text = value.strip()
        if len(text) < 2 or not text.startswith("[") or not text.endswith("]"):
            return None
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return None
        if not isinstance(parsed, (list, tuple)):
            return None
        return list(parsed)

    def _validated_rel_paths(self, repo_root: Path, paths) -> List[str]:
        """Normalize and workspace-validate file path(s) into repo-relative paths.

        Accepts a single path (str) or multiple paths (list of str). Each
        path must be a string and must resolve inside the workspace; returns
        paths relative to ``repo_root`` for use as git path arguments. Raises
        ``ValueError`` for invalid path types, empty paths, paths outside
        the workspace, and paths that would make git touch more than the
        explicitly named file(s): ``.`` / ``..`` (whole-tree sweeps,
        equivalent to ``git add -A``) and git pathspec wildcards / magic
        characters (``* ? [ ] : \\``) and leading ``-`` are rejected up
        front so an agent can only stage paths it actually names.

        The container is normalized first: ``None`` names nothing (and is
        rejected as empty), a bare string is a single path, and a list /
        tuple is taken element by element. A string element that spells a
        serialized path array (see :meth:`_serialized_path_array`) is
        expanded into the paths it contains, so a one-element array always
        means the one file it names no matter how it arrived.
        """
        if paths is None:
            items: List[Any] = []
        elif isinstance(paths, str):
            items = [paths]
        elif isinstance(paths, (list, tuple)):
            items = list(paths)
        else:
            raise ValueError(
                f"Invalid file path type: {type(paths).__name__} (expected str)"
            )
        path_list: List[Any] = []
        for item in items:
            spelled = (
                self._serialized_path_array(item) if isinstance(item, str) else None
            )
            path_list.extend(spelled if spelled is not None else [item])
        if not path_list:
            raise ValueError(
                "Invalid empty file path list: at least one named path is "
                "required; stage named files only"
            )
        rels = []
        for p in path_list:
            if not isinstance(p, str):
                raise ValueError(
                    f"Invalid file path type: {type(p).__name__} (expected str)"
                )
            if not p:
                raise ValueError("Invalid empty file path")
            if p in (".", ".."):
                raise ValueError(
                    f"Invalid file path {p!r}: whole-tree paths are not "
                    "allowed; stage named files only"
                )
            if any(c in p for c in "*?[]:\\"):
                raise ValueError(
                    f"Invalid file path {p!r}: git pathspec wildcards and "
                    "magic characters are not allowed; stage named files only"
                )
            if p.startswith("-"):
                raise ValueError(
                    f"Invalid file path {p!r}: paths may not start with '-' "
                    "(option smuggling); stage named files only"
                )
            file_abs = (repo_root / p).resolve()
            validated_abs = self._validate_path(str(file_abs))
            rel = str(Path(validated_abs).relative_to(repo_root))
            if rel in (".", ".."):
                raise ValueError(
                    f"Invalid file path {p!r}: resolves to {rel!r}, which "
                    "would stage the whole tree; stage named files only"
                )
            rels.append(rel)
        return rels

    def _note_failure(self, reason: str) -> None:
        """Record WHY a failing git call failed (first reason wins).

        Scoped to ERROR paths only: a successful call keeps
        ``failure_reason: none`` (byte-exact with the historical trailer).
        """
        if not self._last_failure_reason:
            self._last_failure_reason = reason

    def _with_mode(self, output: str) -> str:
        """Append effective execution mode + failure diagnostics.

        Appends two trailing lines — ``execution_mode`` (containerized |
        host | unavailable) and ``failure_reason`` (why a containerized
        resource could not be used, or ``none``) — so every operation
        reports how it actually executed.
        """
        return (
            f"{output}\nexecution_mode: {self._last_execution_mode or 'unavailable'}"
            f"\nfailure_reason: {self._last_failure_reason or 'none'}"
        )

    def _empty_staged_hint(self, rels: List[str]) -> str:
        """Explain an EMPTY ``git diff --cached``: nothing is STAGED.

        It used to return a silent blank, which reads exactly like a git that
        never ran. The scope decides the diagnosis, and the hint names the verb
        that undoes what the caller may have expected to see.
        """
        base = self.commit1 or "HEAD"
        if rels:
            scope = ", ".join(rels)
            return (
                f"(no diff output) Nothing staged inside '{scope}' against "
                f"{base}: the index matches {base} for those paths, so no hunk "
                "was produced. Stage the change first (git add) if you expected "
                "one; to UNSETAGE a staged change, restore the index with "
                "'git reset HEAD -- <path>'."
            )
        return (
            f"(no diff output) Nothing staged: the index matches {base}, so no "
            "hunk was produced. Stage the change first (git add) if you expected "
            "one; to UNSETAGE a staged change, restore the index with "
            "'git reset' (all paths) or 'git restore --staged <path>'."
        )

    def _git_diff_cached(self, repo_root: Path) -> str:
        """Run git diff --cached (staged changes)."""
        # Same belt-and-suspenders as _git_diff: --no-ext-diff guarantees
        # external diff drivers can never render diffs.
        args = ["diff", "--cached", "--no-ext-diff", "--no-textconv"]
        if self.commit1:
            # ``commit1`` used to be advertised by this verb and then dropped
            # from the invocation: a staged diff "against main" was really
            # index-vs-HEAD wearing a scoped label. It now travels as its own
            # argv element, AFTER the fixed flags and BEFORE any ``--`` path
            # separator, validated first so a ``-...`` value can never be read
            # as a flag. With ``commit1`` unset the argv is byte-identical to
            # what it always was.
            try:
                args.append(self._validate_git_ref(self.commit1, field="commit1"))
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        rels: List[str] = []
        if self.file_path:
            try:
                rels = self._validated_rel_paths(repo_root, self.file_path)
            except ValueError as e:
                # Refused before git ran: no verdict (see _git_diff).
                return self._truncate_output(f"Error: {e}")
            if rels:
                args.append("--")
                args.extend(rels)
        rc, stdout, stderr = self._run_git_capture(repo_root, args)
        verdict = self._diff_verdict_line(
            rc, stdout, stderr, self._diff_scope(rels),
            _derive_source_label("diff_cached", commit1=self.commit1),
        )
        if rc != 0:
            body = f"Git command failed (exit code {rc}):\n{stderr}"
        elif stdout.strip():
            body = stdout
        else:
            body = self._empty_staged_hint(rels)
        return self._with_mode(self._truncate_output(f"{verdict}\n{body}"))

    def _git_branch_list(self, repo_root: Path) -> str:
        """Run git branch --list (explicit list operation)."""
        args = ["branch", "--list"]
        if self.all_branches:
            args.append("--all")
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_show(self, repo_root: Path) -> str:
        """Run git show in one of two shapes.

        Without ``file_path`` the result is the commit and its patch, and
        ``format`` is honoured as ``--format=...`` on that single invocation
        (a revision range such as ``a..b`` is forwarded unchanged).

        With ``file_path`` the result is the file's CONTENT at ``commit``:
        one ``git show <commit>:<path>`` read per path, each block naming the
        path and the commit it came from. ``format`` is a COMMIT formatter, so
        asking for it together with ``file_path`` is refused rather than
        dropped. This used to forward ``<commit> -- <path>`` -- ``git show``'s
        DIFF form -- so a caller asking to see a file at a commit was handed a
        patch and never told (defect A1). A ``:`` in ``commit`` is refused for
        a scoped read, because the scoped read builds the ``<commit>:<path>``
        selector itself and a caller-supplied ``:`` would double it; the
        unscoped shape forwards ``commit`` verbatim.

        ``git show`` has no line-range selector, so ``line_start``/``line_end``
        are honoured by slicing the scoped blob read. A range applies to ONE
        file, so a range together with several ``file_path``s is refused and
        every refused path is named. Any
        ``file_path``/``line_start``/``line_end``/``format`` argument that
        cannot be honoured is reported as an explicit error -- never silently
        dropped.
        """
        range_requested = self.line_start is not None or self.line_end is not None
        file_path = self.file_path

        # Any range/file argument that cannot be honoured must fail loudly
        # instead of being silently dropped (defect A1).
        if range_requested:
            if file_path is None:
                return self._truncate_output(
                    "Error: show: line_start/line_end require file_path "
                    "(a line range is only honoured for a single scoped file)."
                )
            if self.line_start is None or self.line_end is None:
                return self._truncate_output(
                    "Error: show: both line_start and line_end are required "
                    "together for a line range."
                )
            if (
                self.line_start < 1
                or self.line_end < 1
                or self.line_start > self.line_end
            ):
                return self._truncate_output(
                    "Error: show: invalid line range; require "
                    "1 <= line_start <= line_end."
                )

        rel_paths: List[str] = []
        if file_path is not None:
            try:
                rel_paths = self._validated_rel_paths(repo_root, file_path)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")

        if rel_paths:
            # A line range slices ONE ``<commit>:<path>`` blob read, so it can
            # only ever be honoured for ONE file: with several paths the slice
            # could honour the first and drop the rest, which is exactly the
            # accepted-then-ignored argument this file refuses to allow. The
            # combination is refused, naming EVERY path so the caller can see
            # that none of them was silently skipped. (The count is taken from
            # the VALIDATED paths, so a one-element list is one file and its
            # range is still honoured.)
            if range_requested and len(rel_paths) > 1:
                named = ", ".join(repr(rel) for rel in rel_paths)
                return self._truncate_output(
                    "Error: show: a line range (line_start/line_end) applies to "
                    f"ONE file_path, but {len(rel_paths)} were given: {named}. "
                    "Pass a single file_path with the range, or drop "
                    "line_start/line_end to read several paths."
                )
            # A scoped show returns the file's CONTENT at the commit:
            # ``git show <commit>:<path>``, one read per path.
            if self.format:
                return self._truncate_output(
                    "Error: show: format is a COMMIT formatter and cannot be "
                    "honoured for a scoped file read (file_path); pass format "
                    "with no file_path, or file_path with no format."
                )
            scoped_commit = self.commit
            if not isinstance(scoped_commit, str) or not scoped_commit:
                return self._truncate_output(
                    "Error: commit must be a non-empty string for a scoped show"
                )
            if ":" in scoped_commit:
                return self._truncate_output(
                    "Error: commit must not contain ':' -- show builds the "
                    "<commit>:<path> selector itself, so a colon in commit "
                    "would yield a malformed doubled selector"
                )
            try:
                scoped_commit = self._validate_git_ref(
                    scoped_commit, field="commit"
                )
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")

            blocks: List[str] = []
            for rel in rel_paths:
                args = [
                    "show", "--no-ext-diff", "--no-textconv",
                    f"{scoped_commit}:{rel}",
                ]
                exit_code, stdout, stderr = self._run_git_raw(
                    repo_root, args, timeout=30
                )
                if exit_code != 0:
                    # Same git-error convention as _run_git / the other
                    # handlers; never slice an error string as if it were
                    # file content, and always name what could not be read.
                    return self._with_mode(self._truncate_output(
                        f"Git command failed (exit code {exit_code}) "
                        f"reading {rel!r} at {scoped_commit!r}:\n{stderr}"
                    ))
                if range_requested:
                    # git show cannot select a line range; slice the requested
                    # lines out of the scoped blob read.
                    lines = stdout.split("\n")
                    if lines and lines[-1] == "":
                        lines.pop()
                    sliced = "\n".join(
                        lines[self.line_start - 1:self.line_end]
                    )
                    return self._with_mode(self._truncate_output(sliced))
                blocks.append(
                    f"path: {rel} (content at {scoped_commit})\n{stdout}"
                )
            return self._with_mode(self._truncate_output("\n".join(blocks)))

        args = ["show", "--no-ext-diff", "--no-textconv"]
        if self.format:
            args.append(f"--format={self.format}")
        args.append(self.commit)
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))
    
    def _git_remote(self, repo_root: Path) -> str:
        """Run git remote."""
        output = self._run_git(repo_root, ["remote", "-v"])
        return self._with_mode(self._truncate_output(output))
    
    def _git_blame(self, repo_root: Path) -> str:
        """Run git blame on ``ref`` (default HEAD) for ``file_path``.

        ``ref`` used to be accepted here and IGNORED: the argv always blamed
        HEAD, so ``blame(ref="HEAD~2")`` returned working-tree blame from HEAD
        and never said so. It now travels as its own argv element before the
        ``--`` path separator (and is validated first, so a ``-...`` value can
        never be read as a flag). The default ``ref="HEAD"`` adds no argv
        element, leaving the plain invocation unchanged.
        """
        if not self.file_path:
            return "Error: file_path is required for blame operation"
        # Validate file path is within workspace
        try:
            # Compute absolute path relative to repo_root
            file_abs = (repo_root / self.file_path).resolve()
            validated_abs = self._validate_path(str(file_abs))
            # Convert to path relative to repo_root for git
            file_rel = Path(validated_abs).relative_to(repo_root)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        
        args = ["blame"]
        if self.line_start and self.line_end:
            args.append(f"-L{self.line_start},{self.line_end}")
        elif self.line_start:
            args.append(f"-L{self.line_start},+1")
        if self.ref and self.ref != "HEAD":
            # ``ref`` selects the revision that is blamed (it used to be
            # ignored, which silently blamed HEAD whenever a ref was passed).
            try:
                args.append(self._validate_git_ref(self.ref, field="ref"))
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        args.append("--")
        args.append(str(file_rel))
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))
    
    def _git_config(self, repo_root: Path) -> str:
        """Run git config."""
        args = ["config", "--list"]
        if self.config_name:
            args = ["config", "--get", self.config_name]
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    # ------------------------------------------------------------------
    # Additional read operations: rev_parse, show_ref, for_each_ref,
    # ls_tree, cat_file. Every one obeys the fixed-argv contract: no
    # agent-supplied flags, a leading '-' is rejected, ref/pattern/format
    # tokens are validated BEFORE any git call, and non-zero exits are
    # surfaced via the standard "Git command failed (exit code N):" form.
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_git_ref(value: str, *, field: str) -> str:
        """Validate a ref/object/tree-ish token used as one fixed argv element.

        Rejects non-strings, empty or surrounding-whitespace values, any value
        beginning with '-' (which git would parse as a flag) and any value
        containing whitespace or a control character. Raises ``ValueError``;
        callers convert it to an ``Error:`` string without spawning git.
        """
        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")
        if value == "" or value.strip() != value:
            raise ValueError(f"invalid {field}: {value!r}")
        if value.startswith("-"):
            raise ValueError(
                f"invalid {field}: {value!r} (must not start with '-')"
            )
        for ch in value:
            if ch.isspace() or ord(ch) < 0x20:
                raise ValueError(
                    f"invalid {field}: {value!r} (must not contain whitespace "
                    "or control characters)"
                )
        return value

    @staticmethod
    def _validate_ref_pattern(value: str, *, field: str) -> str:
        """Validate a ref pattern/prefix (show_ref, for_each-ref).

        Applies the ``_validate_git_ref`` rules and additionally rejects any
        character in ``_REF_PATTERN_FORBIDDEN`` (shell metacharacters) so the
        token can never be re-interpreted outside argv. Raises ``ValueError``.
        """
        validated = GitReadTool._validate_git_ref(value, field=field)
        if any(ch in _REF_PATTERN_FORBIDDEN for ch in validated):
            raise ValueError(
                f"invalid {field}: {value!r} (must not contain shell "
                "metacharacters)"
            )
        return validated

    @staticmethod
    def _validate_for_each_ref_format(fmt: str) -> str:
        """Validate a ``for-each-ref --format`` string.

        The format travels as a single ``--format=<fmt>`` argv element (never
        shell-interpreted). Structural rules: non-empty string, no newlines and
        no ``_REF_PATTERN_FORBIDDEN`` characters; then every '%' must open a
        ``%(...)`` token whose atom is in ``_FOR_EACH_REF_ALLOWED_TOKENS``.
        Literal text (without metacharacters or a bare '%') is allowed. Raises
        ``ValueError`` naming the allowed atoms otherwise.
        """
        if not isinstance(fmt, str) or fmt == "":
            raise ValueError("format must be a non-empty string")
        if "\n" in fmt or "\r" in fmt:
            raise ValueError("invalid format: must not contain newlines")
        if any(ch in _REF_PATTERN_FORBIDDEN for ch in fmt):
            raise ValueError(
                f"invalid format: {fmt!r} (must not contain shell "
                "metacharacters)"
            )
        allowed = ", ".join(sorted(_FOR_EACH_REF_ALLOWED_TOKENS))
        i, n = 0, len(fmt)
        while i < n:
            if fmt[i] != "%":
                i += 1
                continue
            if i + 1 >= n or fmt[i + 1] != "(":
                raise ValueError(
                    f"invalid format: bare '%' at position {i}; every '%' must "
                    "begin a '%(token)' atom"
                )
            close = fmt.find(")", i + 2)
            if close == -1:
                raise ValueError(
                    f"invalid format: unterminated '%(' token at position {i}"
                )
            token = fmt[i + 2:close]
            if token not in _FOR_EACH_REF_ALLOWED_TOKENS:
                raise ValueError(
                    f"invalid format: unsupported atom '%({token})'; allowed "
                    f"atoms are: {allowed}"
                )
            i = close + 1
        return fmt

    def _git_rev_parse(self, repo_root: Path) -> str:
        """Run git rev-parse, optionally --abbrev-ref, on a ref/SHA."""
        try:
            ref = self._validate_git_ref(self.ref, field="ref")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        args = ["rev-parse"]
        if self.abbrev:
            args.append("--abbrev-ref")
        args.append(ref)
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_show_ref(self, repo_root: Path) -> str:
        """Run git show-ref; an empty match (exit 1) is benign, not an error."""
        args = ["show-ref"]
        if self.pattern is not None:
            try:
                args.append(
                    self._validate_ref_pattern(self.pattern, field="pattern")
                )
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args)
        if exit_code == 1 and not stdout.strip():
            return self._with_mode(self._truncate_output("No matching refs."))
        if exit_code != 0:
            return self._with_mode(
                self._truncate_output(
                    f"Git command failed (exit code {exit_code}):\n{stderr}"
                )
            )
        return self._with_mode(self._truncate_output(stdout))

    def _git_for_each_ref(self, repo_root: Path) -> str:
        """Run git for-each-ref with an optional validated format/prefix."""
        args = ["for-each-ref"]
        if self.format is not None:
            try:
                fmt = self._validate_for_each_ref_format(self.format)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            args.append(f"--format={fmt}")
        if self.prefix is not None:
            try:
                prefix = self._validate_ref_pattern(self.prefix, field="prefix")
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            args.append(prefix)
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_ls_tree(self, repo_root: Path) -> str:
        """Run git ls-tree with optional recursion and path scope."""
        try:
            treeish = self._validate_git_ref(self.treeish, field="treeish")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        args = ["ls-tree"]
        if self.recursive:
            args.append("-r")
        args.append(treeish)
        if self.path:
            try:
                rels = self._validated_rel_paths(repo_root, self.path)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            if rels:
                args.append("--")
                args.extend(rels)
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_merge_base(self, repo_root: Path) -> str:
        """Run git merge-base on two validated refs.

        Exit code 1 is MEANINGFUL and is never mapped to empty/None: for the
        plain form it means no common ancestor; for ``--is-ancestor`` it means
        the first ref is NOT an ancestor of the second. Any other non-zero
        exit is the standard error form.
        """
        if not self.a or not self.b:
            return self._truncate_output(
                "Error: a and b are required for merge_base operation"
            )
        try:
            a = self._validate_git_ref(self.a, field="a")
            b = self._validate_git_ref(self.b, field="b")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        args = ["merge-base"] + (
            ["--is-ancestor"] if self.is_ancestor else []
        ) + [a, b]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args)
        if self.is_ancestor:
            if exit_code == 0:
                return self._with_mode(
                    self._truncate_output(f"{a!r} is an ancestor of {b!r}.")
                )
            if exit_code == 1:
                return self._with_mode(
                    self._truncate_output(f"{a!r} is not an ancestor of {b!r}.")
                )
        else:
            if exit_code == 1:
                return self._with_mode(
                    self._truncate_output("No common ancestor (no merge base).")
                )
        if exit_code != 0:
            return self._with_mode(
                self._truncate_output(
                    f"Git command failed (exit code {exit_code}):\n{stderr}"
                )
            )
        return self._with_mode(self._truncate_output(stdout))

    def _git_stash_list(self, repo_root: Path) -> str:
        """Run git stash list; empty output is benign, non-zero is an error."""
        exit_code, stdout, stderr = self._run_git_raw(repo_root, ["stash", "list"])
        if exit_code != 0:
            return self._with_mode(
                self._truncate_output(
                    f"Git command failed (exit code {exit_code}):\n{stderr}"
                )
            )
        if not stdout.strip():
            return self._with_mode(self._truncate_output("No stashes."))
        return self._with_mode(self._truncate_output(stdout))

    def _git_reflog(self, repo_root: Path) -> str:
        """Run git reflog on a validated ref with a clamped entry limit.

        The per-entry rendering is NAMED (``--date=iso``, ``--format=%h %gd
        %cd %gs``) instead of inherited from the user's ``log.date`` config:
        an unnamed reflog has no stable field list, so the tool promised
        nothing and printed whatever git's defaults happened to be.
        """
        try:
            ref = self._validate_git_ref(self.ref or "HEAD", field="ref")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        try:
            limit = int(self.limit) if self.limit is not None else 20
        except (TypeError, ValueError):
            return self._truncate_output("Error: limit must be an integer")
        limit = max(1, min(1000, limit))
        args = [
            "reflog", f"-n{limit}",
            "--date=iso", "--format=%h %gd %cd %gs",
            ref,
        ]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args)
        if exit_code != 0:
            return self._with_mode(
                self._truncate_output(
                    f"Git command failed (exit code {exit_code}):\n{stderr}"
                )
            )
        if not stdout.strip():
            return self._with_mode(self._truncate_output("No reflog entries."))
        return self._with_mode(self._truncate_output(stdout))

    def _git_show_file(self, repo_root: Path) -> str:
        """Show a single file, naming WHERE the bytes came from.

        ``source`` selects the origin (see the field description):

        * ``"working"`` (the DEFAULT) -- the file on disk right now, resolved
          through the same path validation every other tool path uses;
        * ``"committed"`` -- the blob at ``ref`` (``git show <ref>:<path>``),
          i.e. history, NOT the working tree.

        DELIBERATE CONTRACT CHANGE: the default used to be the committed blob
        and it said nothing about it, so a caller inspecting a file could be
        handed stale history while believing it had read the working tree (this
        nearly committed 500 unreviewed lines).  The default is now
        ``"working"`` and EVERY result STARTS with a ``source:`` line naming
        the origin -- plus the ref for ``committed`` -- so the two can never be
        confused again.  The two pinned tests that used to prove the ``ref``
        default by forcing a git call now pass ``source="committed"``
        explicitly, which is the read they had always silently relied on; their
        subject (the ``ref`` default of ``HEAD``) is unchanged.

        ``line_start``/``line_end`` behave identically for both sources: the
        window is sliced from whichever bytes were obtained, before the output
        budget is applied (see :meth:`_show_file_line_window`).
        """
        if self.source == "committed":
            return self._show_file_committed(repo_root)
        return self._show_file_working(repo_root)

    def _show_file_working(self, repo_root: Path) -> str:
        """Read ``path`` from the WORKING TREE (disk) and window it.

        No git call is made: this is the file as it is now, so an uncommitted
        edit is visible here (unlike the committed-blob read, which shows the
        bytes at ``ref``).

        Reading disk IS a filesystem read, so this path is bound to the SAME
        read-capable effective ``filesystem`` grain as the git exec paths
        (:meth:`_filesystem_read_allowed`): a denied grain refuses BEFORE any
        filesystem contact -- path resolution and the directory stat included --
        and never falls back to the committed blob, which is a different read
        the caller did not ask for.

        The bytes are read as a BOUNDED binary read (at most
        ``_SHOW_FILE_MAX_READ_BYTES``) that must be UTF-8 with no NUL byte in
        that window: ``show_file`` is a text reader, so a binary or non-UTF-8
        file is refused by name instead of being shown with replacement
        characters that read like content.
        """
        if not self._filesystem_read_allowed():
            gate = self._filesystem_read_gate_error()
            if gate.startswith("Error: "):
                gate = gate[len("Error: "):]
            return self._truncate_output(
                'Error: show_file source="working" reads the filesystem, which '
                "this session may not do (filesystem:read denied: "
                f"{gate}). Nothing was read."
            )
        if not self.path:
            return self._truncate_output(
                "Error: path is required for show_file operation"
            )
        try:
            rels = self._validated_rel_paths(repo_root, self.path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        rel = rels[0]
        # Same window contract as the committed read: an impossible range
        # fails before any I/O happens.
        line_window = self._show_file_line_window()
        target = repo_root / rel
        if target.is_dir():
            return self._truncate_output(
                f"Error: working-tree path {rel!r} is a directory, not a file"
            )
        try:
            with target.open("rb") as handle:
                raw = handle.read(_SHOW_FILE_MAX_READ_BYTES + 1)
        except FileNotFoundError:
            # Honest failure, never a silent fallback into history: report BOTH
            # facts -- absent from the working tree, and what the committed tree
            # says about the same path -- so the caller knows what to ask next.
            return self._truncate_output(
                f"Error: working-tree path {rel!r} is absent from the working "
                f"tree; {self._committed_existence_note(repo_root, rel)}"
            )
        truncated = len(raw) > _SHOW_FILE_MAX_READ_BYTES
        if truncated:
            raw = raw[:_SHOW_FILE_MAX_READ_BYTES]
        nul = raw.find(b"\x00")
        if nul != -1:
            return self._truncate_output(
                f"Error: working-tree path {rel!r} is binary, not text: it "
                f"contains a NUL byte at offset {nul}, and show_file is a "
                "text reader (UTF-8), so it was not shown"
            )
        # An incremental decoder tolerates a multi-byte character cut in half by
        # the read bound (``final=False``); anything else is genuinely not UTF-8.
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        try:
            content = decoder.decode(raw, final=not truncated)
        except UnicodeDecodeError as e:
            return self._truncate_output(
                f"Error: working-tree path {rel!r} is not UTF-8 text: byte "
                f"0x{raw[e.start]:02x} at offset {e.start} does not decode, "
                "and show_file is a text reader, so it was not shown"
            )
        body = (
            content if line_window is None
            else self._slice_line_window(content, line_window)
        )
        # The label IS the source that was read: ``working:<path>`` (disk).
        header = (
            "source: "
            + _derive_source_label(
                "show_file", source="working", path=rel,
            )
            + " (read from disk"
        )
        if truncated:
            header += (
                f", first {_SHOW_FILE_MAX_READ_BYTES} bytes only: the file "
                "is larger"
            )
        header += ")"
        return self._with_mode(
            self._truncate_output(f"{header}\n{body}")
        )

    def _committed_existence_note(self, repo_root: Path, rel: str) -> str:
        """Say whether ``rel`` exists in the committed tree -- or that we did
        not find out.

        One ``git cat-file -e <ref>:<path>`` probe through the tool's EXISTING
        backend (``_run_git_raw``): no new plumbing, and the same validation and
        permission gates as every other read.  When the probe cannot run (no
        ref, a ref carrying its own ``:`` selector, an invalid ref, a failed
        call) the note says the presence was NOT established instead of
        guessing -- a wrong "it exists" hint is exactly the kind of confident
        misinformation this whole change exists to remove.
        """
        ref = self.ref or "HEAD"
        if ":" in ref:
            return (
                f"its presence at {ref!r} was NOT probed (the ref carries its "
                "own ':' selector); pass source='committed' with a plain ref "
                "to read the committed blob"
            )
        try:
            validated = self._validate_git_ref(ref, field="ref")
        except ValueError as e:
            return (
                f"its presence at {ref!r} was NOT probed ({e}); pass "
                "source='committed' with a valid ref to read the committed "
                "blob"
            )
        try:
            exit_code, _stdout, _stderr = self._run_git_raw(
                repo_root, ["cat-file", "-e", f"{validated}:{rel}"]
            )
        except (TimeoutError, RuntimeError, PermissionError):
            # Availability/permission failures must propagate exactly as they
            # do for the real read; only the probe RESULT is optional.
            raise
        except Exception as e:  # pragma: no cover - defensive
            return f"its presence at {validated} could NOT be probed ({e})"
        if exit_code == 0:
            return (
                f"it DOES exist in {validated}, so pass source='committed' to "
                "read the committed blob instead of the working tree"
            )
        return (
            f"it does NOT exist in {validated} either, so there is no "
            "committed version to fall back to"
        )

    def _slice_line_window(self, text: str, line_window: tuple) -> str:
        """Return the 1-based inclusive ``(start, end)`` window of ``text``."""
        start, end = line_window
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        # ``end`` is inclusive and 1-based; Python's slice end is exclusive,
        # and an out-of-range ``end`` simply clamps to the end of the file.
        return "\n".join(lines[start - 1:end])

    def _show_file_committed(self, repo_root: Path) -> str:
        """Show a single tracked file at a ref (``git show <ref>:<path>``).

        A non-zero exit is the explicit "path not tracked at ref" signal and is
        surfaced as the standard error form; exit 0 with empty stdout is a
        legitimately empty file and is returned as empty content, not an error.

        ``line_start``/``line_end`` ARE honoured here (see
        :meth:`_show_file_line_window`): the window is sliced out of the blob
        BEFORE the output budget is applied.  This handler used to ignore the
        range entirely and hand the whole blob to ``_truncate_output``, so a
        caller asking for lines 900-910 of a large file silently received the
        head of the file -- a wrong answer that reads like a right one.
        """
        if not self.ref:
            return self._truncate_output(
                "Error: ref is required for show_file operation"
            )
        if not self.path:
            return self._truncate_output(
                "Error: path is required for show_file operation"
            )
        if ":" in self.ref:
            return self._truncate_output(
                "Error: ref must not contain ':' -- show_file builds the "
                "<ref>:<path> selector itself, so a colon in ref would yield "
                "a malformed doubled selector"
            )
        try:
            ref = self._validate_git_ref(self.ref, field="ref")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        try:
            rels = self._validated_rel_paths(repo_root, self.path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        rel = rels[0]
        # Resolve the requested window FIRST: an impossible range must fail
        # before any git work happens.
        line_window = self._show_file_line_window()
        exit_code, stdout, stderr = self._run_git_raw(
            repo_root,
            ["show", "--no-ext-diff", "--no-textconv", f"{ref}:{rel}"],
        )
        if exit_code != 0:
            return self._with_mode(
                self._truncate_output(
                    f"Git command failed (exit code {exit_code}):\n{stderr}"
                )
            )
        # ALWAYS name the origin: the default is no longer "what you already
        # had", so a reader must never have to guess whether it saw disk or
        # history (this line used to be emitted only for an explicit source).
        # The label IS the source that was read: ``<ref>:<path>`` (history).
        header = (
            "source: "
            + _derive_source_label(
                "show_file", source="committed", ref=ref, path=rel,
            )
            + " (committed blob, from history not the working tree)\n"
        )
        body = (
            stdout if line_window is None
            else self._slice_line_window(stdout, line_window)
        )
        return self._with_mode(self._truncate_output(header + body))

    def _show_file_max_span(self) -> int:
        """Largest line span a single ``show_file`` call will return.

        Derived from the tool's token budget with the same conservative
        ~4-chars-per-token assumption ``ToolBase._truncate_output`` uses, at
        ``_SHOW_FILE_ASSUMED_LINE_CHARS`` per line.  With no configured budget
        the fixed fallback applies.
        """
        limit = self.token_limit
        if not limit or limit <= 0:
            return _SHOW_FILE_MAX_SPAN_FALLBACK
        return max(1, (int(limit) * 4) // _SHOW_FILE_ASSUMED_LINE_CHARS)

    def _show_file_line_window(self) -> Optional[tuple]:
        """Resolve ``line_start``/``line_end`` into an exact inclusive window.

        Returns ``None`` when no range was requested (whole file), otherwise a
        ``(start, end)`` 1-based inclusive pair.

        Contract:

        * both given: honoured exactly (``end`` clamps to EOF);
        * ``line_start`` alone: ``_SHOW_FILE_DEFAULT_SPAN`` lines from there;
        * ``line_end`` alone: refused -- a bare end has no defined start, and
          guessing one is exactly the silently-wrong-window failure this
          method exists to prevent;
        * a span wider than :meth:`_show_file_max_span` raises ``ValueError``
          naming the range and the maximum, rather than returning the head of
          the file (or a silently narrowed window).
        """
        if self.line_start is None and self.line_end is None:
            return None
        if self.line_start is None:
            raise ValueError(
                f"Requested line range end={self.line_end} has no line_start; "
                "maximum is unbounded only with an explicit start. Pass "
                "line_start, or omit both to read the whole file."
            )
        if self.line_start < 1:
            raise ValueError(
                f"Invalid line_start={self.line_start}; lines are 1-based."
            )
        start = self.line_start
        end = (
            self.line_end if self.line_end is not None
            else start + _SHOW_FILE_DEFAULT_SPAN - 1
        )
        if end < start:
            raise ValueError(
                f"Invalid line range {start}-{end}; line_start must not exceed "
                "line_end."
            )
        max_span = self._show_file_max_span()
        span = end - start + 1
        if span > max_span:
            raise ValueError(
                f"Requested line range {start}-{end} spans {span} lines; maximum "
                f"is {max_span} per call. Request a smaller window."
            )
        return (start, end)

    def _git_cat_file(self, repo_root: Path) -> str:
        """Run git cat-file (-p by default, or a validated object type)."""
        if not self.object:
            return self._truncate_output(
                "Error: object is required for cat_file operation"
            )
        try:
            obj = self._validate_git_ref(self.object, field="object")
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        mode = "-p"
        if self.type is not None:
            if self.type not in _CAT_FILE_ALLOWED_TYPES:
                allowed = ", ".join(sorted(_CAT_FILE_ALLOWED_TYPES))
                return self._truncate_output(
                    f"Error: invalid type {self.type!r}; allowed types are: "
                    f"{allowed}"
                )
            mode = self.type
        output = self._run_git(repo_root, ["cat-file", mode, obj])
        return self._with_mode(self._truncate_output(output))

    @staticmethod
    def _validate_check_ignore_path(value: str) -> str:
        """Validate the single PATH handed to ``git check-ignore``.

        The path travels as ONE argv element after a fixed ``--`` separator, but
        it is still validated BEFORE any git call: a value beginning with '-'
        could be read as an option by a git that ignored the separator, and a
        shell metacharacter (``_REF_PATTERN_FORBIDDEN``) must never reach an
        argv element. Raises ``ValueError``; callers convert it to an ``Error:``
        string without spawning git.
        """
        if not isinstance(value, str):
            raise ValueError("path must be a string")
        if value == "" or value.strip() != value:
            raise ValueError(f"invalid path: {value!r}")
        if value.startswith("-"):
            raise ValueError(
                f"invalid path: {value!r} (must not start with '-')"
            )
        if any(ch in _REF_PATTERN_FORBIDDEN for ch in value):
            raise ValueError(
                f"invalid path: {value!r} (must not contain shell "
                "metacharacters)"
            )
        return value

    @staticmethod
    def _split_ignore_rule(rule_line: str) -> tuple:
        """Split git's verbose rule into ``(source, linenum, pattern)``.

        The verbose form is ``<source>:<linenum>:<pattern>`` followed by a TAB
        and the reported path. The SOURCE may itself contain a ``:`` (a Windows
        drive letter, e.g. ``C:/repo/.gitignore``), so the head is split from
        the RIGHT at most twice: the last two ``:``-separated fields are
        ``linenum`` and ``pattern``, and every ``:`` before them belongs to the
        source. A line that does not have that shape -- not three fields, an
        empty source, ``linenum`` not digits, or an empty pattern -- returns
        ``("", "", "")``: never a guessed pattern, because a wrong guess would
        invert the verdict. (A pattern that itself contains a ``:`` therefore
        fails this parse and is reported as unparseable rather than guessed.)
        """
        head = rule_line.split("\t", 1)[0]
        parts = head.rsplit(":", 2)
        if (
            len(parts) != 3
            or not parts[0]
            or not parts[1].isdigit()
            or not parts[2]
        ):
            return ("", "", "")
        return (parts[0], parts[1], parts[2])

    def _git_check_ignore(self, repo_root: Path) -> str:
        """Answer "is PATH ignored by git, and by which rule?".

        Fixed argv: ``check-ignore -v --no-index -- <path>`` -- no
        agent-supplied flag ever reaches git. ``-v`` makes git name the matching
        rule as ``<source>:<linenum>:<pattern>`` (a ``!``-prefixed pattern is a
        NEGATION: the path is re-included, not ignored); ``--no-index`` makes a
        TRACKED path still report its rule -- without it git answers nothing
        for a path already in the index, which reads exactly like "not
        ignored". A rule line that cannot be parsed yields an ERROR naming that
        line and NO verdict: guessing one from an unparsed pattern could invert
        the answer.

        Exit codes are MEANINGFUL and are never collapsed:

        * 0 -- ignored, or re-included when the matched pattern is a negation;
        * 1 -- not ignored: no rule matched;
        * anything else (128 for a fatal error) -- git's stderr is returned as
          an error result, never a silent "not ignored".
        """
        if not self.path:
            return self._truncate_output(
                "Error: path is required for check_ignore operation"
            )
        try:
            self._validate_check_ignore_path(self.path)
            rels = self._validated_rel_paths(repo_root, self.path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        rel = rels[0]
        args = ["check-ignore", "-v", "--no-index", "--", rel]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args)
        if exit_code == 1:
            return self._with_mode(self._truncate_output(
                "verdict: not ignored (no matching rule)"
            ))
        if exit_code != 0:
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{stderr}"
            ))
        lines = [ln for ln in stdout.splitlines() if ln.strip()]
        if not lines:
            return self._with_mode(self._truncate_output(
                "Error: check-ignore exited 0 but printed no verbose rule; the "
                "matching rule could not be named, so no verdict is reported"
            ))
        rule_line = lines[0]
        source, _linenum, pattern = self._split_ignore_rule(rule_line)
        if not pattern:
            return self._with_mode(self._truncate_output(
                "Error: check-ignore printed a rule line that could not be "
                "parsed, so no verdict is reported: " + rule_line
            ))
        verdict = (
            "verdict: re-included (negated rule)" if pattern.startswith("!")
            else "verdict: ignored"
        )
        header = "source: " + _derive_source_label(
            "check_ignore", rule_source=source or None,
        )
        return self._with_mode(self._truncate_output(
            f"{verdict}\n{header}\nrule: {rule_line}"
        ))

    @staticmethod
    def _parse_worktree_porcelain(stdout: str) -> list:
        """Parse ``git worktree list --porcelain`` into an ordered list of dicts.

        Porcelain output is a sequence of blocks: a block OPENS with
        ``worktree <path>`` and carries one ``HEAD <sha>``, a ``branch
        refs/heads/<name>`` OR a bare ``detached`` marker, and optionally
        ``locked``/``prunable`` -- each of those two either bare (present, no
        reason recorded) or followed by a reason.  ``branch`` is reported as the
        SHORT branch name (``refs/heads/`` stripped), the way ``branch_list``
        reports it; a detached worktree reports no branch at all and is flagged.

        Anything before the first ``worktree <path>`` line, and any line this
        parser does not recognise, is ignored rather than guessed at: a block
        that is missing a field reports it as missing (``None``) and never
        inherits one from its neighbour.
        """
        entries = []
        current = None
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("worktree "):
                current = {
                    "path": line[len("worktree "):],
                    "head": None,
                    "branch": None,
                    "detached": False,
                    "locked": None,
                    "prunable": None,
                }
                entries.append(current)
                continue
            if current is None:
                continue
            if line.startswith("HEAD "):
                current["head"] = line[len("HEAD "):]
            elif line.startswith("branch "):
                ref = line[len("branch "):]
                prefix = "refs/heads/"
                current["branch"] = (
                    ref[len(prefix):] if ref.startswith(prefix) else ref
                )
            elif line == "detached" or line.startswith("detached "):
                current["detached"] = True
                current["branch"] = None
            elif line == "locked":
                current["locked"] = ""
            elif line.startswith("locked "):
                current["locked"] = line[len("locked "):]
            elif line == "prunable":
                current["prunable"] = ""
            elif line.startswith("prunable "):
                current["prunable"] = line[len("prunable "):]
        return entries

    @staticmethod
    def _render_worktree_entry(entry: dict) -> list:
        """Render ONE parsed worktree block as labelled ``key: value`` lines.

        ``branch`` is a short branch name, ``none (detached)`` for a detached
        worktree, or ``none`` when the block named no branch and was not marked
        detached.  ``locked`` is ``false`` / ``true`` / ``true (<reason>)``.
        ``prunable`` is ``none``, ``yes`` (marked prunable with no reason) or
        the reason git gave.  Each line is labelled, so a caller never has to
        count fields to find one.
        """
        head = entry.get("head") or "unknown"
        branch = entry.get("branch")
        if branch:
            branch_field = branch
        elif entry.get("detached"):
            branch_field = "none (detached)"
        else:
            branch_field = "none"
        locked = entry.get("locked")
        if locked is None:
            locked_field = "false"
        elif locked == "":
            locked_field = "true"
        else:
            locked_field = f"true ({locked})"
        prunable = entry.get("prunable")
        if prunable is None:
            prunable_field = "none"
        elif prunable == "":
            prunable_field = "yes"
        else:
            prunable_field = prunable
        return [
            f"- path: {entry.get('path', '')}",
            f"  head: {head}",
            f"  branch: {branch_field}",
            f"  locked: {locked_field}",
            f"  prunable: {prunable_field}",
        ]

    def _git_worktree_list(self, repo_root: Path) -> str:
        """List every worktree of the repository.

        Fixed argv: ``worktree list --porcelain`` -- no agent-supplied flag ever
        reaches git, and the operation takes no arguments at all.  The porcelain
        form is used (not the aligned human table) because the aligned form is
        padded to the longest path and cannot be parsed reliably.

        A non-zero exit is returned as git's stderr, never a silent empty list.
        An exit 0 that names no worktree is reported as an ``Error:`` -- an
        empty listing would otherwise look exactly like a repository with no
        worktrees, which cannot happen for a repo this tool reached.
        """
        args = ["worktree", "list", "--porcelain"]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args)
        if exit_code != 0:
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{stderr}"
            ))
        entries = self._parse_worktree_porcelain(stdout)
        if not entries:
            return self._with_mode(self._truncate_output(
                "Error: worktree list exited 0 but reported no worktrees"
            ))
        lines = [f"worktrees: {len(entries)}"]
        for entry in entries:
            lines.extend(self._render_worktree_entry(entry))
        return self._with_mode(self._truncate_output("\n".join(lines)))

# Backward-compatible alias: legacy code, imports and tests reference the old
# class name; the canonical identifier is now ``GitReadTool`` with the stable
# tool name ``git_read``.
GitInfoTool = GitReadTool

#: The read tool's OWN declared fields -- its user-facing surface minus the
#: ``ToolBase`` plumbing (session_id, effective_permissions, token_limit, ...).
#: ``model_fields_set`` mixes the two together (plumbing is injected by
#: ``ToolExecutor`` and also recorded there), so the unhonoured-argument check
#: must be intersected with this set or every real call would be refused.
_GIT_READ_OWN_FIELDS = (
    frozenset(GitReadTool.model_fields) - frozenset(ToolBase.model_fields)
)
