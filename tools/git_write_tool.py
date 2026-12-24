# tools/git_write_tool.py
import json
import os
import re
import logging
import subprocess
from typing import Any, ClassVar, Literal, Optional, List, Union
from pathlib import Path
from pydantic import Field
from .git_info_tool import GitReadTool, GitSpawnError, resolve_git_execution_mode
from thoughtmachine.git_auth_env import ASKPASS_SECRET_ENV
from .host_resource_policy import load_workspace_config
from agent.config.defaults import ALLOWED_GIT_PROTOCOLS
from security.permission_axis import (
    DISPOSITION_ALLOW,
    DISPOSITION_PROMPT,
    POLICY_ASK,
    InvalidPermissionError,
    needs_prompt,
    parse_permission,
)

logger = logging.getLogger(__name__)

# Branch-name allowlist used by _validate_branch_name (letters, digits, dots,
# slashes, underscores, hyphens only).
_BRANCH_NAME_RE = re.compile(r'^[A-Za-z0-9._/\-]+$')

# Detached-HEAD refusal. ``git rev-parse --abbrev-ref HEAD`` reports the
# literal string "HEAD" when HEAD is detached. "HEAD" is a *valid* ref and is
# NOT in ``_PROTECTED_BRANCHES``, so the commit gates below would otherwise
# treat a detached HEAD as an unprotected branch and permit the commit
# (fail-OPEN). A detached HEAD is not on a branch: both commit gates refuse.
_DETACHED_HEAD_ERROR = (
    "Error: refusing to commit: the workspace HEAD is detached "
    "(not on a branch); check out a branch before committing"
)

# Branches ``branch_delete`` refuses outright, whatever the force flag says:
# the shared integration/primary branches are not a lane's to remove. Narrower
# than ``_PROTECTED_BRANCHES`` on purpose (no ``master``), because deletion is a
# different risk from committing on a shared branch.
_BRANCH_DELETE_PROTECTED: tuple = ("dev", "main")

# The ``git`` ENTRIES whose ``allow`` policy lets a WRITE call through: the
# two commit entries (see ``security.resource_catalog.ENTRY_VOCAB['git']``).
# The entries are INDEPENDENT -- ``read`` and ``push`` never authorize a
# commit, and neither commit entry implies the other.
_GIT_WRITE_ENTRIES: tuple = (
    "commit_on_feature_branches",
    "commit_all_branches",
)

# Per-OPERATION ``git`` ENTRY: the ONE entry each write operation SPENDS.
# The table is the op-specific form of the retired "one flat git:write
# requirement for every verb" model:
#
# * ``push``            -> ``push`` (its own entry; never granted by a commit
#                          entry, and never granted by the ``write`` level);
# * ``clone``/``fetch``/``pull`` -> ``read`` (they read a remote);
# * ``init`` / ``branch_delete`` / ``worktree_remove`` -> ``commit_all_branches``:
#                          the STRONGER grant, because initialising a repository,
#                          deleting a ref or removing a worktree acts on state a
#                          feature-branch commit grant does not cover;
# * every other write   -> ``commit_on_feature_branches`` (the NARROWER entry:
#                          adopting a work branch, staging, committing...).  The
#                          feature-branch-ONLY restriction of that entry is
#                          enforced tool-side at execute() time (the current
#                          branch is read then, see
#                          ``_git_write_restricted_to_feature_branch``), which
#                          is why the branch-type decision never has to be made
#                          at the outer gate (design 10.2: no cross-entry
#                          implication, the tool declares the narrower entry).
_GIT_OP_STRONG_ENTRY: dict = {
    "clone": "read",
    "fetch": "read",
    "pull": "read",
    "push": "push",
    "init": "commit_all_branches",
    "branch_delete": "commit_all_branches",
    "worktree_remove": "commit_all_branches",
}

# Ops PINNED EXPLICITLY to the NARROWER feature-branch entry. They would
# otherwise reach it only through ``_GIT_OP_DEFAULT_ENTRY``; the pin makes the
# classification explicit so a later addition to ``_GIT_OP_STRONG_ENTRY``
# cannot silently move them onto the shared all-branches grain.
# ``worktree_add`` creates a NEW worktree at its OWN path on a branch that is
# not checked out anywhere else: it is feature-branch-class, exactly like the
# feature-branch commit it exists to make possible, so a
# ``write_on_feature_branch`` session must be able to reach it.
_GIT_OP_FEATURE_BRANCH_ENTRY: dict = {
    "worktree_add": "commit_on_feature_branches",
}

# The DEFAULT entry for every other write op (the narrower commit entry).
_GIT_OP_DEFAULT_ENTRY: str = "commit_on_feature_branches"

# Which entries AUTHORIZE a call that spends a given entry.  A grant on a
# STRONGER entry authorizes a weaker spend (``commit_all_branches`` authorizes
# a feature-branch commit), NEVER the other way around, and ``push`` is
# authorized by ``push`` alone (no commit entry implies it).
_GIT_ENTRY_AUTHORIZERS: dict = {
    "read": ("read",),
    "push": ("push",),
    "commit_on_feature_branches": (
        "commit_on_feature_branches",
        "commit_all_branches",
    ),
    "commit_all_branches": ("commit_all_branches",),
}

# Refusal when a commit would have to run WITHOUT any resolvable identity. The
# tool never invents a fallback and never falls back to an operator/agent
# identity: a commit attributed to the wrong author is worse than a refused
# commit, because the wrong attribution is silent and permanent. New workspaces
# are SEEDED with ``workspace_capabilities.DEFAULT_GIT_IDENTITY`` so this
# refusal is not the out-of-the-box path; the message names only what the agent
# can actually do, which is nothing but ask: it cannot write the vault-side
# workspace config (operator-owned) and it never writes ``.git/config``.
_NO_GIT_IDENTITY_ERROR = (
    "Cannot commit: no git identity is configured for this workspace and git "
    "resolved none. The agent cannot set one: the workspace config is "
    "operator-owned and this tool never writes `.git/config` or invents an "
    "author. Ask the operator to set the workspace's `git_identity` (name and "
    "email), then retry the commit."
)

# git's own wording when it cannot resolve an author/committer identity, matched
# case-insensitively against a FAILED commit's output. Detection is deliberately
# post-hoc rather than a ``git config --get user.name/email`` probe: the probe
# would refuse commits git itself accepts (auto-detected ``user@host``, the
# ``EMAIL``/``GIT_AUTHOR_EMAIL`` env fallbacks, ``includeIf`` and ``-c`` config
# outside the probe's view) -- a false refusal, and an extra subprocess on every
# commit. Here a miss can only ever surface git's native message.
_MISSING_IDENTITY_MARKERS = (
    "please tell me who you are",
    "unable to auto-detect email address",
    "author identity unknown",
    "committer identity unknown",
    "empty ident name",
)

# Ambient identity environment variables, per label, in the order they are
# consulted. These are git's OWN documented identity sources
# (``GIT_AUTHOR_*`` outranks every config file for the author,
# ``GIT_COMMITTER_*`` for the committer). They are read ONLY when the workspace
# ``git_identity`` is blank, and only as a source the operator/spawner provided
# explicitly -- no identity is ever invented from the host account, the system
# user or the repository.
_AMBIENT_IDENTITY_ENV = (
    ("name", ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")),
    ("email", ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL")),
)

# Characters git rejects (or silently mangles) inside an ident.
_IDENTITY_FORBIDDEN_CHARS = "\r\n\x00<>"

# --- Lane-isolation gates ----------------------------------------------------

# Gate 1 (commit): how many residual dirty paths a commit response LISTS. The
# count is always exact; only the path list is capped, so a large dirty tree
# cannot blow the response budget.
_RESIDUAL_DIRTY_CAP = 20

# Gate 2 (checkout/branch_create in the PRIMARY worktree): the remedy every
# refusal names verbatim, so the caller can copy it.
_LANE_WORKTREE_REMEDY = "worktree_add path=.worktrees/<lane> branch=<branch>"

# The workspace's mount path INSIDE the git execution container. ``git worktree
# list --porcelain`` reports worktree paths relative to THIS namespace in
# container mode, while ``repo_root`` is always a HOST path (the backend
# reverse-maps it at ``_git_repo_root``). Gate 2 compares the two through
# ``_worktree_path_aliases``; it is never a bare string comparison.
_CONTAINER_WORKSPACE_MOUNT = "/workspace"


def _ambient_git_identity(environ=None) -> Optional[dict]:
    """Return the ambient ``{"name", "email"}`` identity, or ``None``.

    Reads the documented git identity environment variables only (see
    ``_AMBIENT_IDENTITY_ENV``). A label counts as provided only when its value
    is non-blank after stripping; a missing, blank or unusable value means "not
    provided" and the WHOLE pair is ``None`` -- there is no per-label mixture,
    because half an identity is exactly the wrong attribution this guards
    against. A value carrying an ident-forbidden character is ignored rather
    than refused: the environment is ambient, so the commit keeps the
    pre-existing behaviour (no pins, git's own resolution, and the clean
    ``_NO_GIT_IDENTITY_ERROR`` refusal when git itself cannot resolve one).
    """
    env = os.environ if environ is None else environ
    identity = {}
    for label, names in _AMBIENT_IDENTITY_ENV:
        for name in names:
            value = (env.get(name) or "").strip()
            if value:
                if any(ch in value for ch in _IDENTITY_FORBIDDEN_CHARS):
                    return None
                identity[label] = value
                break
        else:
            return None
    return identity


class GitWriteTool(GitReadTool):
    """
    Git write operations tool (commit, init, clone, push, branch_create,
    branch_delete, checkout, stage, unstage, worktree_add, worktree_remove,
    stash_push, stash_pop, stash_drop, restore_path).
    Every write is gated (fail closed) on the effective session git
    permission (the effective ``git`` grain, session x workspace, injected by
    the ToolExecutor) being write-capable (``write``, ``full`` or
    ``write_on_feature_branch``) or ``ask`` (the outer ask gate having run),
    and on the agent's ask policy enforced by the ToolExecutor / security
    gate. The gate is governed SOLELY by ``effective_permissions``; the
    legacy ``agent_config['session_permissions']`` field is NEVER consulted
    as a grant source. The
    read surface (status, diff, diff_cached, log, branch, branch_list, show,
    remote, blame, config) lives in ``GitReadTool`` (tools/git_info_tool.py);
    this subclass inherits the hardened execution backends, path validation,
    the per-call execution-mode
    trailer, and adds the write dispatch.
    Parameters:
        working_dir: repository root (defaults to workspace root).
        file_path: single path or list of paths, used by stage, unstage,
            restore_path and commit (selective commit; always required, never
            ``-A``).
        branch: branch name for branch_create, branch_delete, checkout and
            push.
        message: commit message (required for commit).
        clone_url / clone_target: remote URL and target directory for clone.
        expected_branch: OPTIONAL commit guard -- the branch the caller
            expects to be checked out. When supplied, the CURRENT branch is
            read at commit time and a different branch REFUSES the commit
            before anything is staged (nothing staged, no commit created, and
            the message names both branches plus the remedy). Omitted
            (default) or blank leaves commit behaviour unchanged. A current
            branch that cannot be read is a refusal, never a
            default-to-allow. Inert for every other operation.
    Commit author identity: the OPTIONAL workspace config key
        ``git_identity: {"name": ..., "email": ...}`` is pinned on every
        commit as ``-c user.name=... -c user.email=...``. Per label: an ABSENT
        key or a PRESENT-but-blank STRING counts as absent (new workspaces are
        seeded with ``{"name": "", "email": ""}`` so the UI has a key to
        edit, and that seed must never block a commit) -- nothing is pinned in
        that case and git's own resolution decides; a PRESENT value of the
        wrong TYPE is malformed and REFUSES the commit (it must never fall
        through to an identity the config did not name). It is read from the
        workspace config only (never from agent input), applied to that one
        invocation only (nothing is written to ``.git/config``), and never
        defaulted: when git itself rejects the commit for want of an identity,
        the caller gets ``_NO_GIT_IDENTITY_ERROR`` (remedies named) instead of
        git's own advice block. No identity probe subprocess is issued, so git's
        native resolution (repo-local, global, env, auto-detection) is what
        decides -- the tool only ever re-words git's own refusal.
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
    name: ClassVar[str] = "git_write"

    # Branches on which a ``write_on_feature_branch`` session may never
    # commit. Shared by the commit-time feature-branch restriction, so the
    # protected set stays in one place.
    _PROTECTED_BRANCHES: ClassVar[tuple] = ("dev", "master", "main")

    @classmethod
    def _op_git_entry(cls, op: str) -> str:
        """The ONE ``git`` entry the given operation SPENDS.

        See ``_GIT_OP_STRONG_ENTRY`` / ``_GIT_OP_DEFAULT_ENTRY``: ``push``
        spends ``push``, ``clone``/``fetch``/``pull`` spend ``read``,
        ``init``, ``branch_delete`` and ``worktree_remove`` spend
        ``commit_all_branches`` (the STRONGER grant), and every other write
        op spends
        ``commit_on_feature_branches`` (whose branch restriction is enforced
        tool-side).
        """
        if not isinstance(op, str):
            return _GIT_OP_DEFAULT_ENTRY
        return _GIT_OP_STRONG_ENTRY.get(
            op,
            _GIT_OP_FEATURE_BRANCH_ENTRY.get(op, _GIT_OP_DEFAULT_ENTRY),
        )

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        """Return the ``resource:entry`` requirements of one git operation.

        Each requirement names ONE entry of ``security.resource_catalog.ENTRY_VOCAB``,
        and the entry is chosen PER OPERATION (``_op_git_entry``):

        * ``push``  -> ``git:push`` + ``filesystem:write`` + ``network:use``
        * ``clone`` -> ``git:read`` + ``filesystem:write`` + ``network:use``
          (a clone reads a remote and writes the new tree)
        * ``fetch``/``pull`` -> ``git:read`` + ``network:use``
        * ``init`` / ``branch_delete`` / ``worktree_remove`` ->
          ``git:commit_all_branches`` + ``filesystem:write`` (the STRONGER
          grant: a ``write_on_feature_branch`` session may not initialise a
          repository, delete a branch or remove a worktree)
        * every other write (``commit``, ``branch_create``,
          ``checkout``, ``stage``, ``unstage``, ``worktree_add``, ``stash_*``,
          ``restore_path``) -> ``git:commit_on_feature_branches`` +
          ``filesystem:write``.  The NARROWER entry is declared because the
          feature-branch restriction is enforced tool-side at execute() time
          (``_git_write_restricted_to_feature_branch``); the branch type is not
          knowable at the outer gate, and proclaiming the stronger entry there
          would deny a ``write_on_feature_branch`` session the feature-branch
          commit it WAS granted.
        * no params at all -> the three non-push git entries (the exact expansion
          of the old ``git:write`` requirement; ``push`` was never granted by it).
        """
        if not params:
            return ["git:read", "git:commit_on_feature_branches",
                    "git:commit_all_branches"]
        op = params.get("operation", "")
        entry = cls._op_git_entry(op)
        if entry == "read":
            if op == "clone":
                return ["git:read", "filesystem:write", "network:use"]
            return ["git:read", "network:use"]
        if entry == "push":
            return ["git:push", "filesystem:write", "network:use"]
        return [f"git:{entry}", "filesystem:write"]

    @classmethod
    def _legal_operations(cls) -> tuple[str, ...]:
        """The CLOSED set of legal ``operation`` values, read off the field.

        Read from the ``Literal[...]`` annotation rather than a second
        hand-kept tuple, so the enumeration cannot drift from the values the
        model actually accepts (pydantic refuses anything else before the
        gate).  An unreadable annotation returns ``()``, which makes
        :meth:`get_required_category_variants` fall back to the params-less
        union -- FAIL-CLOSED.
        """
        from typing import get_args

        field = cls.model_fields.get("operation")
        annotation = getattr(field, "annotation", None)
        return tuple(
            value for value in get_args(annotation) if isinstance(value, str)
        )

    @classmethod
    def get_required_category_variants(
        cls, params: dict | None = None
    ) -> list[list[str]]:
        """One requirement set per legal ``operation``, deduplicated.

        The params-less probe (:meth:`get_required_categories` with no params)
        returns the UNION of the three non-push git entries, and
        ``check_required_categories`` ANDs it -- so a
        ``write_on_feature_branch`` session (``commit_on_feature_branches``
        allowed, ``commit_all_branches`` denied) fails that union and a caller
        that filters by category strips GitWriteTool entirely, including the
        feature-branch commit the session WAS granted.  Enumerating the CLOSED
        operation set answers the question such a caller actually asks: "can
        this tool do ANYTHING at all under this session?".

        The per-operation requirements come from :meth:`get_required_categories`
        itself, so the op -> entry table stays in ONE place.  The stronger
        entries still appear here exactly where they are spent (``push``;
        ``init`` / ``branch_delete`` / ``worktree_remove``), which is why a
        session without them keeps the tool only for as long as it keeps a
        weaker operation -- and a session with no write grain at all keeps
        none, so the tool is still removed.

        ``params`` is ignored (signature parity only): a variant list IS the
        enumeration of parameter shapes.
        """
        variants: list[list[str]] = []
        seen: set[tuple[str, ...]] = set()
        for operation in cls._legal_operations():
            categories = tuple(cls.get_required_categories({"operation": operation}))
            if categories in seen:
                continue
            seen.add(categories)
            variants.append(list(categories))
        if not variants:
            return super().get_required_category_variants(params)
        return variants

    def _required_git_entry(self) -> str:
        """The ONE ``git`` ENTRY this WRITE call spends.

        Same convention as :meth:`get_required_categories` (this override IS
        that table reduced to its single ``git`` requirement): ``push`` ->
        ``push``, ``clone``/``fetch``/``pull`` -> ``read``,
        ``init``/``branch_delete``/``worktree_remove`` ->
        ``commit_all_branches``, every other write ->
        ``commit_on_feature_branches``.  The in-tool re-check of
        the inherited exec paths therefore asks exactly the entry the outer
        gate asked for, never the retired ``git:write`` spelling (which is
        pinned to ``commit_on_feature_branches`` whatever the operation is).
        """
        categories = type(self).get_required_categories(
            {"operation": self.operation, "expected_branch": self.expected_branch}
        )
        for category in categories:
            if isinstance(category, str) and category.startswith("git:"):
                return category.split(":", 1)[1]
        return type(self)._op_git_entry(self.operation)

    tool: Literal["GitWriteTool"] = "GitWriteTool"

    # Deliberately NOT exposed on the WRITE surface (design §C, §E6): fetch,
    # reset, clean, config, cherry-pick, rebase, and any ref/branch deletion.
    # The READ surface likewise exposes no C-list op, except the pre-existing
    # READ-ONLY `config` inspection op (git config --list / --get), which
    # cannot mutate config. Policy for a future delete op (§E4): it MUST
    # refuse to delete a checked-out or protected branch AND require explicit
    # confirmation for a non-merged ref.
    #
    # ``push`` IS exposed, under credential design Decision 1: the credential
    # travels through the ENVIRONMENT (GIT_ASKPASS + GIT_CONFIG_COUNT, see
    # thoughtmachine/git_auth_env.py and thoughtmachine/git_askpass.sh), never
    # through ``-c http.extraheader``, so argv stays credential-free and
    # ``/proc``-safe. It is narrowed to ``git push origin <branch>``: the
    # remote is fixed, refspecs and force are refused, and a protected branch
    # is never pushed.
    operation: Literal[
        "commit", "init", "clone", "push", "branch_create", "branch_delete",
        "checkout", "stage", "unstage", "worktree_add", "worktree_remove",
        "stash_push", "stash_pop", "stash_drop", "restore_path",
    ] = Field(
        description="Git write operation to perform: commit, init, clone, "
        "push, branch_create, branch_delete, checkout, stage, unstage, "
        "worktree_add, worktree_remove, stash_push, stash_pop, stash_drop, "
        "restore_path"
    )

    force: bool = Field(
        default=False,
        description="Force a destructive operation. worktree_remove refuses a "
        "locked worktree or one with local changes unless this is true (maps "
        "to git worktree remove --force). branch_delete refuses a branch that "
        "is not merged into dev unless this is true (maps to git branch -D "
        "instead of the safe -d). Inert for every other operation: push "
        "refuses force=True outright, because a force-push rewrites shared "
        "history that other checkouts may already have."
    )

    paths: Optional[List[str]] = Field(
        default=None,
        description="Optional path list for stash_push: only the named "
        "pathspecs are stashed (git stash push -m <msg> -- <paths>). When "
        "omitted, file_path is used as the path scope; when both are "
        "omitted, git's default tracked-file stash is used (never -a/-u)."
    )

    index: int = Field(
        default=0,
        description="Stash index for stash_pop (git stash pop stash@{index}) "
        "and stash_drop (git stash drop stash@{index}). Must be a "
        "non-negative integer; default 0 is the most recent stash."
    )

    base: Optional[str] = Field(
        default=None,
        description="Base ref for branch_create. The ref is resolved to an "
        "immutable commit SHA (git rev-parse --verify <base>^{commit}) before "
        "the branch is created. None (default) pins the branch to the "
        "WORKSPACE checkout HEAD -- never the gitdir HEAD."
    )

    expected_branch: Optional[str] = Field(
        default=None,
        description="OPTIONAL commit guard: the branch the caller expects to "
        "be checked out. When supplied, the current branch is read at commit "
        "time and a different branch refuses the commit before anything is "
        "staged -- the index and HEAD are left untouched and the refusal "
        "names both branch names and the remedy. Omitted (default) or blank "
        "leaves commit behaviour unchanged. A current branch that cannot be "
        "read is a refusal (fail closed), never a default-to-allow. Inert for "
        "every other operation."
    )

    refuse_if_dirty: bool = Field(
        default=False,
        description="commit only: refuse the commit when THIS checkout still "
        "has modified or untracked paths outside the named file_path(s) -- the "
        "residual dirty set, scoped to the commit's own working_dir. The "
        "refusal names those paths, and nothing is staged and no commit is "
        "created. Default false: the commit proceeds and the residual dirty "
        "set is still reported (exact count plus a capped path list). Inert "
        "for every other operation."
    )

    detached_inspection: bool = Field(
        default=False,
        description="worktree_add only: explicitly request a DETACHED "
        "inspection checkout. worktree_add without branch= is refused by "
        "default, because a branchless worktree is created detached and can "
        "neither be committed nor pushed from; set this true to acknowledge "
        "that the worktree is for read-only inspection. Inert for every other "
        "operation."
    )

    def _flag_gate_error(self) -> str:
        """Return the git permission denial message (fail-closed gate)."""
        return 'Error: git:write denied: session git_write permission is not "write"'

    def _git_entry_policies(self) -> dict:
        """Return the canonical ``git`` ENTRY MAP for this session.

        THE single reader of the effective ``git`` grant for every gate in
        this tool: the stored value may be a legacy scalar (``"write"``,
        ``"write_on_feature_branch"``, ``"ask"`` ...) or the canonical entry
        map, and both are read through
        :func:`security.resource_catalog.normalize_session_grant`, so a
        stored grant can never be read two different ways.

        An ABSENT effective ``git`` grant returns ``{}`` (no grant at all --
        deny everywhere); an unreadable value normalizes to an explicit deny
        on every entry.
        """
        from security.resource_catalog import normalize_session_grant

        effective = self.effective_permissions or {}
        git = effective.get("git")
        if git is None:
            return {}
        return normalize_session_grant("git", git)

    def _git_write_allowed(self) -> bool:
        """Fail-closed check that this write call may proceed.

        True when the ONE entry this write spends (the two commit entries in
        ``_GIT_WRITE_ENTRIES``) carries either policy:
        - ``allow`` -- the grant is the commit itself;
        - ``ask`` -- the outer ToolExecutor gate already prompted and
          approved this call.

        The check is ENTRY-SCOPED: the grant is read through
        ``normalize_session_grant`` and only the COMMIT entries are
        consulted, so an ``ask`` sitting on an unrelated entry (a bare legacy
        ``git: "ask"`` expands to ``{read: ask}`` and nothing else) never
        authorizes a write.

        The gate is governed SOLELY by ``effective_permissions`` (session x
        workspace, injected by the ToolExecutor); the legacy
        ``agent_config['session_permissions']`` field is NEVER consulted. An
        absent effective grant fails closed with the existing denial text.

        A ``write_on_feature_branch`` grant passes this gate (the outer
        category gate admits it too); the feature-branch-only restriction
        is enforced separately at commit time (see
        ``_git_write_restricted_to_feature_branch``).
        """
        entries = self._git_entry_policies()
        # OP-SPECIFIC: the check asks the entry THIS operation spends (push ->
        # push, init/branch_delete/worktree_remove -> commit_all_branches,
        # every other write -> commit_on_feature_branches) plus any entry STRONGER
        # than it.  A ``push`` or ``read`` entry never authorizes a commit, and
        # the feature-branch commit entry never authorizes a branch delete or a
        # worktree removal.
        spent = self._required_git_entry()
        authorizers = _GIT_ENTRY_AUTHORIZERS.get(spent, (spent,))
        # ``ask`` on the SAME entry defers to the outer ToolExecutor gate,
        # which already prompted the user and approved this call; an ``ask``
        # on any OTHER entry settles nothing here.
        return any(
            entries.get(entry) in ("allow", "ask")
            for entry in authorizers
        )

    def _git_write_restricted_to_feature_branch(self) -> bool:
        """True when this write call is governed by the
        ``write_on_feature_branch`` effective grant.

        The gate is governed SOLELY by ``effective_permissions`` (session x
        workspace, injected by the ToolExecutor); the legacy
        ``agent_config['session_permissions']`` field is NEVER consulted. An
        absent effective grant fails closed (returns False).

        ``write`` / ``full`` / ``ask`` grants are never branch-restricted by
        this tool: an effective ``git`` level that is present but not
        ``write_on_feature_branch`` is authoritative and returns False.
        """
        entries = self._git_entry_policies()
        if not entries:
            return False
        # The branch restriction is the feature-branch commit WITHOUT the
        # any-branch commit: an any-branch grant is never restricted.
        return (
            entries.get("commit_on_feature_branches") == "allow"
            and entries.get("commit_all_branches") != "allow"
        )

    def _filesystem_write_allowed(self) -> bool:
        """Fail-closed check that this write call carries a write-capable
        effective ``filesystem`` grain.

        A git write mutates the working tree, so it additionally requires an
        effective ``filesystem`` disposition that permits ``filesystem:write``.
        This is a SECONDARY check on top of the outer ToolExecutor gate, so it
        reads the TRI-STATE disposition
        (:func:`security.permission_axis.needs_prompt`): ``allow`` passes,
        ``prompt`` passes (the outer gate already prompted and approved the
        call, and the effective value still reads as the ``ask`` pair), and
        only ``deny`` refuses -- an ``allow`` policy whose granted level sits
        below ``write`` is a deny, not a prompt.

        The gate is governed SOLELY by ``effective_permissions``; a missing,
        ``read``, ``banned`` or unparseable filesystem grant fails closed.
        """
        from security.resource_catalog import normalize_session_grant

        effective = self.effective_permissions or {}
        fs = effective.get("filesystem")
        if fs is None:
            return False
        entries = normalize_session_grant("filesystem", fs)
        # ``allow`` writes; ``ask`` defers to the outer gate, which already
        # prompted and approved this call; ``deny`` (and an absent write
        # entry) refuses.
        return entries.get("write", "deny") in ("allow", "ask")

    def _network_ask_defers(self, effective: dict) -> bool:
        """True when the effective ``network`` grant is an ``ask`` grant, which
        this secondary check DEFERS to the outer ToolExecutor gate.

        Reads the S2 two-axis pair rather than only the legacy flat scalar: a
        grant whose policy is ``ask`` (``{'level': ..., 'policy': 'ask'}``), or
        whose granted level is the grain's own ``ask`` tier, defers -- exactly
        as the flat scalar ``"ask"`` did. A missing, banned, False or
        unparseable value fails CLOSED (returns False, so the atomic check
        runs and denies).
        """
        from security.resource_catalog import normalize_session_grant

        value = (effective or {}).get("network")
        if value is None:
            return False
        return (
            normalize_session_grant("network", value).get("use", "deny")
            == "ask"
        )

    def _filesystem_grain_gate_error(self) -> str:
        """Return the filesystem-grain denial message, naming the missing
        grain (``filesystem:write``) and the session's actual grain."""
        from security.resource_catalog import normalize_session_grant

        effective = self.effective_permissions or {}
        fs = effective.get("filesystem")
        if fs is None:
            label = "none"
        elif isinstance(fs, str):
            # Legacy scalar spelling: byte-identical to the historical label.
            label = fs.lower()
        else:
            # Entry map: name the ``filesystem:write`` entry's own policy.
            policy = normalize_session_grant("filesystem", fs).get(
                "write", "deny"
            )
            label = f"write={policy}"
        return (
            f"Error: git:write requires filesystem:write; "
            f"this session has filesystem:{label}"
        )

    def execute(self) -> str:
        # Reset per-call runtime state (tool instances may be reused).
        self._resource_manager = None
        self._resolved_workspace_path = None
        self._resolved_workspace_id = None
        self._last_execution_mode = None
        self._last_failure_reason = None
        self._commit_identity_config = None

        # git permission gate (fail closed): every write requires a
        # write-capable effective session git permission (the effective git
        # grain injected by the ToolExecutor; the legacy
        # agent_config['session_permissions'] field is never consulted).
        # Also enforced at the top of each _git_* write method as
        # defense-in-depth for direct callers.
        if not self._git_write_allowed():
            return self._flag_gate_error()

        # Filesystem grain binding (fail closed): a git write mutates the
        # working tree, so it additionally requires a write-capable effective
        # ``filesystem`` grain. This is an ADDITIONAL gate on top of the git
        # check above; it is enforced in execute() only (the _git_* methods
        # keep their git-only defense-in-depth gate for direct callers).
        if not self._filesystem_write_allowed():
            return self._filesystem_grain_gate_error()

        # Atomic permission re-check for network operations. An 'ask' grant
        # is NOT re-checked here: it defers to the ToolExecutor's outer gate,
        # which already prompted the user and approved this call, so the
        # effective permissions still carry the ask grant (as the S2 two-axis
        # pair, or the legacy flat scalar). Missing/banned/False stay
        # fail-closed (the atomic check runs and denies).
        operation = self.operation
        network_ops = {"clone", "push"}
        if operation in network_ops:
            effective = self.effective_permissions or {}
            if not self._network_ask_defers(effective):
                from security.security_gate import check_atomic_operation
                if not check_atomic_operation(
                    "network:outbound",
                    effective,
                    "GitWriteTool",
                    f"{operation} on remote"
                ):
                    return json.dumps({"error": f"Atomic permission check failed: network:outbound required for {operation}"})
            # Protocol allowlist pre-validation before any git subprocess can
            # run (defense-in-depth; _git_clone re-validates).
            if operation == "clone":
                if not self.clone_url:
                    return "Error: clone_url is required for clone operation"
                try:
                    self._validate_clone_url(self.clone_url)
                except ValueError as e:
                    return self._truncate_output(f"Error: {e}")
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
                            "GitWriteTool falling back to deprecated AgentConfig.workspace_path")
                if ws_path:
                    repo_root = Path(ws_path).expanduser().resolve()
                else:
                    repo_root = Path.cwd()
            else:
                repo_root = Path.cwd()
            # Security: the git repository root must stay inside the
            # workspace.
            try:
                repo_root = self._validate_repo_root(repo_root)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            # init and clone target a directory that is not yet a git
            # repository, so they dispatch before _git_repo_root validation.
            if operation == "init":
                return self._git_init(repo_root)
            if operation == "clone":
                return self._git_clone(repo_root)
            # A repo_root that does not exist must be refused BY NAME, before
            # any git exec runs -- the same guard, and for the same reason, as
            # GitReadTool. The container backend's spawn fails for a missing
            # cwd (exit 127 with EMPTY stderr) and _git_run_indicates_missing_git
            # reads a bare 127 as "the git binary is absent", so a typo'd
            # directory would be reported as "git executable not available" --
            # blaming the git installation for the caller's bad path. Placed
            # after the init/clone dispatch, which legitimately targets a
            # directory that does not exist yet.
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
                # layer, never the binary -- the same refusal GitReadTool makes.
                return self._truncate_output(
                    f"git could not be started: {e}"
                )
            except (subprocess.TimeoutExpired, TimeoutError) as e:
                # A hung git binary is an availability failure, not a
                # "not a repository" condition.
                return self._truncate_output(f"git executable not available (timed out): {e}")
            except FileNotFoundError as e:
                # GitUnavailableError (raised by _git_repo_root when the git
                # binary is missing or unspawnable) subclasses
                # FileNotFoundError, so it lands here and is reported as an
                # availability failure rather than as "not a git repository".
                return self._truncate_output(f"git executable not available: {e}")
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
                    "GitWriteTool git execution mode: %s (operation=%s, workspace_id=%s)",
                    mode,
                    self.operation,
                    self._resolved_workspace_id or "none",
                )
                self._last_mode = mode
            # Record the effective execution mode for per-call reporting
            # (surfaced via _with_mode() on the new operation outputs).
            self._last_execution_mode = mode
            # Execute operation
            if self.operation == "commit":
                return self._git_commit(repo_root)
            elif self.operation == "branch_create":
                return self._git_branch_create(repo_root)
            elif self.operation == "branch_delete":
                return self._git_branch_delete(repo_root)
            elif self.operation == "checkout":
                return self._git_checkout(repo_root)
            elif self.operation == "stage":
                return self._git_stage(repo_root)
            elif self.operation == "unstage":
                return self._git_unstage(repo_root)
            elif self.operation == "worktree_add":
                return self._git_worktree_add(repo_root)
            elif self.operation == "worktree_remove":
                return self._git_worktree_remove(repo_root)
            elif self.operation == "stash_push":
                return self._git_stash_push(repo_root)
            elif self.operation == "push":
                return self._git_push(repo_root)
            elif self.operation == "stash_pop":
                return self._git_stash_pop(repo_root)
            elif self.operation == "stash_drop":
                return self._git_stash_drop(repo_root)
            elif self.operation == "restore_path":
                return self._git_restore_path(repo_root)
            else:
                return self._truncate_output(f"Unknown operation: {self.operation}")
        except Exception as e:
            if isinstance(e, (RuntimeError, PermissionError)):
                # Hard security errors (permission denials) are re-raised
                # instead of swallowing into a generic string.
                raise
            return self._truncate_output(f"Error executing git operation: {e}")

    def _is_detached_head(self, repo_root: Path) -> bool:
        """True when the workspace HEAD is detached (not on a branch).

        ``git rev-parse --abbrev-ref HEAD`` reports the literal string
        ``"HEAD"`` when HEAD is detached. "HEAD" is a *valid* ref and is NOT
        in ``_PROTECTED_BRANCHES``, so the branch-mutating entry points must
        refuse BEFORE issuing their argv. The parse mirrors the two
        pre-existing commit gates exactly (``.strip()`` then ``== "HEAD"``).
        A resolution failure returns False; the subsequent git call then
        surfaces the real error loudly rather than masking it behind a
        detached-HEAD refusal.
        """
        try:
            output = self._run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        except (RuntimeError, PermissionError):
            return False
        return (output or "").strip() == "HEAD"

    # --- Lane-isolation gate helpers ----------------------------------------

    def _dirty_paths(self, repo_root: Path) -> Optional[List[str]]:
        """Return this checkout's modified/untracked paths, or ``None``.

        ``git status --porcelain --untracked-files=all`` run in THIS checkout
        (``repo_root``), so the residual dirty set is always scoped to the
        operation's own working_dir: a sibling lane worktree's changes never
        appear. ``None`` means the tree state could NOT be read (non-zero
        exit), never an empty list -- which would falsely claim a clean tree.

        The probe is REPORTING ONLY, so it never raises: an unusable git
        backend (``_run_git_raw`` raises ``RuntimeError`` when no host policy
        / workspace binding / containerized-git workspace can be resolved) must
        not fail an otherwise-successful commit. Every such failure collapses
        into the same ``None``, which the two callers already render honestly
        -- ``_residual_dirty_report`` as ``UNKNOWN (...)`` and the
        ``refuse_if_dirty`` pre-check as its "state could not be read" refusal.
        """
        try:
            exit_code, stdout, _stderr = self._run_git_raw(
                repo_root,
                ["status", "--porcelain", "--untracked-files=all"],
                timeout=30,
            )
            if exit_code != 0:
                return None
            paths: List[str] = []
            for line in (stdout or "").splitlines():
                # Porcelain v1: XY<space><path>. Anything that is not such a
                # record is ignored rather than reported as a path.
                if len(line) < 4 or line[2] != " ":
                    continue
                raw = line[3:].strip()
                if " -> " in raw:  # rename/copy: report the NEW path
                    raw = raw.split(" -> ", 1)[1].strip()
                if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
                    raw = raw[1:-1]
                if raw:
                    paths.append(raw)
            return paths
        except Exception as e:
            logger.warning(
                "GitWriteTool: dirty-path probe failed (%s); reporting the "
                "residual dirty set as UNKNOWN",
                e,
            )
            return None

    @staticmethod
    def _capped_path_lines(paths: List[str]) -> List[str]:
        """Render ``paths`` as bullet lines, capped at ``_RESIDUAL_DIRTY_CAP``."""
        lines = [f"  - {p}" for p in paths[:_RESIDUAL_DIRTY_CAP]]
        hidden = len(paths) - _RESIDUAL_DIRTY_CAP
        if hidden > 0:
            lines.append(f"  - ... and {hidden} more")
        return lines

    def _residual_dirty_report(self, repo_root: Path, committed: set) -> str:
        """Gate 1 report: the residual dirty set of a successful commit.

        The count is EXACT; the path list is capped. ``committed`` holds the
        paths the commit itself named, so only what the commit LEFT BEHIND in
        this checkout is reported.
        """
        dirty = self._dirty_paths(repo_root)
        if dirty is None:
            return (
                "Residual dirty paths not in this commit: UNKNOWN "
                "(git status --porcelain failed in this checkout)"
            )
        residual = [p for p in dirty if p not in committed]
        lines = [f"Residual dirty paths not in this commit: {len(residual)}"]
        lines.extend(self._capped_path_lines(residual))
        return "\n".join(lines)

    def _primary_worktree_probe(self, repo_root: Path) -> tuple[Optional[str], str]:
        """Read ``git worktree list --porcelain``: ``(primary_root, why_failed)``.

        ``(root, "")``  -- the primary root was read, in the namespace of the
                           git backend that produced it: a HOST path in host
                           mode, the container mount (``/workspace...``) in
                           container mode. See ``_worktree_path_aliases``.
        ``(None, why)`` -- the checkout cannot be shown to be a lane worktree.
                           ``why`` is NON-EMPTY for EVERY failure: the probe
                           RAISED (execution backend unusable: no host-side git
                           policy / no workspace binding / no containerized git
                           workspace), git exited non-zero, or the output
                           carried no usable ``worktree <path>`` entry. The
                           exception NEVER propagates and NO failure is ever an
                           allow: the caller turns each one into a FAIL-CLOSED
                           refusal.
        """
        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root, ["worktree", "list", "--porcelain"], timeout=30
            )
        except Exception as e:  # backend unusable -> caller FAILS CLOSED
            logger.warning("worktree-list probe raised: %s", e)
            return None, str(e) or type(e).__name__
        if exit_code != 0:
            detail = (stderr or "").strip() or f"exit code {exit_code}"
            return None, f"git worktree list failed: {detail}"
        for line in (stdout or "").splitlines():
            if line.startswith("worktree "):
                primary = line[len("worktree "):].strip()
                if primary:
                    return primary, ""
        return None, "git worktree list printed no worktree entry"

    def _primary_worktree_root(self, repo_root: Path) -> Optional[str]:
        """Return the PRIMARY worktree root, or ``None`` when unreadable.

        ``git worktree list --porcelain`` lists the main worktree FIRST, so the
        first ``worktree <path>`` line is the primary root. Unreadable output
        yields ``None``; an unusable git backend also yields ``None`` here and
        NEVER raises -- ``_primary_worktree_refusal`` reads that failure through
        ``_primary_worktree_probe`` and refuses.
        """
        root, _backend_error = self._primary_worktree_probe(repo_root)
        return root

    def _worktree_path_aliases(self, path: str, container_mode: bool) -> List[str]:
        """Every namespace form of ``path`` that this call can compare against.

        ``git worktree list --porcelain`` prints worktree paths in the namespace
        of the git backend that ran it (the container mount ``/workspace...`` in
        container mode) while ``repo_root`` is always a HOST path. The two are
        therefore comparable only through an explicit mapping, which this helper
        supplies: the raw form PLUS the reverse-mapped form (container probe
        path -> host path) and the forward-mapped form (host path -> container
        path), so a match in EITHER direction is found.

        ``container_mode`` is passed IN, never re-resolved here: the mode is
        decided ONCE per call by ``_is_primary_worktree``, so a mid-comparison
        re-selection can never put the two sides in different namespaces.
        """
        raw = str(path).strip()
        aliases = [self._resolved_worktree_path(raw)]
        if not raw or not container_mode:
            return aliases
        if raw == _CONTAINER_WORKSPACE_MOUNT or raw.startswith(
            _CONTAINER_WORKSPACE_MOUNT + "/"
        ):
            # Reverse map: the probe reported a path inside the container
            # mount. ONLY a genuinely mount-shaped path is mapped --
            # ``_from_container_path`` falls back to ``<ws>/<path>`` for
            # anything else, which would turn a HOST path into a meaningless
            # path and silently re-open the gate.
            try:
                aliases.append(
                    self._resolved_worktree_path(str(self._from_container_path(raw)))
                )
            except Exception as e:  # unmappable -> the raw form still decides
                logger.warning("container-path reverse map failed: %s", e)
        # Forward map: the counterpart of a HOST path (``repo_root``) inside
        # the container mount. A path outside the workspace has no counterpart;
        # that is expected, not an error.
        try:
            aliases.append(self._resolved_worktree_path(self._to_container_path(raw)))
        except Exception:
            pass
        return aliases

    def _is_primary_worktree(self, probe_primary: str, repo_root: Path) -> bool:
        """True when the probe-reported primary root IS ``repo_root``.

        Both sides are expanded into every namespace form they have in this
        call's execution mode (see ``_worktree_path_aliases``), so a
        container-reported ``/workspace`` matches the HOST ``repo_root`` it
        belongs to, and a container ``repo_root`` matches a HOST primary path.
        """
        # ONCE per call: the namespace decision is taken here, from the same
        # predicate the git backend dispatches on, and threaded through BOTH
        # sides of the comparison.
        container_mode = self._use_container_mode()
        repo_aliases = set(self._worktree_path_aliases(str(repo_root), container_mode))
        return any(
            alias in repo_aliases
            for alias in self._worktree_path_aliases(probe_primary, container_mode)
        )

    def _primary_worktree_refusal(self, repo_root: Path, op_label: str) -> Optional[str]:
        """Gate 2: refuse a branch-moving op in the PRIMARY worktree.

        ``checkout`` and ``branch_create`` act on the branch of the tree they
        run in. In the PRIMARY worktree that tree is the shared checkout, so
        the refusal names the current branch and the remedy -- a lane worktree
        of the caller's own. A linked worktree IS a lane and is unaffected.

        FAIL CLOSED: a probe that raised, exited non-zero or printed no usable
        worktree entry proves nothing about WHICH tree this is, so it is
        REFUSED naming the probe failure -- never allowed.
        """
        primary, probe_failure = self._primary_worktree_probe(repo_root)
        if probe_failure or not primary:
            # FAIL CLOSED: the probe produced no primary root, so "this is a
            # lane worktree" cannot be established either. Refuse, name why,
            # offer the same remedy -- never allow and never raise.
            detail = probe_failure or "no worktree entry in the probe output"
            return self._truncate_output(
                f"Error: {op_label} refused: the worktree state could not be "
                f"read (worktree-list probe failed: {detail}), so this "
                "checkout cannot be shown to be a lane worktree of its own. "
                "Nothing was changed. Remedy: run it in a lane worktree of "
                f"its own -- {_LANE_WORKTREE_REMEDY} -- and pass "
                "working_dir=<that lane worktree path>."
            )
        if not self._is_primary_worktree(primary, repo_root):
            return None
        head = self._describe_head(repo_root)
        return self._truncate_output(
            f"Error: {op_label} is refused in the PRIMARY worktree "
            f"('{primary}'): this checkout is shared by every lane, so "
            f"{op_label} here moves the branch out from under the others. "
            f"Current state: {head}. Remedy: run it in a lane worktree of its "
            f"own -- {_LANE_WORKTREE_REMEDY} -- and pass working_dir=<that "
            "lane worktree path>."
        )

    @staticmethod
    def _validate_clone_url(clone_url: str) -> bool:
        """
        Validate that a clone URL uses an allowed transport.

        Returns ``True`` on success and raises ``ValueError`` (message
        ``Unsupported git protocol: <clone_url>``) otherwise.

        Rules:
        - ``https://``, ``http://``, ``git://`` and ``ssh://`` are allowed;
          scheme comparison is case-insensitive (RFC 3986).
        - scp-like ``user@host:path`` is allowed when no ``://`` scheme is
          present: the URL must contain ``@`` with a ``:`` after it and before
          any ``/``.
        - Empty strings and URLs with leading/trailing whitespace are rejected
          (whitespace is deliberately *not* stripped — a padded URL is a
          paste-injection red flag).
        - Anything else (``ext::`` transports, ``file://``, ``ftp://``, local
          paths, ...) is rejected.
        """
        if not clone_url or clone_url != clone_url.strip():
            raise ValueError(f"Unsupported git protocol: {clone_url}")

        # Scheme-based URLs. Only allowlisted schemes are permitted; the scheme
        # prefix is compared case-insensitively.
        if "://" in clone_url:
            scheme = clone_url.split("://", 1)[0] + "://"
            if scheme.lower() in ALLOWED_GIT_PROTOCOLS:
                return True
            raise ValueError(f"Unsupported git protocol: {clone_url}")

        # scp-like syntax: user@host:path. Only reached when no '://' scheme
        # was found, so 'https://user@host/repo.git' never hits this branch.
        at_index = clone_url.find("@")
        if at_index != -1:
            colon_index = clone_url.find(":", at_index)
            slash_index = clone_url.find("/")
            if colon_index != -1 and (slash_index == -1 or colon_index < slash_index):
                return True

        raise ValueError(f"Unsupported git protocol: {clone_url}")

    @staticmethod
    def _validate_branch_name(name: str) -> str:
        """Validate a branch name against the tool's safe-name allowlist.

        Only letters, digits, dots, slashes, underscores and hyphens are
        allowed; names must not start with '-' or '.', must not contain
        '..', '@{', whitespace or control characters. Returns the name
        unchanged on success; raises ``ValueError`` otherwise.
        """
        if (
            not isinstance(name, str)
            or not name
            or name != name.strip()
            or not _BRANCH_NAME_RE.match(name)
            or name.startswith(("-", "."))
            or ".." in name
            or "@{" in name
            or "--" in name
        ):
            raise ValueError(
                f"Invalid branch name: {name!r} - branch names may only contain "
                "letters, digits, dots, slashes, underscores and hyphens; must "
                "not start with '-' or '.', and must not contain '..', '@{', "
                "whitespace or control characters"
            )
        return name

    def _git_branch_create(self, repo_root: Path) -> str:
        """Create a new branch pinned to an immutable commit SHA.

        ``branch_create`` is CREATE-ONLY: it never moves the working-tree
        HEAD (that is ``checkout``'s job). The new branch is based on the
        WORKSPACE checkout HEAD by default, or on the caller's explicit
        ``base`` ref when supplied -- never on the gitdir HEAD (which may
        point elsewhere for an operator-managed worktree).

        The base is resolved to an immutable SHA via ``git rev-parse --verify
        <base>^{commit}`` BEFORE the branch is created, so the branch-creation
        argv always pins an explicit commit and never emits the bare ``git
        branch <name>`` form (which would follow whatever HEAD happens to be
        at create time).
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.branch:
            return "Error: branch is required for branch_create operation"
        try:
            name = self._validate_branch_name(self.branch)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")

        # Gate 2 (lane isolation): branch_create in the PRIMARY worktree is
        # refused. The primary tree is the shared checkout; creating branches
        # there invites a checkout that moves HEAD out from under every other
        # lane. Refused before any git subprocess runs. A linked worktree (a
        # lane) is unaffected.
        primary_refusal = self._primary_worktree_refusal(repo_root, "branch_create")
        if primary_refusal:
            return primary_refusal

        # Detached-HEAD gate (fail closed): creating a branch based on the
        # DEFAULT (workspace HEAD) is only meaningful on a branch. When HEAD
        # is detached, rev-parse would resolve the literal "HEAD" sha and
        # silently pin the new branch to a dangling commit -- refuse before
        # any git subprocess. An EXPLICIT base is honoured as-is.
        if self.base is None and self._is_detached_head(repo_root):
            return self._truncate_output(_DETACHED_HEAD_ERROR)

        # Resolve the base ref to an immutable SHA BEFORE creating the
        # branch. A caller-supplied base is validated BEFORE any git call so
        # an option-like value (e.g. a leading '-') can never reach
        # rev-parse/branch as a smuggled flag.
        if self.base is None:
            base_expr = "HEAD"
            resolve_args = ["rev-parse", "--verify", "HEAD^{commit}"]
        else:
            try:
                base_expr = self._validate_branch_name(self.base)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            if not self._is_valid_branch_ref(base_expr):
                return self._truncate_output(
                    f"Error: Invalid base ref: {base_expr!r}"
                )
            resolve_args = ["rev-parse", "--verify", f"{base_expr}^{{commit}}"]

        exit_code, stdout, stderr = self._run_git_raw(
            repo_root, resolve_args, timeout=30
        )
        if exit_code != 0:
            # LOUD and SPECIFIC: name the ref that failed to resolve, state what
            # that means, and say explicitly that NO fallback was used. A
            # branch is never silently based on dev/HEAD instead.
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{stderr}\n"
                f"Error: base ref {base_expr!r} did not resolve to a commit "
                "SHA; no branch was created and no fallback base (dev/HEAD) "
                "was used."
            ))
        sha = stdout.strip()
        if not sha:
            # Fail closed: never create a branch named after an empty start
            # point (rev-parse returned nothing despite exit_code == 0).
            return self._with_mode(self._truncate_output(
                "Error: could not resolve base ref to a commit SHA"
            ))

        output = self._run_git(repo_root, ["branch", name, sha])
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        return self._with_mode(self._truncate_output(
            f"Created branch '{name}' at {sha} (base: {base_expr}); "
            "working tree HEAD not moved \u2014 no checkout/switch was run, so "
            "the working tree and HEAD are untouched. Use checkout to switch."
        ))

    def _git_branch_delete(self, repo_root: Path) -> str:
        """Delete a branch (git branch -d <name>, or -D when forced).

        Every refusal happens BEFORE any deleting argv runs:

        * the git write gate, then a required, validated ``branch`` name;
        * a protected name (``_BRANCH_DELETE_PROTECTED``: dev, main) is never
          deleted;
        * the branch checked out in THIS workspace is never deleted -- git
          itself refuses ``branch -d <current>``, and the refusal is worded
          here rather than surfaced as a git error;
        * the branch must exist (resolved to a commit SHA first), so a typo is
          an explicit "does not exist" instead of a raw git complaint;
        * without ``force`` the branch must be MERGED into ``dev``
          (``merge-base --is-ancestor <sha> dev``). An exit 1 means "not
          merged": the branch is left in place and the caller is told to retry
          with force=true. Any other non-zero exit means the merge state could
          NOT be verified, which is also a refusal (fail closed) -- it is never
          read as "merged".

        With ``force`` the guard is skipped and git runs ``branch -D``.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.branch:
            return "Error: branch is required for branch_delete operation"
        try:
            name = self._validate_branch_name(self.branch)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if name in _BRANCH_DELETE_PROTECTED:
            return self._truncate_output(
                f"Error: refusing to delete protected branch '{name}' "
                f"(protected: {', '.join(_BRANCH_DELETE_PROTECTED)})"
            )
        # Never delete the branch this workspace has checked out: git refuses
        # it too, but only after a subprocess, and its wording names no remedy.
        head_exit, head_out, _head_err = self._run_git_raw(
            repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=30
        )
        if head_exit == 0 and (head_out or "").strip() == name:
            return self._truncate_output(
                f"Error: refusing to delete branch '{name}': it is the branch "
                "currently checked out in this workspace; check out another "
                "branch first"
            )
        sha, why = self._resolve_ref_sha(repo_root, f"refs/heads/{name}")
        if not sha:
            return self._truncate_output(
                f"Error: branch '{name}' does not exist ({why}); nothing was "
                "deleted"
            )
        if not self.force:
            merge_exit, _merge_out, merge_err = self._run_git_raw(
                repo_root,
                ["merge-base", "--is-ancestor", sha, "dev"],
                timeout=30,
            )
            if merge_exit == 1:
                return self._truncate_output(
                    f"Error: refusing to delete branch '{name}' ({sha}): it is "
                    "not merged into dev; retry with force=true (git branch "
                    "-D) if the commits are expendable"
                )
            if merge_exit != 0:
                return self._truncate_output(
                    f"Git command failed (exit code {merge_exit}):\n{merge_err}\n"
                    f"Error: could not verify that branch '{name}' is merged "
                    "into dev; nothing was deleted (retry with force=true to "
                    "skip the merge check)"
                )
        args = ["branch", "-D" if self.force else "-d", name]
        output = self._run_git(repo_root, args)
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        return self._with_mode(self._truncate_output(
            f"Deleted branch '{name}' ({sha})"
        ))

    def _git_checkout(self, repo_root: Path) -> str:
        """Check out an existing branch (git checkout <name>).

        A CLEAN switch makes git print nothing, so this operation used to
        return an EMPTY body while HEAD had in fact moved. The body therefore
        always reports the state BEFORE the switch, the branch now checked
        out, and the commit HEAD is expected to point at, and says so
        explicitly when that cannot be determined.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.branch:
            return "Error: branch is required for checkout operation"
        try:
            name = self._validate_branch_name(self.branch)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        # Gate 2 (lane isolation): checkout in the PRIMARY worktree is refused.
        # The primary tree is the shared checkout, so switching its branch moves
        # HEAD out from under every other lane. Refused before any git
        # subprocess runs (no state snapshot, no switch). A linked worktree (a
        # lane) is unaffected.
        primary_refusal = self._primary_worktree_refusal(repo_root, "checkout")
        if primary_refusal:
            return primary_refusal
        # Snapshot the PRE-switch state and resolve the target branch's commit
        # BEFORE the switch, so the checkout argv stays the LAST git command
        # this operation issues (the switch itself is never buried behind a
        # probe, and the previous state is still observable).
        previous = self._describe_head(repo_root)
        target_sha, target_note = self._resolve_ref_sha(repo_root, name)
        # No -b: only existing branches may be checked out (creating branches
        # is the branch_create operation). No '--' separator: the validated
        # name can never look like an option.
        output = self._run_git(repo_root, ["checkout", name])
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        lines = [f"Checked out '{name}'.", f"previous state: {previous}"]
        if target_sha:
            lines.append(
                f"now: branch '{name}', HEAD commit {target_sha}"
            )
        else:
            lines.append(
                f"now: branch '{name}' (git checkout reported success), but "
                f"the new HEAD commit could not be determined: {target_note}"
            )
        stdout_only = (output or "").strip()
        if stdout_only:
            lines.append(stdout_only)
        return self._with_mode(self._truncate_output("\n".join(lines)))

    def _describe_head(self, repo_root: Path) -> str:
        """Best-effort description of the workspace HEAD for reporting.

        Returns ``branch '<name>'`` on a branch, ``DETACHED at <sha>`` (or
        ``DETACHED (<reason>)``) when HEAD is detached, and an explicit
        ``UNKNOWN (...)`` string -- never a guess -- when it cannot be read.
        """
        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=30
            )
            ref = (stdout or "").strip()
            if exit_code != 0 or not ref:
                detail = (stderr or stdout or "").strip() or "no output from git"
                return f"UNKNOWN (HEAD ref could not be read: {detail})"
            if ref == "HEAD":
                sha, note = self._head_sha(repo_root)
                return f"DETACHED at {sha}" if sha else f"DETACHED ({note})"
            return f"branch '{ref}'"
        except Exception as e:  # backend unusable -> report UNKNOWN, never raise
            logger.warning("HEAD ref description raised: %s", e)
            return (
                "UNKNOWN (HEAD ref could not be read: "
                f"{str(e) or type(e).__name__})"
            )

    def _head_sha(self, repo_root: Path) -> tuple[str, str]:
        """Return ``(sha, "")`` for the workspace HEAD commit, else ``("", why)``."""
        return self._resolve_ref_sha(repo_root, "HEAD")

    def _resolve_ref_sha(self, repo_root: Path, ref: str) -> tuple[str, str]:
        """Resolve ``ref`` to a commit SHA; ``("", why)`` when it does not."""
        exit_code, stdout, stderr = self._run_git_raw(
            repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], timeout=30
        )
        sha = (stdout or "").strip()
        if exit_code != 0 or not sha:
            detail = (stderr or stdout or "").strip() or "no output from git"
            return "", f"rev-parse of {ref!r} returned no commit ({detail})"
        return sha, ""

    def _git_stage(self, repo_root: Path) -> str:
        """Stage file path(s) (git add -- <paths>)."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.file_path:
            return "Error: file_path is required for stage operation (at least one path)"
        try:
            rels = self._validated_rel_paths(repo_root, self.file_path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if not rels:
            return "Error: file_path is required for stage operation (at least one path)"
        output = self._run_git(repo_root, ["add", "--"] + rels)
        return self._with_mode(self._truncate_output(output))

    def _git_unstage(self, repo_root: Path) -> str:
        """Unstage file path(s) (git reset HEAD -- <paths>)."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.file_path:
            return "Error: file_path is required for unstage operation (at least one path)"
        try:
            rels = self._validated_rel_paths(repo_root, self.file_path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if not rels:
            return "Error: file_path is required for unstage operation (at least one path)"
        # Path-scoped reset only; a bare `git reset` is never issued.
        output = self._run_git(repo_root, ["reset", "HEAD", "--"] + rels)
        return self._with_mode(self._truncate_output(output))

    def _git_restore_path(self, repo_root: Path) -> str:
        """Restore named path(s) from a revision (git checkout <sha> -- <paths>).

        Restoring a single file used to mean a WHOLE-TREE ``checkout <ref>``,
        which moves HEAD and can discard unrelated work.  This verb is scoped
        three ways: the revision is resolved to an immutable SHA first (and
        refused when it does not resolve), the paths are validated BEFORE
        anything is checked out, and the checkout always carries the ``--``
        separator, so HEAD never moves, no other path is touched, and it is
        never a bare checkout.  Restoring from a revision writes the named
        paths into the working tree AND stages them in the index -- that is
        what ``git checkout <tree-ish> -- <pathspec>`` does, and it is why
        ``git restore --source`` exists as the index-safe successor.  Only the
        named paths are affected.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        rev = self.commit or "HEAD"
        sha, why = self._resolve_ref_sha(repo_root, rev)
        if not sha:
            return self._truncate_output(
                f"Error: could not resolve revision {rev!r} to a commit SHA: "
                f"{why}. Nothing was restored."
            )
        # Path scope BEFORE any checkout: an invalid or whole-tree path list
        # must refuse the call, never degrade into a bare checkout.
        try:
            rels = self._validated_rel_paths(repo_root, self.file_path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if not rels:
            return (
                "Error: file_path is required for restore_path operation "
                "(at least one path)"
            )
        # Path-scoped checkout only: '--' keeps HEAD where it is. No --staged,
        # no --ours/--theirs, and never a checkout without the separator.
        output = self._run_git(repo_root, ["checkout", sha, "--"] + rels)
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        lines = [
            f"Restored {len(rels)} path(s) from {rev!r} ({sha}):",
            *[f"  {rel}" for rel in rels],
            "HEAD not moved; the named paths were restored into the working "
            "tree and staged in the index.",
        ]
        stdout_only = (output or "").strip()
        if stdout_only:
            lines.append(stdout_only)
        return self._with_mode(self._truncate_output("\n".join(lines)))

    def _is_git_error_output(self, output: str) -> bool:
        """True when a _run_git/_git_add result string signals failure.

        _run_git returns error-shaped strings on failure: "Git command
        failed ...", "Git command not found ..."
        or "Error running git command: ..."; _git_add prepends "Error: ..."
        for argument-validation failures. On success git add emits no
        stdout, so prefixing on "Git command" / "Error" is unambiguous.
        The commit flow uses this to short-circuit before running ``git
        commit`` on an un-staged file (which would otherwise fail with a
        confusing "pathspec did not match" error).
        """
        return output.startswith("Git command") or output.startswith("Error")

    @staticmethod
    def _is_valid_branch_ref(output: str) -> bool:
        """True only when ``output`` is a plausible single git branch name.

        Fail-closed validator for the branch-resolution result of
        ``git rev-parse --abbrev-ref HEAD``.  ``_run_git`` returns error-shaped
        STRINGS -- not exceptions -- for some failures: ``"Git command not
        found (git may not be installed)"`` (FileNotFoundError) and
        ``"Error running git command: ..."`` (generic OSError).  Both commit
        gates otherwise parse ANY non-empty string as a branch name, so a
        string that is not in ``_PROTECTED_BRANCHES`` would open the gate
        (fail-OPEN).  Rejecting every error shape closes that hole.

        A valid ref is: non-empty, single line (no embedded newline), free of
        any whitespace, not error-prefixed (``Git command`` / ``Error`` /
        ``fatal:``) and length-bounded (<= 255).
        """
        if not output:
            return False
        if "\n" in output or "\r" in output:
            return False
        if any(c.isspace() for c in output):
            return False
        if output.startswith("Git command") or output.startswith("Error"):
            return False
        if output.startswith("fatal:"):
            return False
        return len(output) <= 255

    def _git_add(self, repo_root: Path) -> str:
        """Run git add. Accepts single file path (str) or multiple (list)."""
        args = ["add"]
        if self.file_path:
            # Same validation choke point as every other path consumer
            # (_validated_rel_paths): rejects ".", "..", globs / pathspec
            # magic and option-like "-" paths. "--" keeps option-like
            # filenames from being parsed as git add flags.
            try:
                rels = self._validated_rel_paths(repo_root, self.file_path)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            args.append("--")
            args.extend(rels)
        else:
            # The full-worktree sweep (git add -A) is removed: every caller
            # must name the paths to stage explicitly.
            return "Error: file_path is required for stage operation (at least one path)"
        output = self._run_git(repo_root, args)
        return self._truncate_output(output)

    # ------------------------------------------------------------------
    # Commit author identity
    # ------------------------------------------------------------------
    def _workspace_git_identity(self) -> tuple:
        """Return ``(identity, error)`` from the workspace ``git_identity``.

        ``identity`` is ``{"name": str, "email": str}`` when the workspace
        config supplies a usable identity, ``None`` when the key is absent, when
        no workspace is bound, or when the stored pair is blank/incomplete (that
        means "not configured", never "commit with an empty ident"), and
        ``error`` is a message when the key is present but malformed.

        Per label the split is three-way, tested by MEMBERSHIP (``label in
        raw``), never by truthiness -- ``raw.get(label)`` cannot tell "absent"
        from "present and null":

        1. ABSENT -- the key is not in the dict at all: the pair is incomplete,
           which is "not configured" -> ``(None, None)``.
        2. PRESENT but not a ``str`` (``None``, ``42``, a list, ...): MALFORMED.
           The config named something that cannot become a git ident, so the
           commit is REFUSED.
        3. PRESENT and a ``str`` but blank or whitespace-only: explicitly
           cleared (the UI's "unset" state) -> ``(None, None)``.

        A malformed value is NEVER silently ignored: falling through to the
        repo-local/global identity would commit under the wrong author while
        reporting success. The identity is applied as ``-c`` pins on the commit
        invocation only -- nothing is read from, or written to, ``.git/config``.
        """
        workspace_id = self._resolved_workspace_id or getattr(
            self, "workspace_id", None
        )
        if not workspace_id:
            return (None, None)
        raw = load_workspace_config(workspace_id).get("git_identity")
        if raw is None:
            return (None, None)
        if not isinstance(raw, dict):
            return (
                None,
                "Cannot commit: workspace `git_identity` is malformed "
                "(expected an object with `name` and `email`).",
            )
        for label in ("name", "email"):
            # Membership, not truthiness: ``raw.get(label)`` cannot distinguish
            # "key absent" from "key present and null", and those two are NOT
            # the same thing (absent = incomplete/not configured; present but
            # wrong type = malformed/refused).
            if label not in raw:
                # 1. ABSENT: the pair is incomplete -- "no identity configured",
                # NOT "commit with an empty ident".  Registration seeds every
                # workspace with ``{"name": "", "email": ""}`` so the UI has a
                # key to edit; that seed (and any partially filled pair) must
                # never block a commit, so treat it exactly like an absent key
                # and let git's own repo-local/global resolution stand
                # untouched.
                return (None, None)
            value = raw[label]
            if not isinstance(value, str):
                # 2. PRESENT but the wrong TYPE.  The config said something and
                # it cannot become a git ident: falling through to the
                # repo-local/global identity would commit under an author the
                # config did not name, so refuse.
                return (
                    None,
                    f"Cannot commit: workspace `git_identity.{label}` must be a string.",
                )
            if not value.strip():
                # 3. PRESENT, a string, but blank or whitespace-only:
                # explicitly cleared (the UI's "unset" state) -> not
                # configured, exactly like an absent key.
                return (None, None)
            # git rejects (or silently mangles) an ident containing angle
            # brackets or line breaks; refuse at the config boundary instead of
            # emitting a malformed author header.
            if any(ch in value for ch in "\r\n\x00<>"):
                return (
                    None,
                    f"Cannot commit: workspace `git_identity.{label}` contains "
                    "characters that are not allowed in a git identity "
                    "(newline, NUL, '<' or '>').",
                )
        return (
            {
                "name": raw["name"].strip(),
                "email": raw["email"].strip(),
            },
            None,
        )

    def _commit_identity_pins(self) -> tuple:
        """Return ``(identity_config, error)`` for the in-flight commit.

        ``identity_config`` is the ``-c`` pair list to pin (``None`` when the
        commit should use git's own resolution), ``error`` a refusal message.

        The workspace ``git_identity`` is pinned via ``-c``, which outranks
        every config file for that one invocation. When it is blank (absent
        key, blank strings = explicitly cleared, or no workspace bound), the
        ambient identity environment -- ``GIT_AUTHOR_NAME`` /
        ``GIT_COMMITTER_NAME`` and ``GIT_AUTHOR_EMAIL`` /
        ``GIT_COMMITTER_EMAIL`` -- is pinned the same way: a documented git
        identity source the operator/spawner supplied explicitly, which git
        honours natively on the host but NEVER sees in container mode (that
        execution environment is rebuilt from scratch), so pinning it is what
        makes the user's own identity reach both backends.
        With neither, nothing is pinned and git's own repo-local/global
        resolution stands untouched (unchanged pre-existing behaviour, including
        auto-detection). No subprocess is issued to find out: with no pins the
        commit runs exactly as before and a missing identity is reported from
        the commit's own failure (see ``_is_missing_identity_error``).
        """
        identity, error = self._workspace_git_identity()
        if error:
            return (None, error)
        if not identity:
            # The workspace config always wins; the environment is only the
            # fallback for the "not configured" states.
            identity = _ambient_git_identity()
        if not identity:
            return (None, None)
        return (
            [
                f"user.name={identity['name']}",
                f"user.email={identity['email']}",
            ],
            None,
        )

    @staticmethod
    def _is_missing_identity_error(output: str) -> bool:
        """Whether a failed commit's output says the identity is unresolvable."""
        text = (output or "").lower()
        return any(marker in text for marker in _MISSING_IDENTITY_MARKERS)

    def _expected_branch_error(self, repo_root: Path) -> Optional[str]:
        """Enforce the OPTIONAL ``expected_branch`` commit guard.

        ``expected_branch`` is OPTIONAL: when it is omitted (or blank
        whitespace, which this codebase treats as absent) the guard does not
        run at all and commit behaviour is unchanged. When it IS supplied, the
        CURRENT branch is read at commit time (``rev-parse --abbrev-ref HEAD``)
        and compared as a string; a different branch refuses the commit, so the
        caller never lands a commit on a branch it did not name.

        The read FAILS CLOSED: a non-zero exit, empty/error-shaped output, or
        the literal ``HEAD`` of a detached checkout is a REFUSAL, never a
        default-to-allow. There is no warn-and-continue path and no falling
        back to HEAD's branch -- either would defeat the guard. The branch is
        only ever compared as a string (it is never handed to git), so it is
        not validated as a ref here.

        Called immediately before the first write of the commit flow
        (``git add``), so a refusal leaves the index and HEAD exactly as the
        caller left them. Returns the refusal message, or None to proceed.
        """
        expected = (self.expected_branch or "").strip()
        if not expected:
            return None
        try:
            exit_code, stdout, stderr = self._run_git_raw(
                repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=30
            )
        except (RuntimeError, PermissionError) as e:
            return self._truncate_output(
                "Error: expected_branch was supplied but the current branch "
                f"could not be read ({e}); the commit was refused so it cannot "
                f"land on a branch other than '{expected}'. Nothing was staged "
                "and no commit was created."
            )
        current = (stdout or "").strip()
        if (
            exit_code != 0
            or not current
            or current == "HEAD"
            or not self._is_valid_branch_ref(current)
        ):
            detail = (stderr or stdout or "").strip() or "no output from git"
            return self._truncate_output(
                "Error: expected_branch was supplied but the current branch "
                f"could not be read ({detail}); the commit was refused so it "
                f"cannot land on a branch other than '{expected}'. Nothing was "
                "staged and no commit was created."
            )
        if current != expected:
            return self._truncate_output(
                "Error: expected_branch mismatch: this commit was expected on "
                f"branch '{expected}', but the checked-out branch is "
                f"'{current}'. Nothing was staged and no commit was created. "
                f"Remedy: create or check out branch '{expected}' first "
                "(git_write branch_create, then checkout), then re-run the "
                f"commit -- or re-run it with expected_branch='{current}' if "
                "this branch is the intended target."
            )
        return None

    def _git_commit(self, repo_root: Path) -> str:
        """Run git commit (selective only).

        ``file_path`` is REQUIRED: the commit is limited to the listed paths
        (explicit ``git add -- <paths>`` staging + ``git commit -m <msg> --
        <paths>``). There is no full-worktree mode -- the historical ``git
        add -A`` auto-stage sweep is removed, so unvetted changes cannot be
        swept into a commit past the review gate. The ``-- <paths>`` pathspec
        applies on EVERY code path, so a pre-staged unrelated file can never
        slip into the commit.
        The named paths are staged
        explicitly (never ``-A``) before committing: ``git commit -- <paths>``
        only commits files git already knows, so untracked files (e.g. the
        first commit of a fresh repo) would otherwise fail with "pathspec ...
        did not match any file(s) known to git". Staging and commit both run
        through the normal execution-mode dispatch; no silent host fallback
        exists, so a container-mode resource outage fails loudly.

        Commit hook policy lives in the execution backends: container mode
        runs the workspace-local .githooks dir (core.hooksPath override);
        host mode neutralizes hooks entirely (core.hooksPath=/dev/null plus
        --no-verify). No vault-backed hooks are consulted. No agent-visible
        flags are added here.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        # write_on_feature_branch grants: the outer git:write category gate
        # passes, so the branch restriction is enforced HERE, at commit time.
        # Commits are allowed only on non-protected branches; resolving the
        # current branch fails closed (empty / unresolved output -> denied).
        # Full write/full/ask grains are not branch-restricted by this tool.
        if self._git_write_restricted_to_feature_branch():
            try:
                branch_output = self._run_git(
                    repo_root, ["rev-parse", "--abbrev-ref", "HEAD"]
                )
            except (RuntimeError, PermissionError):
                branch_output = ""
            branch = (branch_output or "").strip()
            if branch == "HEAD":
                # Detached HEAD:
                # fail closed instead of reading the literal "HEAD" as an
                # unprotected branch.
                return self._truncate_output(_DETACHED_HEAD_ERROR)
            if not self._is_valid_branch_ref(branch) or branch in self._PROTECTED_BRANCHES:
                branch_label = branch or "unknown"
                return self._truncate_output(
                    "Error: git:write denied: write_on_feature_branch "
                    "permission only allows commits on non-protected branches; "
                    f"current branch is '{branch_label}' (protected branches: "
                    "dev, master, main)"
                )
        if not self.message or not self.message.strip():
            return "Error: message is required for commit operation"

        # Every commit must name its paths: the ``git add -A`` full-worktree
        # sweep is removed, so a commit without explicit file_path(s) is
        # rejected before any git subprocess runs.
        if not self.file_path:
            return self._truncate_output(
                "Error: file_path is required for commit operation (at least one path)"
            )

        # Detached-HEAD gate (fail closed). The write_on_feature_branch gate
        # above already refuses a detached HEAD; for every other grant
        # (write/full/ask) neither that gate nor any worktree check runs, so
        # rev-parse --abbrev-ref HEAD == "HEAD" was read as an unprotected
        # branch and the add/commit below would create a DANGLING commit
        # (HEAD advances, no branch ref updated). Refuse on ALL checkouts --
        # including operator-managed worktrees -- before any git subprocess
        # runs. Guarded against the wofb gate so that path is never
        # double-probed, and placed after the empty-file_path guard so a no-op
        # commit request still issues no subprocess at all.
        if (
            not self._git_write_restricted_to_feature_branch()
            and self._is_detached_head(repo_root)
        ):
            return self._truncate_output(_DETACHED_HEAD_ERROR)

        # Single path-scoped commit flow for EVERY code path (plain and
        # operator-managed-worktree alike). Validate the named paths first,
        # then stage exactly those paths (never ``-A``) and commit only them.
        try:
            rels = self._validated_rel_paths(repo_root, self.file_path)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if not rels:
            return "Error: file_path is required for commit operation (at least one path)"
        # Gate 1 (lane isolation): the residual dirty set -- the paths this
        # checkout has modified or untracked that this commit does NOT name.
        # It is computed in the commit's OWN working_dir (repo_root), so a
        # sibling lane worktree's changes are never reported. With
        # ``refuse_if_dirty`` the commit is refused HERE, before anything is
        # staged, so the index and HEAD stay untouched.
        rel_set = set(rels)
        if self.refuse_if_dirty:
            pre_dirty = self._dirty_paths(repo_root)
            if pre_dirty is None:
                return self._truncate_output(
                    "Error: commit refused (refuse_if_dirty=true): the working "
                    "tree state could not be read (git status --porcelain "
                    "failed), so the residual dirty set is unknown. Nothing was "
                    "staged and no commit was created."
                )
            residual_pre = [p for p in pre_dirty if p not in rel_set]
            if residual_pre:
                refusal_lines = [
                    "Error: commit refused (refuse_if_dirty=true): the working "
                    f"tree has {len(residual_pre)} modified/untracked path(s) "
                    "outside this commit's file_path. Nothing was staged and no "
                    "commit was created.",
                    "Residual dirty paths not in this commit: "
                    f"{len(residual_pre)}",
                ]
                refusal_lines.extend(self._capped_path_lines(residual_pre))
                refusal_lines.append(
                    "Remedy: name those paths in file_path to commit them, or "
                    "stash_push them, then retry."
                )
                return self._truncate_output("\n".join(refusal_lines))
        # Commit author identity. A workspace ``git_identity`` is applied as
        # ``-c`` pins on this one invocation (never written to .git/config,
        # never a default identity); without one, git's own repo-local/global
        # resolution stands. A malformed ``git_identity`` is refused here,
        # before staging, so the index stays untouched; a commit that git itself
        # rejects for want of any identity is re-reported as
        # ``_NO_GIT_IDENTITY_ERROR`` after the fact (no probing subprocess).
        identity_config, identity_error = self._commit_identity_pins()
        if identity_error:
            return self._truncate_output(identity_error)
        if identity_config:
            logger.info(
                "GitWriteTool commit identity: workspace git_identity (%s)",
                identity_config[0].split("=", 1)[-1],
            )
        # Optional caller-supplied branch guard. Deliberately the LAST check
        # before the first write: every gate and path validation has already
        # run, nothing has been staged yet, so a mismatch refuses with the
        # index and HEAD untouched. Omitted/blank -> no check at all.
        expected_branch_error = self._expected_branch_error(repo_root)
        if expected_branch_error:
            return expected_branch_error
        # Stage exactly the named paths first (never ``-A``): ``git commit --
        # <paths>`` only works for files git already knows, so an untracked
        # file (e.g. the first commit of a fresh repo) must be staged first.
        add_output = self._git_add(repo_root)
        if self._is_git_error_output(add_output):
            return self._truncate_output(add_output)
        args = ["commit", "-m", self.message, "--"] + rels
        # Stage the pins for the commit call only: the backends read this while
        # building argv, and it is cleared even when git raises, so no value
        # survives into a later call on a reused tool instance.
        self._commit_identity_config = identity_config
        try:
            output = self._run_git(repo_root, args)
        finally:
            self._commit_identity_config = None
        if self._is_git_error_output(output) and self._is_missing_identity_error(
            output
        ):
            # Surface the actionable remedy instead of git's advice block. The
            # named paths stay staged (exactly as a plain ``git commit`` would
            # leave them), so the caller re-runs the commit once identity is set.
            logger.warning(
                "GitWriteTool commit refused by git for missing identity: %s",
                (output or "").strip(),
            )
            return self._with_mode(self._truncate_output(_NO_GIT_IDENTITY_ERROR))
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        # Gate 1 (lane isolation): a SUCCESSFUL commit reports the residual
        # dirty set it left in this checkout -- the exact count plus a capped
        # path list -- so a partially-staged tree is visible to the caller.
        body = output or ""
        if body and not body.endswith("\n"):
            body += "\n"
        report = self._residual_dirty_report(repo_root, rel_set)
        return self._with_mode(self._truncate_output(f"{body}{report}"))

    def _git_init(self, repo_root: Path) -> str:
        """Initialize a new git repository in the target directory."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        # Ensure the directory exists
        repo_root.mkdir(parents=True, exist_ok=True)
        args = ["init"]
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_clone(self, repo_root: Path) -> str:
        """Clone a remote git repository into the workspace."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.clone_url:
            return "Error: clone_url is required for clone operation"

        # Protocol allowlist check — reject ext::/file:///unknown schemes
        # before the URL is handed to a git subprocess. (execute() also
        # validates pre-try; this is defense-in-depth for direct callers.)
        self._validate_clone_url(self.clone_url)

        args = ["clone", self.clone_url]
        if self.clone_target:
            # Validate target path is within workspace
            try:
                target_abs = (repo_root / self.clone_target).resolve()
                validated_target = self._validate_path(str(target_abs))
                # In container mode the target must be passed as the
                # container-visible /workspace path.
                if self._use_container_mode():
                    validated_target = self._to_container_path(Path(validated_target))
                args.append(validated_target)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")

        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    def _git_push(self, repo_root: Path) -> str:
        """Push ONE branch to ``origin`` (``git push origin <branch>``).

        The remote is hard-coded to ``origin``: the agent cannot invent a new
        egress target, and the atomic ``network:outbound`` check cannot be
        bypassed by pointing the push somewhere else. The refspec is a plain
        branch name -- a ``src:dst`` form could rewrite or delete remote refs,
        so it is refused -- force is refused outright, and a protected branch
        is never pushed.

        The credential reaches git ONLY through the environment
        (``GIT_ASKPASS`` + ``GIT_CONFIG_COUNT``, W3): argv stays
        credential-free, which is what makes push safe to expose at all
        (credential design Decision 1). A session with no credential in the
        git environment is refused HERE, before git runs, instead of letting
        git fall back to a terminal prompt that a host with no interactive
        user behind it can never answer.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        # Filesystem grain: push writes no working-tree file, but it does write
        # repository state (remote-tracking refs) and execute() requires a
        # write-capable filesystem grain for every write op; direct callers get
        # the same refusal here.
        if not self._filesystem_write_allowed():
            return self._filesystem_grain_gate_error()
        branch = self.branch
        if not branch or not branch.strip():
            return "Error: branch is required for push operation"
        # A refspec («src»:«dst») or a fully-qualified ref can rewrite or delete
        # remote refs; only a plain branch name is accepted.
        if ":" in branch or branch.startswith("refs/"):
            return self._truncate_output(
                f"Error: push takes a branch name, not a refspec: {branch!r}"
            )
        try:
            self._validate_branch_name(branch)
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if branch in self._PROTECTED_BRANCHES:
            return self._truncate_output(
                f"Error: refusing to push protected branch {branch!r} "
                f"(protected: {', '.join(self._PROTECTED_BRANCHES)})"
            )
        if self.force:
            return self._truncate_output(
                "Error: push refuses force=True: a force-push rewrites shared "
                "history that other checkouts may already have"
            )
        if ASKPASS_SECRET_ENV not in self._git_environment():
            return self._truncate_output(
                "Error: push refused: no git credential is configured. Push "
                "authenticates through the environment ("
                f"{ASKPASS_SECRET_ENV} via thoughtmachine.git_auth_env), never "
                "through argv or a terminal prompt."
            )
        # Remote is fixed (design Decision 1): no URL, no refspec, no flags.
        args = ["push", "origin", branch]
        output = self._run_git(repo_root, args)
        return self._with_mode(self._truncate_output(output))

    @staticmethod
    def _resolved_worktree_path(path: str) -> str:
        """Best-effort resolved form of a worktree path, for comparison."""
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    def _git_worktree_add(self, repo_root: Path) -> str:
        """Create a linked git worktree (git worktree add <path> <branch>|<base>).

        A caller-supplied ``branch`` names the branch the NEW worktree is
        checked out on: it must EXIST (resolved to a commit before any
        ``worktree add``) and it must not already be checked out in another
        worktree, otherwise the operation refuses and creates nothing. With no
        ``branch`` the worktree is based on ``base`` (default ``HEAD``) and is
        therefore DETACHED; the success message always reports the commit the
        new worktree ACTUALLY has, read back from the worktree itself.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.path:
            return "Error: path is required for worktree_add operation"
        # Validate the target path BEFORE any git call: a target outside the
        # workspace (or outside the repo) must never reach git.
        try:
            target_abs = self._validate_path(
                str((repo_root / self.path).resolve())
            )
            rel = str(Path(target_abs).relative_to(repo_root))
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        if not rel or rel in (".", ".."):
            return self._truncate_output(
                f"Error: invalid worktree path: {self.path!r}"
            )
        # A caller-supplied `branch` names the branch the NEW worktree must be
        # checked out on. It used to be accepted and silently IGNORED (only
        # `base` reached git), so a caller that asked for a branch could be
        # handed a DETACHED worktree at the workspace HEAD -- a different
        # commit than requested. The branch is therefore resolved BEFORE
        # `git worktree add`, and a branch that does not resolve refuses the
        # whole operation: there is NO silent fallback to the HEAD-based base.
        branch = (self.branch or "").strip()
        # Lane-isolation gate: a branchless worktree is created DETACHED at the
        # base commit and is not a usable lane (nothing can be committed or
        # pushed from it). Refuse unless the caller explicitly asks for a
        # detached inspection-only checkout.
        if not branch and not self.detached_inspection:
            return self._truncate_output(
                "Error: worktree_add without branch= is refused: a branchless "
                "worktree is created DETACHED at the base commit, so nothing "
                "can be committed or pushed from it and it is not a usable "
                "lane. Pass branch=<branch> to check out a real branch "
                "(create it first with branch_create), or pass "
                "detached_inspection=true to explicitly request a detached "
                "inspection-only checkout."
            )
        if branch:
            try:
                branch = self._validate_branch_name(branch)
            except ValueError as e:
                return self._with_mode(self._truncate_output(f"Error: {e}"))
            branch_sha, branch_note = self._resolve_ref_sha(
                repo_root, f"refs/heads/{branch}"
            )
            if not branch_sha:
                return self._with_mode(self._truncate_output(
                    f"Error: branch {branch!r} does not exist; no worktree was "
                    "created and no fallback base (HEAD) was used. Create the "
                    f"branch first (branch_create), then retry. ({branch_note})"
                ))
            base = branch
        else:
            base = self.base or "HEAD"
            if not self._is_valid_branch_ref(base):
                return self._truncate_output(
                    f"Error: invalid base ref for worktree_add: {base!r}"
                )
            # Detached-HEAD gate (fail closed): a worktree based on the DEFAULT
            # (workspace HEAD) inherits whatever HEAD points at -- a dangling
            # commit when detached. Refuse before probing/adding. An EXPLICIT
            # non-HEAD base is honoured as-is.
            if base == "HEAD" and self._is_detached_head(repo_root):
                return self._truncate_output(_DETACHED_HEAD_ERROR)
        # Probe the existing registrations ONCE (read-only). The parse yields
        # BOTH the path already registered at the target and the worktree
        # currently holding the requested branch, so neither refusal needs a
        # second git call. Refuse without running `git worktree add` (which
        # would fail or reuse the registration).
        # Namespace-aware match (see ``_worktree_path_aliases``): the probe
        # reports worktree paths in the git backend's namespace (``/workspace...``
        # in container mode) while ``target_abs`` is a HOST path, so the match
        # is made on the alias SETS -- a bare compare silently skipped this
        # refusal in container mode.
        container_mode = self._use_container_mode()
        target_aliases = set(
            self._worktree_path_aliases(str(target_abs), container_mode)
        )
        existing_reg = None
        holder = None
        current = None
        probe_exit, probe_out, _probe_err = self._run_git_raw(
            repo_root, ["worktree", "list", "--porcelain"], timeout=30
        )
        if probe_exit == 0:
            for line in probe_out.splitlines():
                if line.startswith("worktree "):
                    current = line[len("worktree "):].strip()
                    if (
                        set(self._worktree_path_aliases(current, container_mode))
                        & target_aliases
                    ):
                        existing_reg = current
                elif (
                    branch
                    and current is not None
                    and line.strip() == f"branch refs/heads/{branch}"
                ):
                    holder = current
        if existing_reg is not None:
            return self._truncate_output(
                f"Error: a worktree is already registered at "
                f"'{rel}'; remove it before adding"
            )
        if holder is not None:
            # git itself refuses this ("fatal: '<b>' is already checked out
            # at '<path>'"); refusing up front keeps the caller's message
            # readable and names the path HOLDING the branch.
            return self._with_mode(self._truncate_output(
                f"Error: branch {branch!r} is already checked out in the "
                f"worktree at '{holder}'; git cannot check the same branch out "
                f"twice, so no worktree was created at '{rel}'. Remove or "
                "detach that worktree first"
            ))
        # Fixed argv: the requested branch, or the base ref when no branch was
        # asked for. Never a caller-supplied flag.
        args = ["worktree", "add", rel, branch] if branch else [
            "worktree", "add", rel, base
        ]
        output = self._run_git(repo_root, args)
        if self._is_git_error_output(output):
            # Surfaces git's own reason verbatim (e.g. the "already checked out
            # at <path>" fatal when the pre-check could not run).
            return self._with_mode(self._truncate_output(output))
        # Post-add verification: report the commit the new worktree ACTUALLY
        # has, read back from the worktree itself -- never an assumption. This
        # is what makes "same commit as requested" checkable by the caller.
        sha_exit, sha_out, sha_err = self._run_git_raw(
            repo_root, ["-C", rel, "rev-parse", "HEAD"], timeout=30
        )
        actual_sha = (sha_out or "").strip() if sha_exit == 0 else ""
        # ALWAYS report the symbolic HEAD the new worktree actually ended up
        # on: `git rev-parse --abbrev-ref HEAD` returns the branch name for an
        # attached checkout and the literal `HEAD` for a detached one, so the
        # caller can tell the two apart without guessing.
        try:
            ref_exit, ref_out, ref_err = self._run_git_raw(
                repo_root,
                ["-C", rel, "rev-parse", "--abbrev-ref", "HEAD"],
                timeout=30,
            )
            head_ref = (ref_out or "").strip() if ref_exit == 0 else ""
            detail = (ref_err or "").strip() or "no output from git"
        except Exception as e:  # backend unusable -> the UNKNOWN head_ref path
            logger.warning("worktree head_ref probe raised: %s", e)
            head_ref = ""
            detail = str(e) or type(e).__name__
        if head_ref:
            head_ref_line = f"head_ref: {head_ref}"
        else:
            head_ref_line = (
                f"head_ref: UNKNOWN (rev-parse --abbrev-ref HEAD failed: {detail})"
            )
        if branch:
            if not actual_sha:
                detail = (sha_err or "").strip() or "no output from git"
                return self._with_mode(self._truncate_output(
                    f"Created worktree at '{rel}': branch '{branch}' checked "
                    f"out (requested tip {branch_sha}), but the new worktree's "
                    f"HEAD commit could not be read: {detail}\n{head_ref_line}"
                ))
            lines = [
                f"Created worktree at '{rel}': branch '{branch}' checked out "
                f"at {actual_sha}"
            ]
            if actual_sha != branch_sha:
                # Never hide a mismatch: the worktree is at a DIFFERENT commit
                # than the requested branch tip.
                lines.append(
                    f"WARNING: requested branch '{branch}' tip was "
                    f"{branch_sha}, but the new worktree HEAD is {actual_sha}"
                )
            lines.append(head_ref_line)
            return self._with_mode(self._truncate_output("\n".join(lines)))
        if not actual_sha:
            detail = (sha_err or "").strip() or "no output from git"
            return self._with_mode(self._truncate_output(
                f"Created worktree at '{rel}': DETACHED (base: {base}), but the "
                f"new worktree's HEAD commit could not be read: {detail}\n"
                f"{head_ref_line}"
            ))
        return self._with_mode(self._truncate_output(
            f"Created worktree at '{rel}': DETACHED at {actual_sha} "
            f"(base: {base})\n{head_ref_line}"
        ))

    def _git_worktree_remove(self, repo_root: Path) -> str:
        """Remove a linked git worktree (git worktree remove [--force] <path>)."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.path:
            return "Error: path is required for worktree_remove operation"
        try:
            target_abs = self._validate_path(
                str((repo_root / self.path).resolve())
            )
            rel = str(Path(target_abs).relative_to(repo_root))
        except ValueError as e:
            return self._truncate_output(f"Error: {e}")
        # Never remove the PRIMARY worktree (the repo root itself): that is a
        # whole-repo deletion, not a linked-worktree cleanup. Refuse before
        # any git call.
        if self._resolved_worktree_path(target_abs) == self._resolved_worktree_path(
            str(repo_root)
        ) or rel in (".", "..") or not rel:
            return self._truncate_output(
                f"Error: refusing to remove the primary worktree ({repo_root}); "
                "worktree_remove only removes linked worktrees"
            )
        # Probe registrations ONCE (read-only) to detect a registered, locked
        # or dirty worktree; refuse without `worktree remove` unless forced.
        registered = False
        locked = False
        probe_exit, probe_out, _probe_err = self._run_git_raw(
            repo_root, ["worktree", "list", "--porcelain"], timeout=30
        )
        if probe_exit == 0:
            entries = {}
            order = []
            current = None
            for line in probe_out.splitlines():
                if line.startswith("worktree "):
                    current = line[len("worktree "):].strip()
                    entries[current] = False
                    order.append(current)
                elif current is not None and (
                    line == "locked" or line.startswith("locked ")
                ):
                    entries[current] = True
            # Namespace-aware match (see ``_worktree_path_aliases``): the probe
            # reports ``/workspace...`` in container mode while ``target_abs`` is
            # a HOST path, so the two are compared as alias SETS.
            container_mode = self._use_container_mode()
            target_aliases = set(
                self._worktree_path_aliases(str(target_abs), container_mode)
            )
            for candidate in order:
                if (
                    set(self._worktree_path_aliases(candidate, container_mode))
                    & target_aliases
                ):
                    registered = True
                    locked = entries[candidate]
                    break
        if registered and not self.force:
            reason = None
            if locked:
                reason = "locked"
            else:
                status_exit, status_out, _status_err = self._run_git_raw(
                    repo_root, ["-C", rel, "status", "--porcelain"], timeout=30
                )
                if status_exit == 0 and status_out.strip():
                    reason = "has local changes"
            if reason:
                return self._truncate_output(
                    f"Error: refusing to remove worktree '{rel}': it is "
                    f"{reason}; retry with force=true"
                )
        args = ["worktree", "remove"]
        if self.force:
            args.append("--force")
        args.append(rel)
        output = self._run_git(repo_root, args)
        if self._is_git_error_output(output):
            return self._with_mode(self._truncate_output(output))
        return self._with_mode(self._truncate_output(
            f"Removed worktree '{rel}'"
        ))

    def _git_stash_push(self, repo_root: Path) -> str:
        """Stash changes (git stash push -m <msg> [-- <paths>]).

        Never uses ``-a``/``-u``: only tracked changes (or the explicitly
        named pathspecs) are stashed, so untracked/ignored files are left in
        the worktree.
        """
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if not self.message or not self.message.strip():
            return "Error: message is required for stash_push operation"
        args = ["stash", "push", "-m", self.message]
        # Path scope: ``paths`` (the stash-specific list) wins; otherwise fall
        # back to the base-class ``file_path`` the operator/model naturally
        # uses. Without that fallback a supplied file_path was silently
        # IGNORED and the whole tracked worktree got stashed.
        scope = self.paths if self.paths else self.file_path
        if scope:
            try:
                rels = self._validated_rel_paths(repo_root, scope)
            except ValueError as e:
                return self._truncate_output(f"Error: {e}")
            if rels:
                args.append("--")
                args.extend(rels)
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args, timeout=30)
        if exit_code != 0:
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{stderr}"
            ))
        if "No local changes" in stdout:
            return self._with_mode(self._truncate_output(
                "No local changes to save."
            ))
        return self._with_mode(self._truncate_output(stdout))

    def _git_stash_pop(self, repo_root: Path) -> str:
        """Pop a stash (git stash pop stash@{index})."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if self._stash_index_invalid():
            return "Error: index must be a non-negative integer for stash_pop"
        args = ["stash", "pop", f"stash@{{{self.index}}}"]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args, timeout=30)
        if exit_code != 0:
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{stdout}{stderr}"
            ))
        return self._with_mode(self._truncate_output(stdout))

    def _stash_index_invalid(self) -> bool:
        """True when ``index`` is not a non-negative int (bool included).

        Shared by ``stash_pop`` and ``stash_drop``: the index only ever
        reaches git as ``stash@{N}``, so a negative, bool or non-int value is
        refused before any subprocess.
        """
        return (
            isinstance(self.index, bool)
            or not isinstance(self.index, int)
            or self.index < 0
        )

    def _stash_index_range_hint(self, repo_root: Path) -> str:
        """Name the valid stash index range (or why it is unknown)."""
        exit_code, stdout, stderr = self._run_git_raw(
            repo_root, ["stash", "list"], timeout=30
        )
        if exit_code != 0:
            detail = (stderr or stdout or "").strip() or "no output from git"
            return (
                "The number of stash entries could not be determined "
                f"(git stash list failed: {detail})."
            )
        entries = [line for line in (stdout or "").splitlines() if line.strip()]
        if not entries:
            return "There are no stash entries at all."
        return (
            f"Valid indices are 0..{len(entries) - 1} "
            f"({len(entries)} stash entries)."
        )

    def _git_stash_drop(self, repo_root: Path) -> str:
        """Drop a stash entry (git stash drop stash@{index}); never forced."""
        # git permission gate (fail closed): direct callers must also
        # pass the session git permission check.
        if not self._git_write_allowed():
            return self._flag_gate_error()
        if self._stash_index_invalid():
            return "Error: index must be a non-negative integer for stash_drop"
        args = ["stash", "drop", f"stash@{{{self.index}}}"]
        exit_code, stdout, stderr = self._run_git_raw(repo_root, args, timeout=30)
        if exit_code != 0:
            message = f"{stdout}{stderr}"
            if "not a valid reference" in message:
                # LOUD and SPECIFIC: an absent index names the valid range
                # instead of surfacing git's bare reflog complaint.
                return self._with_mode(self._truncate_output(
                    f"Error: stash index {self.index} does not exist. "
                    f"{self._stash_index_range_hint(repo_root)}"
                ))
            return self._with_mode(self._truncate_output(
                f"Git command failed (exit code {exit_code}):\n{message}"
            ))
        return self._with_mode(self._truncate_output(stdout))
