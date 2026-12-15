"""
workspace_capabilities.py — Workspace capability model and persistence.

Defines ``WorkspaceCapabilities``, a dataclass that restricts what an agent
session within a given workspace is allowed to do.  Capabilities are loaded
from ``~/.thoughtmachine/workspaces/{workspace_id}/capabilities.json``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from thoughtmachine.security import FRESH_WORKSPACE_DEFAULT_PERMISSIONS
from thoughtmachine.vault import _copy_resource, vault_root
from thoughtmachine.workspace_registry import (
    RESERVED_WORKSPACE_IDS,
    WorkspaceRegistry,
    _normalize_path,
)
from thoughtmachine.validation import validate_single_path_segment

# Default commit author seeded into a new workspace's ``config.json`` (decision
# D1, docs/mac-hardening-campaign.md: a fresh workspace on a machine with no
# global git identity must be able to commit out of the box).  It is a
# DECLARED default, not a measurement: the value lives in the workspace config,
# is re-read on every commit, and is never written over an existing config.
# ``git_write_tool`` still never invents an identity of its own.
DEFAULT_GIT_IDENTITY = {
    "name": "ThoughtMachine Agent",
    "email": "agent@thoughtmachine.local",
}

# Minimal validation for template workers (avoids circular import via agent.__init__)
_REQUIRED_WORKER_FIELDS = {"name", "description", "system_prompt", "tools"}


def _validate_worker_dict(data: dict) -> dict | None:
    """Validate a worker dict has all required fields.  Returns the dict or
    ``None`` if validation fails."""
    missing = _REQUIRED_WORKER_FIELDS - set(data.keys())
    if missing:
        return None
    if not isinstance(data.get("tools"), list):
        return None
    return data

# ── Default user data directory ───────────────────────────────────────────────

def _user_dir() -> Path:
    """Return the user data directory (lazily resolved, env-aware).

    Uses ``vault_root()`` so ``THOUGHTMACHINE_VAULT_ROOT`` is honoured; falls
    back to ``Path.home() / ".thoughtmachine"`` when the env var is unset
    (tests patching ``Path.home`` continue to work).
    """
    return vault_root()


# ══════════════════════════════════════════════════════════════════════════════
#  WorkspaceCapabilities
# ══════════════════════════════════════════════════════════════════════════════


@dataclass
class WorkspaceCapabilities:
    """
    Declares what a workspace is allowed to do.

    Fields
    ------
    allowed_tools:
        List of fully-qualified tool names that are enabled in this workspace.
        An empty list means **all** tools are allowed.
    blocked_tools:
        List of tool names that are explicitly forbidden (takes precedence
        over *allowed_tools*).
    allowed_providers:
        List of provider IDs (e.g. ``"openai"``, ``"anthropic"``) that may
        be used.  Empty means all configured providers are allowed.
    max_context_length:
        Maximum total context length (input + output) in tokens.
        0 means no restriction.
    max_conversation_turns:
        Maximum number of user-assistant turn pairs before the agent must
        summarise or stop.  0 means no restriction.
    allowed_file_extensions:
        Only these file extensions may be read or written by file tools.
        Empty means all extensions are allowed.
    max_file_size_bytes:
        Maximum size (in bytes) for file read/write operations.
        0 means no restriction.
    allow_network:
        Whether the workspace's agent may make outbound HTTP requests.
    allow_docker:
        Whether the workspace's agent may spawn Docker containers.
    filesystem_write:
        Whether the workspace's agent may write to the filesystem.
    git_available:
        Whether git is available in this workspace.
    allowed_workspace_dirs:
        List of directory paths (relative to the workspace root) that tools
        may access.  Empty / ['.'] means the whole workspace.
    extra:
        Arbitrary extra capability flags for future extensibility.
    """

    allowed_tools: List[str] = field(default_factory=list)
    blocked_tools: List[str] = field(default_factory=list)
    allowed_providers: List[str] = field(default_factory=list)
    max_context_length: int = 0
    max_conversation_turns: int = 0
    allowed_file_extensions: List[str] = field(default_factory=list)
    max_file_size_bytes: int = 0
    allow_network: bool = True
    allow_docker: bool = True
    filesystem_write: bool = True
    git_available: bool = True
    allowed_workspace_dirs: List[str] = field(default_factory=lambda: ["."])
    extra: Dict[str, Any] = field(default_factory=dict)

    # ── Serialisation ────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dictionary."""
        return {
            "allowed_tools": list(self.allowed_tools),
            "blocked_tools": list(self.blocked_tools),
            "allowed_providers": list(self.allowed_providers),
            "max_context_length": self.max_context_length,
            "max_conversation_turns": self.max_conversation_turns,
            "allowed_file_extensions": list(self.allowed_file_extensions),
            "max_file_size_bytes": self.max_file_size_bytes,
            "allow_network": self.allow_network,
            "allow_docker": self.allow_docker,
            "filesystem_write": self.filesystem_write,
            "git_available": self.git_available,
            "allowed_workspace_dirs": list(self.allowed_workspace_dirs),
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkspaceCapabilities":
        """Reconstruct from a dictionary (missing keys get defaults)."""
        return cls(
            allowed_tools=data.get("allowed_tools", []),
            blocked_tools=data.get("blocked_tools", []),
            allowed_providers=data.get("allowed_providers", []),
            max_context_length=data.get("max_context_length", 0),
            max_conversation_turns=data.get("max_conversation_turns", 0),
            allowed_file_extensions=data.get("allowed_file_extensions", []),
            max_file_size_bytes=data.get("max_file_size_bytes", 0),
            allow_network=data.get("allow_network", True),
            allow_docker=data.get("allow_docker", True),
            filesystem_write=data.get("filesystem_write", True),
            git_available=data.get("git_available", True),
            allowed_workspace_dirs=data.get("allowed_workspace_dirs", ["."]),
            extra=data.get("extra", {}),
        )

    @classmethod
    def default(cls) -> "WorkspaceCapabilities":
        """Return a fully-permissive default capability set."""
        return cls()


# ── Disk I/O ──────────────────────────────────────────────────────────────────


# Zero-byte regular file seeded per workspace; bind-mounted read-only over
# ``/workspace/.git`` when a workspace's ``.git`` is a FILE (git worktree /
# submodule pointer), so the host git metadata is shielded without the docker
# daemon silently materialising the bind source as a DIRECTORY.
GIT_SHADOW_MASK_FILENAME = ".git-shadow-mask"


def git_shadow_mask_path(workspace_id: str) -> Path:
    """Return the host path of the per-workspace ``.git`` shadow mask file.

    Seeded (idempotently) by :func:`ensure_workspace_dirs`.
    """
    return _workspace_dir(workspace_id) / GIT_SHADOW_MASK_FILENAME


def ensure_git_shadow_mask(workspace_id: str) -> Path:
    """Ensure the per-workspace ``.git`` shadow mask exists and return its path.

    The mask is a ZERO-BYTE REGULAR FILE.  ``git_shadow_for_workspace`` binds it
    read-only over ``/workspace/.git`` whenever the workspace's ``.git`` is a
    FILE (a git worktree / submodule pointer); a missing source is refused there
    because the docker daemon would silently materialise it as a DIRECTORY,
    attaching the wrong shape inside the container.

    Seeding is keyed on the DIRECTORY, not on a "newly created" flag: a
    workspace config directory that ALREADY exists (provisioned before this file
    existed) is seeded exactly like a fresh one, and the parent directory is
    created when absent.  Idempotent by construction:

    * an existing REGULAR file is never opened for writing, so it is never
      truncated;
    * a missing file is created as an empty regular file;
    * a DIRECTORY sitting at the mask path (the daemon's silent materialisation
      of a previously missing bind source) is removed and replaced by the
      required regular file.

    Returns the mask path.
    """
    path = git_shadow_mask_path(workspace_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        logging.getLogger(__name__).warning(
            "Replacing directory at .git shadow mask path %s with a zero-byte "
            "regular file (a single-file bind source must be a file)", path
        )
        shutil.rmtree(str(path))
    if not path.is_file():
        path.write_text("", encoding="utf-8")
    return path


def _validate_workspace_id(workspace_id: str) -> str:
    """Return *workspace_id* unchanged, or raise ``ValueError`` if unusable.

    A workspace id becomes a single directory name under
    ``<vault>/workspaces/``.  An id that is not one segment escapes that
    namespace, and a reserved id (``global``) names a namespace the vault
    owns for itself, so neither may be turned into a path.

    The check lives here and nowhere else: every workspace path in the tree is
    built from :func:`_workspace_dir`, so this is the one place that can
    enforce it (Inv.6 -- one fact, one authority).  Call sites deliberately do
    not repeat it.
    """
    error = validate_single_path_segment(workspace_id, kind="workspace id")
    if error:
        raise ValueError(error)
    if workspace_id in RESERVED_WORKSPACE_IDS:
        raise ValueError(f"workspace id {workspace_id!r} is reserved")
    return workspace_id


def _workspace_dir(workspace_id: str) -> Path:
    """Return the filesystem path for a given workspace ID."""
    return _user_dir() / "workspaces" / _validate_workspace_id(workspace_id)


def _capabilities_path(workspace_id: str) -> Path:
    """Return the path to the capabilities JSON file for a workspace."""
    return _workspace_dir(workspace_id) / "capabilities.json"


def load_workspace_capabilities(
    workspace_id: str,
) -> Optional[WorkspaceCapabilities]:
    """
    Load workspace capabilities from disk.

    Returns ``None`` if the workspace directory or capabilities file does not
    exist (callers should fall back to the unrestricted default).
    """
    path = _capabilities_path(workspace_id)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return WorkspaceCapabilities.from_dict(raw)
    except (json.JSONDecodeError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "Failed to load capabilities for workspace %s: %s", workspace_id, exc
        )
        return None


def save_workspace_capabilities(
    workspace_id: str,
    capabilities: WorkspaceCapabilities,
) -> None:
    """Write workspace capabilities to disk (creates workspace dir if needed)."""
    path = _capabilities_path(workspace_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(capabilities.to_dict(), indent=2, default=str),
        encoding="utf-8",
    )


def resolve_workspace_id(workspace_path: str) -> Optional[str]:
    """
    Resolve a workspace filesystem path to its workspace ID.

    Iterates over ``~/.thoughtmachine/workspaces/<id>/config.json`` files,
    compares the ``root`` field (normalised, case-insensitive on Windows)
    to *workspace_path*, and returns the matching ID.
    Returns ``None`` if no match is found.
    """
    base = _user_dir() / "workspaces"
    if not base.is_dir():
        return None

    normalised_input = _normalize_path(workspace_path)

    for entry in sorted(base.iterdir()):
        if not entry.is_dir():
            continue
        config_file = entry / "config.json"
        if not config_file.is_file():
            continue
        try:
            data = json.loads(config_file.read_text(encoding="utf-8"))
            root = data.get("root", "")
            if not root:
                continue
            normalised_root = _normalize_path(root)
            if normalised_root == normalised_input:
                return entry.name
        except (json.JSONDecodeError, OSError):
            continue

    # Fallback: check WorkspaceRegistry
    try:
        from thoughtmachine.workspace_registry import WorkspaceRegistry
        registry = WorkspaceRegistry.get_default()
        entry = registry.resolve_by_root(workspace_path)
        if entry is not None:
            return entry.id
    except Exception:
        pass

    return None


def _resources_dir() -> Path:
    """Return the absolute path to the project-level ``resources/`` directory.

    Uses ``importlib.resources.files`` to locate the ``thoughtmachine`` package,
    then resolves ``../resources/`` relative to it.  This works both during
    development and after ``pip install`` (package data).
    """
    import importlib.resources as pkg_resources

    pkg_path = pkg_resources.files("thoughtmachine")
    return Path(str(pkg_path)).resolve().parent / "resources"


def _registry_root_path(workspace_id: str) -> Optional[str]:
    """Return the workspace's host directory from the registry, or ``None``.

    The registry (``state/workspace_registry.json`` → ``root_path``) is the
    single owner of "where this workspace lives on the host", and the same
    value the UI and the container mount use.  ``config.json`` ``root`` is
    seeded from it so the two stores agree: ``host_port._workspace_root``
    reads ``root`` live and refuses to run ``host_bash`` without it.

    Best-effort by contract: bootstrapping must never fail because the
    registry is missing, corrupt or unavailable, so every fault collapses to
    ``None`` and the caller omits the key (readers fail closed on absence).
    """
    try:
        entry = WorkspaceRegistry.get_default().get_workspace(workspace_id)
    except Exception:  # pragma: no cover - defensive (corrupt registry)
        return None
    root = getattr(entry, "root_path", None)
    if not isinstance(root, str) or not root.strip():
        return None
    return root


def ensure_workspace_dirs(workspace_id: str) -> List[str]:
    """
    Bootstrap a workspace's default files.

    Creates ``~/.thoughtmachine/workspaces/{workspace_id}/`` if it does not
    exist and idempotently creates the following default files **if they do
    not already exist**:

    * ``capabilities.json`` — fully permissive workspace capabilities
    * ``Dockerfile`` — copied from ``resources/default_dockerfile.txt``
    * ``requirements.txt`` — copied from ``<repo_root>/requirements.txt``
    * ``domain_allowlist.json`` — empty JSON array ``[]``
    * ``workers.json`` — default template worker from worker_templates/ (default)
    * ``mcp_servers.json`` — empty JSON array ``[]``
    * ``config.json`` — framework-default permission ceiling under the
      ``permissions`` key (the ``FRESH_WORKSPACE_DEFAULT_PERMISSIONS`` map:
      filesystem/git ``read``, network/mcp/host_bash ``banned``, container
      ``False``).  A missing file OR a present file with no ``permissions`` key
      both make the security gate fail closed to deny-all.  When the workspace
      is registered, the registry's ``root_path`` is seeded as the top-level
      ``root`` key as well (the host directory ``host_bash`` anchors cwd in).
      ``git_identity`` is always seeded with ``DEFAULT_GIT_IDENTITY`` (the
      fictional ``ThoughtMachine Agent <agent@thoughtmachine.local>``) so a
      fresh workspace can commit out of the box, and so the UI has a key to
      edit.  A caller-supplied identity always wins; a blank/incomplete pair
      written by the operator still means "not configured" and commits fall
      through to git's own identity resolution.

    No subdirectories (e.g. ``sessions/``, ``state/``, ``knowledge/``) are
    created inside the workspace config directory.

    After bootstrapping, a safeguard logs warnings for any files or folders
    in the workspace directory that are not in the expected set, but does
    **not** delete them.

    Returns a list of created paths (directories and files).
    """
    base = _workspace_dir(workspace_id)
    created: List[str] = []

    # ── Base directory ───────────────────────────────────────────────────
    if not base.exists():
        base.mkdir(parents=True, exist_ok=True)
        created.append(str(base))

    # ── Default capabilities ─────────────────────────────────────────────
    caps_path = base / "capabilities.json"
    if not caps_path.exists():
        caps_path.write_text(
            json.dumps(WorkspaceCapabilities.default().to_dict(), indent=2),
            encoding="utf-8",
        )
        created.append(str(caps_path))

    # ── Dockerfile (copy from resources/default_dockerfile.txt) ───────────
    dockerfile_path = base / "Dockerfile"
    if not dockerfile_path.exists():
        resources_root = _resources_dir()
        src_dockerfile = resources_root / "default_dockerfile.txt"
        if src_dockerfile.exists():
            shutil.copy2(str(src_dockerfile), str(dockerfile_path))
            created.append(str(dockerfile_path))

    # ── requirements.txt (copy from <repo_root>/requirements.txt) ─────────
    requirements_path = base / "requirements.txt"
    _copy_resource(
        _resources_dir().parent / "requirements.txt",
        requirements_path,
        False,
        created,
    )

    # ── domain_allowlist.json (empty array) ───────────────────────────────
    domain_allowlist_path = base / "domain_allowlist.json"
    if not domain_allowlist_path.exists():
        domain_allowlist_path.write_text("[]", encoding="utf-8")
        created.append(str(domain_allowlist_path))

    # ── .git shadow mask (zero-byte regular file) ──────────────────────────
    # One authority (``ensure_git_shadow_mask``) owns the shape, so a workspace
    # directory that ALREADY exists -- provisioned before this file existed --
    # is seeded exactly like a fresh one, instead of only the fresh path being
    # covered.  Listed as "created" only when the mask was not already a regular
    # file, preserving the returned-list contract.
    git_shadow_mask = git_shadow_mask_path(workspace_id)
    if not git_shadow_mask.is_file():
        ensure_git_shadow_mask(workspace_id)
        created.append(str(git_shadow_mask))

    # ── workers.json (template workers) ────────────────────────────
    workers_path = base / "workers.json"
    if not workers_path.exists():
        workers_data = _build_default_workers()
        _atomic_write_json(workers_path, workers_data)
        created.append(str(workers_path))

    # ── mcp_servers.json (empty array) ────────────────────────────────────
    mcp_servers_path = base / "mcp_servers.json"
    if not mcp_servers_path.exists():
        mcp_servers_path.write_text("[]", encoding="utf-8")
        created.append(str(mcp_servers_path))

    # ── config.json (workspace ceiling source) ────────────────────────────
    # The permission store reads ``workspaces/<id>/config.json`` as the
    # workspace ceiling; a MISSING file raises in
    # ``permission_store.workspace_ceiling`` and the security gate then fails
    # CLOSED to deny-all.  A present file that carries no ``permissions`` key
    # is treated the same way (fail closed): an empty ceiling is NO LONGER read
    # as "no cap".  Seed the framework default EXPLICITLY
    # (``FRESH_WORKSPACE_DEFAULT_PERMISSIONS``) so a fresh workspace is capped
    # at the documented default instead of collapsing to deny-all, while still
    # leaving the file present for PUT /workspace to merge into.  Idempotent:
    # never overwrite an existing config.json.
    config_path = base / "config.json"
    if not config_path.exists():
        seed: Dict[str, Any] = {
            "permissions": dict(FRESH_WORKSPACE_DEFAULT_PERMISSIONS),
            # Seeded with the fictional default author (D1) so a fresh
            # workspace can commit out of the box on a machine with no global
            # git identity -- for ``git_write`` AND for a plain ``git commit``
            # in the container (``infra.container_env.workspace_git_identity``
            # reads this key live and exports GIT_AUTHOR_*/GIT_COMMITTER_*).
            # Seeded only when config.json is ABSENT, so an operator-supplied
            # identity is never overwritten.  A blank pair (the UI "unset"
            # state) is still read as "not configured" by both readers.
            "git_identity": dict(DEFAULT_GIT_IDENTITY),
        }
        # ``root`` is a hard requirement for host execution: ``host_port``
        # reads it live and refuses a workspace without one.  Seeding it here
        # means every creation path that registers and then bootstraps
        # (POST /api/workspace, server auto-register, session creation)
        # persists it, not just the ones that remember to write config.json.
        registry_root = _registry_root_path(workspace_id)
        if registry_root is not None:
            seed["root"] = registry_root
        _atomic_write_json(config_path, seed)
        created.append(str(config_path))

    # ── Safeguard: warn about unexpected items ────────────────────────────
    _safeguard_workspace_dir(base)

    return created


# ── Worker template helpers ───────────────────────────────────────────────────


def _load_template_workers(include_bundled: bool = True) -> list[dict]:
    """
    Load template worker definitions from disk.

    Checks ``~/.thoughtmachine/worker_templates/`` first, then falls back to
    ``resources/worker_templates/``.  Each ``.json`` file is parsed, validated
    with ``WorkerDefinition.model_validate()``, and converted to a dict.  Invalid
    templates are logged as warnings and skipped.

    Returns:
        A list of dicts (valid template workers).
    """
    logger = logging.getLogger(__name__)

    # Determine which directory to read templates from
    user_template_dir = _user_dir() / "worker_templates"
    if user_template_dir.is_dir() and any(user_template_dir.iterdir()):
        template_dir = user_template_dir
    elif include_bundled:
        template_dir = _resources_dir() / "worker_templates"
    else:
        return []

    if not template_dir.is_dir():
        return []

    workers: list[dict] = []

    for fpath in sorted(template_dir.iterdir()):
        if fpath.suffix != ".json":
            continue
        try:
            raw = json.loads(fpath.read_text(encoding="utf-8"))
            validated = _validate_worker_dict(raw)
            if validated is None:
                logger.warning(
                    "Skipping invalid worker template %s (missing required fields)",
                    fpath.name,
                )
                continue
            workers.append(validated)
        except Exception as exc:
            logger.warning(
                "Skipping invalid worker template %s: %s", fpath.name, exc
            )

    return workers


def _build_default_workers() -> list[dict]:
    """
    Build the default workers list for a freshly bootstrapped workspace.

    Loads the default template workers from worker_templates/ first.
    If that produces nothing (e.g. package resources are not accessible),
    falls back to a hardcoded default worker definition so the workspace
    always has at least one usable worker.
    """
    result: list[dict] = []
    existing_names: set[str] = set()

    for template in _load_template_workers():
        if template["name"] not in existing_names:
            result.append(template)
            existing_names.add(template["name"])

    # Hardcoded fallback if template loading produced nothing.
    # This ensures workers.json is never empty — every workspace
    # always has at least a default worker.
    if not result:
        result.append({
            "name": "default",
            "description": "General-purpose worker sub-agent",
            "system_prompt": (
                "You are a capable autonomous sub-agent of ThoughtMachine. "
                "Complete the task given to you thoroughly, using all available tools. "
                "Think, research, write, edit, test, review. "
                "When finished, use the Respond tool to return your final result. "
                "Be concise but complete. "
                "Do not ask the user for clarification — the main agent already understood the request."
            ),
            "tools": [],
        })

    return result


def _atomic_write_json(path: Path, data: list) -> None:
    """
    Write *data* as pretty-printed JSON to *path*, atomically.

    Writes to a ``.tmp`` file first, then renames it over the target.
    """
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps(data, indent=2, default=str),
        encoding="utf-8",
    )
    os.replace(str(tmp_path), str(path))


def _safeguard_workspace_dir(base: Path) -> None:
    """
    Log a warning for each item in *base* that is not in the allowed set.

    Allowed file names:
        capabilities.json, Dockerfile, domain_allowlist.json,
        workers.json, mcp_servers.json

    Allowed directories:
        workers, sessions, images (the durable pasted-image store)

    This is a read-only check — no items are deleted or moved.
    """
    allowed = {
        ".git-shadow-mask",
        "capabilities.json",
        "config.json",
        "Dockerfile",
        "domain_allowlist.json",
        "requirements.txt",
        "workers.json",
        "workers",
        "mcp_servers.json",
        "workspace_identity.json",
        "sessions",
        "images",
    }
    if not base.is_dir():
        return
    for item in base.iterdir():
        if item.name not in allowed:
            logging.warning(
                "Unexpected item in workspace config dir (%s): %s",
                base,
                item.name,
            )
