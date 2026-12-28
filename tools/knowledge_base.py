"""
Knowledge Base Tool.

Provides a project notebook with persistent, domain-organized Markdown files
for architecture notes, development guides, roadmaps, bug tracking, lessons
learned, and task management.
"""

import ast
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, ClassVar, List, Dict, Mapping, Optional, Tuple, get_args

import re as _re

from pydantic import Field

from .base import ToolBase

# --- kb_schema: shared schema helpers (fail-soft) ---
# Front matter, discovery, staleness and badges live in the sibling module so
# every KB surface reads one format. Guarded the same way `tools/__init__.py`
# guards tool registration: a broken or missing schema module must never stop
# this tool from loading, and every new path below degrades to the
# pre-existing behaviour when it is None.
try:
    from . import kb_schema
except Exception:  # pragma: no cover - defensive
    kb_schema = None

# ---------------------------------------------------------------------------
# File-lock infrastructure for thread-safe writes
# ---------------------------------------------------------------------------
_file_locks: Dict[str, threading.Lock] = {}
_file_locks_lock = threading.Lock()


def _get_file_lock(file_path: str) -> threading.Lock:
    """Return a per-file reentrant lock, creating it if needed."""
    with _file_locks_lock:
        if file_path not in _file_locks:
            _file_locks[file_path] = threading.Lock()
        return _file_locks[file_path]


# Lazy import for global KB (avoids circular import at module level)
def _get_ensure_global_kb():
    from agent.knowledge.global_kb import ensure_global_kb
    return ensure_global_kb()


def _get_global_kb_root():
    from agent.knowledge.global_kb import get_global_kb_root
    return get_global_kb_root()

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Entry-block parsing for `mode=archive`
# ---------------------------------------------------------------------------
# `mode=append` writes entries shaped `## YYYY-MM-DD — <summary>` followed by
# the body. Archive treats every `## ` heading line as a block boundary and only
# moves blocks whose heading starts with a parseable ISO date; anything else
# (structural sections, prose headings, unparseable dates) stays in place.
_KB_HEADING_RE = _re.compile(r"^##[ \t]+(.*)$", _re.MULTILINE)
_KB_ENTRY_DATE_RE = _re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?![0-9])")
_KB_ARCHIVE_DEFAULT_DAYS = 30

# --- kb_schema: health/tree reporting knobs ---
_KB_REPORT_CAP = 20            # detail lines listed per report section
_KB_LIFETIME_WINDOW_DAYS = 30  # `Lifetime:` horizon applied to `expires_when`
_KB_STALENESS_CAUSE_CAP = 5    # distinct causes listed per `Problems:` aggregate

# --- permission category per `mode` -----------------------------------------
# One table for the whole tool: `get_required_categories` reads it, and the
# import-time check at the bottom of this module refuses to load a table that
# has drifted from the `mode` Literal.
#
# `status`, `summary` and `health` map to an EMPTY list on purpose: empty means
# "no category required", NOT "unknown". An unknown mode is the fail-closed
# branch inside `get_required_categories`, which returns the WRITE category and
# never `[]`.
_MODE_PERMISSION_CATEGORIES: dict[str, list[str]] = {
    "read": ["filesystem:read"],
    "search": ["filesystem:read"],
    "list": ["filesystem:read"],
    "append": ["filesystem:write"],
    "update": ["filesystem:write"],
    "create_domain": ["filesystem:write"],
    "archive": ["filesystem:write"],
    "report_friction": ["filesystem:write"],
    "verify": ["filesystem:write"],
    "status": [],
    "summary": [],
    "health": [],
}


def _declared_kb_modes() -> Tuple[str, ...]:
    """Members of the ``mode`` Literal declared on ``KnowledgeBaseTool``.

    Primary source is the pydantic v2 field annotation (``typing.get_args`` on
    ``model_fields["mode"].annotation``); the class source is parsed with
    :mod:`ast` only when that yields nothing. Neither path imports another
    module nor spawns anything.
    """
    tool_cls = globals().get("KnowledgeBaseTool")
    field = getattr(tool_cls, "model_fields", {}).get("mode") if tool_cls else None
    members = get_args(getattr(field, "annotation", None))
    if members:
        return tuple(str(member) for member in members)

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "mode"):
            annotation = node.annotation
            if not isinstance(annotation, ast.Subscript):
                continue
            elements = (annotation.slice.elts
                        if isinstance(annotation.slice, ast.Tuple)
                        else [annotation.slice])
            found = tuple(element.value for element in elements
                          if isinstance(element, ast.Constant)
                          and isinstance(element.value, str))
            if found:
                return found
    return ()


def _assert_mode_table_matches_literal() -> None:
    """Fail the import when the table and the ``mode`` Literal disagree."""
    declared = set(_declared_kb_modes())
    assert declared, (
        "tools/knowledge_base.py: could not read the `mode` Literal from "
        "KnowledgeBaseTool.model_fields or from the class source"
    )
    missing = sorted(declared - set(_MODE_PERMISSION_CATEGORIES))
    extra = sorted(set(_MODE_PERMISSION_CATEGORIES) - declared)
    assert not missing and not extra, (
        "tools/knowledge_base.py: _MODE_PERMISSION_CATEGORIES is out of step "
        f"with the KnowledgeBaseTool.mode Literal -- missing modes: {missing!r}; "
        f"modes not in the Literal: {extra!r}"
    )


def _kb_split_blocks(content: str) -> Tuple[str, List[Tuple[str, str]]]:
    """Split *content* into ``(preamble, [(heading_text, block_text), ...])``.

    ``block_text`` runs from a ``## `` heading line up to the next ``## ``
    heading (or EOF), so ``preamble + "".join(block_text ...)`` reproduces
    *content* byte-for-byte.
    """
    matches = list(_KB_HEADING_RE.finditer(content))
    if not matches:
        return content, []
    preamble = content[: matches[0].start()]
    blocks: List[Tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        blocks.append((match.group(1).strip(), content[match.start():end]))
    return preamble, blocks


# --- kb_schema: front-matter reader ---
def _kb_front_matter(path: Path) -> dict:
    """Return the front matter of *path* (``{}`` when absent or unreadable)."""
    if kb_schema is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return kb_schema.parse_front_matter(text)[0]


def _kb_front_matter_body_offset(text: str) -> int | None:
    """Return the raw offset where the BODY after the front matter starts.

    ``None`` when *text* has no closed ``---`` block (a legacy doc, or one whose
    block is never closed) -- exactly when there is no front matter to rewrite.
    The offset is measured on the RAW text, right after the closing delimiter
    line's newline, so ``text[offset:]`` is the body BYTE-FOR-BYTE.
    ``kb_schema.parse_front_matter`` rebuilds the body by re-joining its lines
    (``\r`` dropped, one leading newline eaten), so re-rendering over THAT body
    would rewrite the body too on a CRLF file or one that opens with a blank
    line -- exactly the silent edit this offset avoids.
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            offset = sum(len(line) + 1 for line in lines[: index + 1])
            return min(offset, len(text))
    return None


def _kb_staleness_cause(reason: str) -> str:
    """Collapse one per-file ``unknown`` reason into one reportable CAUSE.

    ``kb_schema.staleness`` explains an ``unknown`` verdict per file, and one of
    those reasons embeds the offending value, so aggregating on the raw text
    would emit one line per file. The cause is what a reader can act on.
    """
    reason = (reason or "").strip()
    if reason.startswith("unparseable last_verified"):
        return "unparseable last_verified"
    return reason or "unspecified"


# --- mode=verify: what a `verified_against` entry is NOT ---------------------
# The stamp names files a reader can re-open, so glob metacharacters, shell
# redirection characters, whitespace, a trailing '/' (a directory or prefix) and
# a ref-shaped `dev@<sha>` with no '/' at all are refused as NON-PATHS.  That is
# a different defect from "the path is not on disk", and the two must not be
# reported as one: a glob reported as "missing" names the wrong defect.
# Three SHAPE refusals follow, each naming its own defect: a comma or a quote
# (`kb_schema._render_value` quotes such a scalar and `_parse_scalar` splits on
# ',' before unquoting, so the written stamp would not read back as the entry
# passed in), an absolute path (`Path.__truediv__` discards the left operand, so
# `/etc/passwd` would be existence-checked OUTSIDE the workspace root), and a
# '..' segment (which escapes the workspace root the same way).
_KB_VERIFY_NONPATH_CHARS = ("*", "?", "<", ">", "|")


def _kb_verify_entry_defect(entry: str) -> str | None:
    """Return why *entry* is not a plain artefact path; ``None`` when it is."""
    if not isinstance(entry, str) or not entry:
        return "it is empty"
    if any(ch.isspace() for ch in entry):
        return "it contains whitespace"
    for char in _KB_VERIFY_NONPATH_CHARS:
        if char in entry:
            return f"it contains {char!r} (a glob or shell metacharacter)"
    if entry.endswith("/"):
        return "it ends with '/' (a directory or a path prefix, not a file path)"
    if "@" in entry and "/" not in entry:
        return "it contains '@' and no '/', so it is a ref or a handle, not a path"
    if "," in entry or '"' in entry or "'" in entry:
        return "it contains a comma or a quote, which the front-matter list format cannot round-trip"
    if entry.startswith("/"):
        return "it is an absolute path, not workspace-relative"
    if ".." in entry.split("/"):
        return "it contains a '..' segment, which escapes the workspace root"
    return None


def _kb_atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically (temp file in the same dir + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


# ---------------------------------------------------------------------------
# Checkout discovery for the workspace KB root (pure filesystem, no git binary)
# ---------------------------------------------------------------------------
# The workspace KB lives at ``<checkout>/.thoughtmachine/knowledge``. When a
# session works in a *linked worktree* of the registered workspace (or in the
# registered workspace itself) the KB must be anchored to the checkout the
# caller is actually in -- otherwise a write performed from worktree A lands in
# checkout B, where no ``read`` from A will ever find it.
#
# The checkout is discovered without the ``git`` binary, using the two
# filesystem shapes git produces:
#   * main checkout: ``<tree>/.git`` is a DIRECTORY
#   * linked worktree: ``<tree>/.git`` is a FILE holding ``gitdir: <path>``,
#     where ``<path>`` is normally ``<main>/.git/worktrees/<name>``
#
# Switching roots is only ever allowed between two checkouts of the SAME
# repository (identical main checkout), so an unrelated repository can never
# capture the KB.


def _kb_git_dir(tree: Path) -> Optional[Path]:
    """Return the git dir of *tree* (a directory holding ``.git``), or None."""
    dot_git = tree / ".git"
    try:
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            text = dot_git.read_text(encoding="utf-8", errors="replace")
            for line in text.splitlines():
                if line.startswith("gitdir:"):
                    raw = line[len("gitdir:"):].strip()
                    if not raw:
                        return None
                    git_dir = Path(raw)
                    # Relative pointers are relative to the tree itself.
                    if not git_dir.is_absolute():
                        git_dir = tree / git_dir
                    return git_dir
    except OSError:
        return None
    return None


def _kb_git_tree(path) -> Optional[Path]:
    """Walk up from *path* to the nearest directory containing ``.git``.

    Returns the (symlink-resolved) tree root, or None when *path* is not inside
    any checkout.
    """
    try:
        current = Path(path).resolve()
    except OSError:
        return None
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _kb_main_checkout(tree: Optional[Path]) -> Optional[Path]:
    """Return the main checkout *tree* belongs to, or None when undeterminable.

    ``<main>/.git`` (directory) -> ``<main>``;
    ``<main>/.git/worktrees/<name>`` (gitdir pointer) -> ``<main>``.
    """
    if tree is None:
        return None
    git_dir = _kb_git_dir(tree)
    if git_dir is None:
        return None
    if git_dir.name == ".git":
        return git_dir.parent
    if git_dir.parent.name == "worktrees" and git_dir.parent.parent.name == ".git":
        return git_dir.parent.parent.parent
    return None


def _kb_same_checkout(left: Optional[Path], right: Optional[Path]) -> bool:
    """True when both trees are (worktrees of) the same repository."""
    if left is None or right is None:
        return False
    left_main = _kb_main_checkout(left)
    right_main = _kb_main_checkout(right)
    if left_main is None or right_main is None:
        return False
    try:
        return os.path.realpath(left_main) == os.path.realpath(right_main)
    except OSError:
        return False


def _kb_workspace_kb_root(registered_root: Optional[str]) -> Path:
    """Resolve the workspace KB root for the current caller.

    * *registered_root* (the session's workspace root) is the default anchor.
    * When the caller's current directory is inside a checkout of the SAME
      repository as *registered_root* -- the registered workspace itself or a
      linked worktree of it -- the caller's own checkout wins, so reads and
      writes made from a worktree stay in that worktree.
    * A caller in an unrelated repository, or outside any checkout, can never
      re-target the KB: the registered root is kept.
    """
    caller_tree = _kb_git_tree(Path.cwd())

    if registered_root:
        base = Path(registered_root)
        registered_tree = _kb_git_tree(base)
        if _kb_same_checkout(caller_tree, registered_tree):
            base = caller_tree
        return base / ".thoughtmachine" / "knowledge"

    # No registered workspace: historical behaviour, the caller's cwd.
    return Path.cwd() / ".thoughtmachine" / "knowledge"


# Hardcoded domain registry mapping domain names to relative file paths
DOMAINS: Dict[str, str] = {
    "system_architecture": "project/system_architecture.md",
    "development_guides": "project/development_guides.md",
    "roadmap": "project/roadmap.md",
    "bugs_and_fixes": "personal/bugs_and_fixes.md",
    "lessons_learned": "personal/lessons_learned.md",
    "task_tracker": "personal/task_tracker.md",
}

# Template headers for each domain file (used when creating missing files)
DOMAIN_TEMPLATES: Dict[str, str] = {
    "system_architecture": (
        "# System Architecture\n\n"
        "Key architectural decisions, component relationships, and data flow patterns.\n\n"
        "## Current Status\n"
        "- No architecture notes recorded yet.\n\n"
        "## Components\n"
        "(To be populated)\n\n"
        "## Data Flow\n"
        "(To be populated)\n"
    ),
    "development_guides": (
        "# Development Guides\n\n"
        "Coding conventions, setup instructions, and development workflows.\n\n"
        "## Current Status\n"
        "- No guides recorded yet.\n\n"
        "## Setup\n"
        "(To be populated)\n\n"
        "## Conventions\n"
        "(To be populated)\n\n"
        "## Workflows\n"
        "(To be populated)\n"
    ),
    "roadmap": (
        "# Roadmap\n\n"
        "Project milestones, planned features, and long-term goals.\n\n"
        "## Current Status\n"
        "- No roadmap items recorded yet.\n\n"
        "## Upcoming Milestones\n"
        "(To be populated)\n\n"
        "## Future Ideas\n"
        "(To be populated)\n"
    ),
    "bugs_and_fixes": (
        "# Bugs and Fixes\n\n"
        "Record of bugs encountered, root causes, and fixes applied.\n\n"
        "## Current Status\n"
        "- No bugs recorded yet.\n\n"
        "## Open Bugs\n"
        "(To be populated)\n\n"
        "## Fixed\n"
        "(To be populated)\n"
    ),
    "lessons_learned": (
        "# Lessons Learned\n\n"
        "Insights, gotchas, and recurring patterns discovered during development.\n\n"
        "## Current Status\n"
        "- No lessons recorded yet.\n\n"
        "## Lessons\n"
        "(To be populated)\n"
    ),
    "task_tracker": (
        "# Task Tracker\n\n"
        "Current tasks, phased plans, and open items.\n\n"
        "## Current Status\n"
        "- No active tasks. Ready for new work.\n\n"
        "## Active Tasks\n"
        "(To be populated)\n\n"
        "## Completed\n"
        "(To be populated)\n"
    ),
}


def _kb_match_domain_key_ci(kb: Dict[str, Path], name: str) -> Optional[str]:
    """Case-insensitive twin of ``kb_schema.resolve``: return the REAL key, or None.

    Every mode lowercases its ``domain`` argument before resolving
    (``self.domain.lower().replace(" ", "_")``), while the keys produced by
    ``kb_schema.discover`` keep the real on-disk name (``project/LOG`` for
    ``project/LOG.md``).  A domain whose file name carries capitals was
    therefore unreachable under every spelling of itself.  This walks the same
    two shapes ``kb_schema.resolve`` does -- exact key, then unique path suffix
    -- ignoring case, and answers with the key the file ACTUALLY has.

    Returns ``None`` when nothing matches OR when the match is ambiguous (two
    keys differing only in case), so a case-insensitive hit is never a guess.
    """
    if not name:
        return None

    key = name.strip().replace("\\", "/")
    while key.startswith("./"):
        key = key[2:]
    if key.endswith(".md"):
        key = key[:-3]
    folded = key.casefold()
    if not folded:
        return None

    exact = [k for k in sorted(kb) if k.casefold() == folded]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None  # ambiguous: several keys differing only in case

    suffix = "/" + folded
    matches = [k for k in sorted(kb) if k.casefold().endswith(suffix)]
    if len(matches) == 1:
        return matches[0]
    return None


class KnowledgeBaseTool(ToolBase):
    """
    PROJECT NOTEBOOK — Persistent, domain-organized knowledge base.

    Use this tool to store and retrieve project information that persists
    across sessions. The knowledge base lives in `.thoughtmachine/knowledge/`
    (workspace scope) or `~/.thoughtmachine/global/` (global scope).
    Use the ``scope`` parameter (``workspace`` or ``global``) to select which KB to use.

    **Workspace scope:** Local to the project, organized into domains:
    **Global scope:** User-wide, shared across all projects, with ``system/`` (read-only built-in reference)
    and ``user/`` (read-only personal notes) subdirectories. The global KB is
    read-only for agents: append/update/create_domain/verify are refused there; use
    scope=workspace for writable notes.
      - **system_architecture** (`project/system_architecture.md`): Architectural decisions and component relationships
      - **development_guides** (`project/development_guides.md`): Coding conventions and workflows
      - **roadmap** (`project/roadmap.md`): Milestones and future plans
      - **bugs_and_fixes** (`personal/bugs_and_fixes.md`): Bug logs and fixes applied
      - **lessons_learned** (`personal/lessons_learned.md`): Insights and recurring patterns
      - **task_tracker** (`personal/task_tracker.md`): Current tasks and open items

    Modes:
      - **list**: List all domains with last-modified dates (``tree=true`` renders
        an indented navigation tree with a tier/staleness/owner badge per file)
      - **read**: Return full content of a domain file (supports optional max_tokens and section parameters)
      - **append**: Append a timestamped entry to a domain file (supports ``append_section`` for section-targeted appends)
      - **update**: Replace a section's content in a domain file
      - **status**: Show current status from task_tracker + recent entries across all files
      - **health**: Schema/health report (front matter, tiers, staleness, links); read-only
      - **search**: Search all KB files for a query (substring, case-insensitive)
      - **create_domain**: Create a new domain file
      - **archive**: Move dated entries older than ``older_than_days`` (default 30) out of a domain file into ``_archive/``
      - **summary**: Return a lightweight section index of a domain file
      - **report_friction**: Record a tool, permission or protocol limitation that
        stopped you from completing the task. Appends ONE line to the workspace
        friction ledger; append-only, never edited.
      - **verify**: Re-stamp ONE workspace-scope domain file's front matter --
        ``last_verified`` becomes today, ``verified_against`` becomes the
        artefact paths passed in ``verified_against``, and ``verified_blobs``
        records the git blob sha of each entry that resolves (``<path>=<sha>``;
        an entry with no resolvable sha is left out, date-covered only) --
        leaving the body byte-for-byte untouched. Workspace scope only (the global KB is read-only
        for agents, so a global-scope verify is refused). Every entry must be an
        existing path under the workspace root: a value that is not a path at all
        (a glob such as ``tools/*.py``, a ref such as ``dev@66c94a95``, whitespace,
        a trailing ``/``, a comma or a quote, an absolute path or a ``..``
        segment) is refused as a non-path entry, and one that is a
        path but not on disk is refused as missing; an empty ``verified_against``
        and a file with no front matter are refused too. Nothing is written when
        a call is refused.

    Evidence classes:

      - **[MEASURED]** the claim is backed by an artefact a reader can re-read or re-run
      - **[INFERRED]** derived from something measured, with the reasoning written down
      - **[PLAN]** intended future work; intent, not fact
      - **[REFUTED]** a claim that is demonstrably false, kept so it is not re-invented
      - **[UNVERIFIED]** believed, but no written record found; treat as a hypothesis

      The tag has to OPEN a line - `^[CLASS] `, uppercase in brackets at the start
      of the line, then a space or tab, then the claim. A class inside a sentence,
      in backticks, or with nothing after it classifies nothing. create_domain,
      append and update refuse content carrying no tag, and write nothing. Escape
      hatch for emergencies: env `TM_KB_EVIDENCE_OFF=1` skips the gate.

      Field notes: one row per real KB field session goes to
      `project/kb_field_evaluation.md` - read that file's own rubric before
      adding a row. A tool or protocol limitation that stopped you mid-task is
      not a row there; that is what report_friction is for.
    """

    @classmethod
    def get_required_categories(cls, params: dict | None = None) -> list[str]:
        """Return the permission categories required for each KB operation.

        The mode -> category table is :data:`_MODE_PERMISSION_CATEGORIES`:
        ``read``/``search``/``list`` require ``filesystem:read``;
        ``append``/``update``/``create_domain``/``archive``/``report_friction``/
        ``verify`` require ``filesystem:write``; ``status``/``summary``/
        ``health`` require no category at all.

        FAIL-CLOSED: a mode that is not in the table -- including a missing or
        empty ``mode``, and ``params=None`` -- is treated as a WRITE and returns
        ``["filesystem:write"]``. Returning ``[]`` there would grant every
        operation, and raising would surface at dispatch time
        (``agent/core/tool_executor.py`` calls this before the tool runs), so
        the stricter category is the only safe answer. Each call returns a
        fresh list, so a caller can never mutate the shared table.
        """
        categories = _MODE_PERMISSION_CATEGORIES.get((params or {}).get("mode", ""))
        if categories is None:
            return ["filesystem:write"]
        return list(categories)

    tool: Literal["KnowledgeBase"] = "KnowledgeBase"

    # Security capabilities required by this tool
    requires_capabilities: ClassVar[List[str]] = ["read_files", "write_files"]

    mode: Literal["list", "read", "append", "update", "status", "search", "create_domain", "summary", "archive", "health", "report_friction", "verify"] = Field(
        ..., description="Operation mode: list (with optional tree), read (with optional max_tokens and section), append (with optional append_section for section-targeted appends), update, status, search, create_domain, summary, archive (with optional older_than_days, default 30), health, report_friction (record a tool/permission/protocol limitation), or verify (re-stamp one workspace domain file's last_verified and verified_against, with required verified_against, plus the verified_blobs content hash of each entry that resolves)"
    )
    domain: Optional[str] = Field(
        None,
        description=(
            "Domain name (required for read/append/update). "
            f"Valid values: {', '.join(sorted(DOMAINS.keys()))}"
        ),
    )
    entry: Optional[str] = Field(
        None,
        description="Content to append (required for append mode). Use for recording bugs, lessons, etc.",
    )
    summary: Optional[str] = Field(
        None,
        description="Optional one-line summary for the appended entry. If omitted, derived from first 60 chars of entry.",
    )
    section: Optional[str] = Field(
        None,
        description=(
            "Section header for update or read mode. In update mode (required): the section to replace. "
            "In read mode (optional): extract only this section's content."
        ),
    )
    new_content: Optional[str] = Field(
        None,
        description="New content to replace the section with (required for update mode).",
    )
    max_tokens: Optional[int] = Field(
        None,
        description=(
            "Optional max token limit for read mode. When set, content is truncated to this limit. "
            "Token estimation uses ~4 chars per token (len(content)//4)."
        ),
    )
    query: Optional[str] = Field(
        None,
        description="Search term (required for search mode). Case-insensitive substring match across all KB files.",
    )
    category: Optional[str] = Field(
        None,
        description="Category for create_domain mode: 'project' (shared) or 'personal' (private). Defaults to 'personal'.",
    )
    description: Optional[str] = Field(
        None,
        description="One-line description for the new domain (used in create_domain mode).",
    )
    friction: Optional[str] = Field(
        None,
        description="One-line description of the friction encountered (required for report_friction mode).",
    )
    error_type: Optional[str] = Field(
        None,
        description="Optional friction category for report_friction mode (e.g. tool_gap, permission, protocol). Unknown values are recorded verbatim; defaults to 'other'.",
    )
    seat: Optional[str] = Field(
        None,
        description="Optional seat/agent name reporting the friction. Defaults to 'unattributed'.",
    )
    append_section: Optional[str] = Field(
        None,
        description=(
            "Optional heading for append mode. If provided, the entry will be "
            "inserted under this ## heading (creating it if missing). "
            "Ignored unless mode=append."
        ),
    )
    older_than_days: Optional[int] = Field(
        None,
        description=(
            "Archive mode: move dated entries older than this many days out of the "
            "domain file. Defaults to 30 when omitted."
        ),
    )
    verified_against: Optional[List[str]] = Field(
        None,
        description=(
            "Verify mode: the artefact paths (relative to the workspace root) this "
            "domain file's content was just checked against. Required and must name "
            "at least one existing file: each entry is existence-checked before any "
            "byte is written, and the list is written into the front matter as "
            "`verified_against`. Ignored unless mode=verify."
        ),
    )
    scope: Literal["workspace", "global"] = Field(
        "workspace",
        description=(
            "Which knowledge base to use: workspace (project-local, "
            ".thoughtmachine/knowledge/) or global (user-wide, "
            "~/.thoughtmachine/global/, read-only for agents: writes are "
            "refused there, use workspace for writable notes)."
        ),
    )
    tree: bool = Field(
        False,
        description=(
            "List mode: render an indented navigation view of the workspace KB "
            "with a per-file [tier | staleness | owner] badge instead of the "
            "domain table. Ignored for scope=global."
        ),
    )

    def execute(self) -> str:
        """
        Execute the knowledge base operation based on self.mode.
        """
        self._log_debug(f"KnowledgeBaseTool.execute called with mode='{self.mode}', domain='{self.domain}'")

        write_modes = ("append", "update", "create_domain", "archive", "report_friction", "verify")

        # Resolve the knowledge base root directory
        kb_root: Optional[Path] = None
        if self.scope == "global":
            # Read modes resolve the root WITHOUT initializing, so no
            # directories or files are created on a read-only operation.
            # Write modes resolve no root at all: the global KB is read-only
            # for agents (refused right after the permission gate below), so
            # nothing may be materialised there before that gate has run.
            if self.mode not in write_modes:
                from agent.knowledge.global_kb import GLOBAL_KB_DIR
                kb_root = GLOBAL_KB_DIR
            init_result = None  # global KB is self-initialising
        else:
            # === ONE root for files AND notes ===
            # The KB root is anchored at exactly the same resolved root every
            # file tool is anchored at. It used to be overridden by an
            # injected `worktree_root`, which put notes in a `.worktrees/<uuid>`
            # tree while the session's files were edited in the registered
            # workspace root -- two roots, one workspace. That override is gone.
            # An unprovable `worktree_root` still refuses (fail closed).
            try:
                ws_path = self._resolve_workspace_root()
            except ValueError as exc:
                return json.dumps({"error": f"Error: {exc}"})

            # No worktree override. `_kb_workspace_kb_root` still applies its
            # own pre-existing rule (a caller whose cwd is a checkout of the
            # SAME repository keeps its notes there); `worktree_root` no
            # longer feeds into it.
            kb_root = _kb_workspace_kb_root(ws_path)
            # The skeleton is materialised only AFTER the permission gate below.
            init_result = None

        # Atomic permission re-check for write modes
        mode = self.mode

        # ── Workspace-scope filesystem grain gate ─────────────────────────
        # Workspace-scoped KB reads AND writes obey the `filesystem` grain.
        # This gate is ADDITIVE over the historical all-scope write check:
        # non-workspace write modes (global included) still run the
        # historical atomic `filesystem:write` check in the `elif` branch
        # below, so NO scope loses its previous permission enforcement.
        # Mirrors the shipped
        # gate in tools/git_info_tool.py (_filesystem_read_allowed /
        # _filesystem_read_gate_error): a missing `filesystem` key defers to
        # the out-of-band session mirror (legacy/direct callers), preserving
        # historical behaviour; read/search/list/summary/status need
        # filesystem:read and append/update/create_domain/archive/
        # report_friction/verify need filesystem:write.
        if self.scope == "workspace":
            from security.permission_axis import level_satisfies
            _kb_effective = self.effective_permissions or {}
            _kb_fs = _kb_effective.get("filesystem")
            if _kb_fs is not None:
                _kb_level = (
                    "write" if mode in write_modes
                    else ("read" if mode in ("read", "search", "list", "summary", "status") else None)
                )
                if _kb_level is not None:
                    if isinstance(_kb_fs, Mapping):
                        # ENTRY MAP (the canonical shape): decided by the
                        # ordered entry-policy layers, the same decision the
                        # outer gate and
                        # ``git_info_tool._filesystem_read_allowed`` take.
                        # ``level_satisfies`` is SCALAR-ONLY and answers
                        # False for every mapping, which refused every
                        # entry-map session.  ``is_worker=False``: an
                        # ``ask`` policy is deferred outward to the
                        # ToolExecutor prompt.
                        from security.resource_catalog import entry_map_label
                        from security.security_gate import _entry_ceiling_map
                        from thoughtmachine.security import evaluate_entry_policy

                        _kb_decision = evaluate_entry_policy(
                            "filesystem",
                            _kb_level,
                            _kb_effective,
                            _entry_ceiling_map(_kb_effective),
                            is_worker=False,
                        )
                        _kb_ok = _kb_decision.allowed or _kb_decision.prompt
                        # Never render a raw mapping as the session's grain.
                        _kb_label = entry_map_label("filesystem", _kb_fs)
                    else:
                        _kb_result = level_satisfies("filesystem", _kb_level, _kb_fs)
                        _kb_ok = _kb_result is True or _kb_result == "ASK"
                        _kb_label = _kb_fs
                    if not _kb_ok:
                        return json.dumps({
                            "error": (
                                f"Error: workspace KB requires filesystem:{_kb_level}; "
                                f"this session has filesystem:{str(_kb_label).lower()}"
                            )
                        })
        elif mode in write_modes:
            from security.security_gate import check_atomic_operation
            effective = self.effective_permissions or {}
            if not check_atomic_operation(
                "filesystem:write",
                effective,
                "KnowledgeBaseTool",
                f"{mode} in {getattr(self, 'domain', 'unknown')}"
            ):
                return json.dumps({"error": f"Atomic permission check failed: filesystem:write required for {mode}"})

        # ── Global KB is READ-ONLY for agents ─────────────────────────────
        # Checked AFTER the permission gate, so a genuinely unauthorised caller
        # still receives the permission error, and BEFORE anything touches the
        # filesystem: the refusal consults the non-initialising global root, so
        # a refused write neither syncs nor creates `~/.thoughtmachine/global/`.
        if self.scope == "global" and mode in write_modes:
            return json.dumps({"error": self._global_write_refusal()})

        # ── Materialise the workspace KB skeleton ─────────────────────────
        # Only once the gate above has passed. This used to run during root
        # resolution (i.e. BEFORE the gate), so a refused write still created
        # the `_initialize_kb` skeleton and left fingerprints on disk.
        if self.scope != "global" and mode in write_modes:
            init_result = self._initialize_kb(kb_root)
            if init_result:
                self._log_debug(f"Knowledge base initialized: {init_result}")

        # Dispatch to mode handler
        try:
            if self.mode == "list":
                return self._mode_list(kb_root)
            elif self.mode == "read":
                return self._mode_read(kb_root)
            elif self.mode == "append":
                return self._mode_append(kb_root)
            elif self.mode == "update":
                return self._mode_update(kb_root)
            elif self.mode == "status":
                return self._mode_status(kb_root)
            elif self.mode == "search":
                return self._mode_search(kb_root)
            elif self.mode == "create_domain":
                return self._mode_create_domain(kb_root)
            elif self.mode == "summary":
                return self._mode_summary(kb_root)
            elif self.mode == "archive":
                return self._mode_archive(kb_root)
            elif self.mode == "health":
                return self._mode_health(kb_root)
            elif self.mode == "report_friction":
                return self._mode_report_friction(kb_root)
            elif self.mode == "verify":
                return self._mode_verify(kb_root)
            else:
                return f"Unknown mode: {self.mode}. Supported modes: list, read, append, update, status, search, create_domain, summary, archive, health, report_friction, verify."
        except Exception as e:
            self._log_tool_error(f"Unexpected error in {self.mode} mode: {e}")
            return f"An unexpected error occurred: {e}. Please try again or check the knowledge base files."

    def _global_write_refusal(self) -> str:
        """Return the refusal message for a write against the GLOBAL knowledge base.

        The global KB is read-only for agents: ``system/`` is built-in
        reference material and ``user/`` is not an agent-writable area either
        (personal notes belong to ``scope=workspace``). A domain that exists in
        ``system/`` keeps its precise system-domain wording; every other write
        target is refused by class, naming the ``user/`` area it would write to.

        The root is read from ``GLOBAL_KB_DIR`` (imported at call time) rather
        than ``get_global_kb_root()``, because the latter *initialises* the
        global KB -- and a refused write must leave nothing on disk.
        """
        from agent.knowledge.global_kb import GLOBAL_KB_DIR

        domain_name = (self.domain or "").lower().replace(" ", "_")
        if domain_name and (GLOBAL_KB_DIR / "system" / f"{domain_name}.md").exists():
            return (
                f"Domain '{self.domain}' is a system domain and is read-only. "
                f"The global knowledge base is read-only for agents; "
                f"use scope=workspace for writable notes."
            )
        return (
            f"Domain '{self.domain}' is in the global knowledge base's `user/` "
            f"area, which is read-only for agents; '{self.mode}' is refused for "
            f"scope=global. Use scope=workspace for writable notes."
        )

    def _resolve_domain_path(self, kb_root: Path, domain_name: str, *, for_write: bool = False) -> tuple[Path, str]:
        """
        Resolve a domain name to its (file_path, rel_path).

        **Workspace scope:**
        First checks the built-in DOMAINS dict, then scans project/ and personal/
        directories for a matching ``{domain_name}.md`` file.

        **Global scope:**
        Checks ``system/{domain}.md`` then ``user/{domain}.md``.
        ``for_write=True`` always raises ``ValueError``: the global knowledge
        base is read-only for agents, system domains included (a system domain
        keeps its own precise wording).

        Raises ValueError if the domain cannot be found, or if the domain name
        could escape the knowledge base root (path traversal).
        """
        # ── Path traversal guard (security remediation) ──────────────────
        # Explicitly reject any domain containing parent-directory tokens or
        # starting with an absolute ('/') or home ('~') path prefix.
        if ".." in domain_name or domain_name.startswith(("/", "~")):
            raise ValueError(
                f"Domain path escapes knowledge base: invalid domain name '{domain_name}'"
            )

        # Resolve containment: every path returned from this method must stay
        # inside kb_root even after symlink/`..` resolution.
        kb_root_resolved = kb_root.resolve()

        def _assert_inside_kb(candidate: Path) -> None:
            """Raise ValueError if *candidate* resolves outside kb_root."""
            if not candidate.resolve().is_relative_to(kb_root_resolved):
                raise ValueError(
                    f"Domain path escapes knowledge base: '{domain_name}' "
                    "resolves outside the knowledge base"
                )

        if self.scope == "global":
            # ── Global scope ────────────────────────────────────────────────
            system_path = kb_root / "system" / f"{domain_name}.md"

            if for_write:
                # Write-target hardening: the name must be a single path-free
                # component, and the target is then built with the literal
                # `user/` prefix -- so a write can never land anywhere else in
                # the global KB (in particular never system/, which is
                # read-only), regardless of what exists on disk.
                if (
                    not domain_name
                    or "/" in domain_name
                    or "\\" in domain_name
                    or ".." in domain_name
                ):
                    raise ValueError(
                        f"Invalid domain name '{domain_name}': the name must be "
                        f"non-empty and must not contain '/', '\\' or '..'."
                    )
                if system_path.exists():
                    raise ValueError(
                        f"Domain '{domain_name}' is a system domain and is read-only. "
                        f"The global knowledge base is read-only for agents; "
                        f"use scope=workspace for writable notes."
                    )
                # The global KB is read-only for agents, `user/` included:
                # personal notes belong to scope=workspace, so there is no
                # global write target to hand out.
                raise ValueError(
                    f"The global knowledge base is read-only for agents: "
                    f"refusing to write 'user/{domain_name}.md'. "
                    f"Use scope=workspace for writable notes."
                )

            user_path = kb_root / "user" / f"{domain_name}.md"

            # Read: check system/ first, then user/
            if system_path.exists():
                _assert_inside_kb(system_path)
                return system_path, f"system/{domain_name}.md"
            if user_path.exists():
                _assert_inside_kb(user_path)
                return user_path, f"user/{domain_name}.md"

            raise ValueError(
                f"Unknown domain '{domain_name}' in global knowledge base. "
                f"Available domains: use `mode=list scope=global` to list all."
            )

        # ── Workspace scope (existing behaviour) ────────────────────────────
        # Check built-in registry first
        rel_path = DOMAINS.get(domain_name)
        if rel_path:
            file_path = kb_root / rel_path
            _assert_inside_kb(file_path)
            if file_path.exists():
                return file_path, rel_path
            return file_path, rel_path

        # --- kb_schema: discovery ---
        # One recursive walk replaces the hardcoded project/personal probe, so
        # nested domains resolve too. The six legacy names keep working: the
        # registry above catches the DOMAINS entries, `resolve` the rest.
        if kb_schema is not None:
            kb = kb_schema.discover(kb_root)
            resolved = kb_schema.resolve(kb, domain_name)
            if resolved is None:
                # The argument reaches us lowercased, but discovered keys keep
                # the real file name, so retry the same lookup ignoring case
                # and answer with the REAL on-disk relative path.
                real_key = _kb_match_domain_key_ci(kb, domain_name)
                if real_key is not None:
                    resolved = kb[real_key]
            if resolved is not None:
                _assert_inside_kb(resolved)
                return resolved, resolved.relative_to(kb_root).as_posix()
            # A traversal-shaped name never matches a discovered key; keep the
            # old containment check so it still fails with the same error.
            _assert_inside_kb(kb_root / "project" / f"{domain_name}.md")
        else:
            # Schema module unavailable: historical two-subdir probe, verbatim.
            for subdir in ["project", "personal"]:
                candidate = kb_root / subdir / f"{domain_name}.md"
                _assert_inside_kb(candidate)
                if candidate.exists():
                    rel = f"{subdir}/{domain_name}.md"
                    return candidate, rel

        # Echo the caller's own spelling, not the lowercased form the modes
        # derive from it, so the message names what the caller actually asked
        # for.
        shown_domain = self.domain or domain_name
        raise ValueError(
            f"Unknown domain '{shown_domain}'. "
            f"Available domains: {', '.join(sorted(DOMAINS.keys()))}. "
            f"Use `mode=list` to see all domains (including custom)."
        )

    def _initialize_kb(self, kb_root: Path) -> str:
        """
        Ensure kb_root and its subdirectories exist, and that all registered
        domain files exist (create with template header if missing).

        Returns a summary string of what was created, or empty string if nothing changed.
        """
        created = []

        # Create directory structure
        for subdir in ["project", "personal"]:
            dir_path = kb_root / subdir
            if not dir_path.exists():
                dir_path.mkdir(parents=True, exist_ok=True)
                created.append(f"directory {dir_path.relative_to(kb_root.parent)}")

        # Ensure each domain file exists
        for domain_name, rel_path in DOMAINS.items():
            file_path = kb_root / rel_path
            if not file_path.exists():
                template = DOMAIN_TEMPLATES.get(domain_name, f"# {domain_name.replace('_', ' ').title()}\n\n(To be populated)\n")
                try:
                    file_path.parent.mkdir(parents=True, exist_ok=True)
                    file_path.write_text(template, encoding="utf-8")
                    created.append(f"file {rel_path}")
                except OSError as e:
                    self._log_tool_warning(f"Could not create {rel_path}: {e}")

        if created:
            return f"Created {', '.join(created)}"
        return ""

    def _mode_list(self, kb_root: Path) -> str:
        """List all domains with last-modified dates.

        For workspace scope: lists built-in domains plus custom files from
        project/ and personal/ directories.
        For global scope: lists domains from system/ and user/ (both read-only).
        """
        if self.scope == "global":
            return self._mode_list_global(kb_root)

        # --- kb_schema: tree view ---
        # Opt-in navigation view. The table below stays the default (and is
        # byte-identical) whenever `tree` is false or the module is absent.
        if self.tree and kb_schema is not None:
            return self._mode_list_tree(kb_root)

        # ── Workspace scope (existing behaviour) ──────────────────────────
        lines = ["## Knowledge Base - Available Domains\n"]
        lines.append(f"| Domain | File | Category | Last Modified |")
        lines.append(f"|--------|------|----------|---------------|")

        # Track which rel_paths are already listed
        listed_paths = set()

        # List built-in domains first
        for domain_name in sorted(DOMAINS.keys()):
            rel_path = DOMAINS[domain_name]
            file_path = kb_root / rel_path
            category = rel_path.split("/")[0]  # "project" or "personal"
            modified = "N/A"
            if file_path.exists():
                try:
                    mtime = file_path.stat().st_mtime
                    modified = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    modified = "unreadable"
            listed_paths.add(rel_path)
            lines.append(f"| {domain_name} | `{rel_path}` | {category} | {modified} |")

        # Scan filesystem for custom domain files not in DOMAINS dict
        custom_domains = []
        for subdir in ["project", "personal"]:
            dir_path = kb_root / subdir
            if not dir_path.exists():
                continue
            try:
                for fpath in sorted(dir_path.iterdir()):
                    if fpath.suffix != ".md":
                        continue
                    rel = f"{subdir}/{fpath.name}"
                    if rel in listed_paths:
                        continue
                    # Derive domain name from filename (strip .md)
                    custom_name = fpath.stem
                    modified = "N/A"
                    try:
                        mtime = fpath.stat().st_mtime
                        modified = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                    except OSError:
                        modified = "unreadable"
                    custom_domains.append((custom_name, rel, subdir, modified))
            except OSError:
                continue

        if custom_domains:
            lines.append("")
            lines.append("### Custom Domains")
            lines.append("| Domain | File | Category | Last Modified |")
            lines.append("|--------|------|----------|---------------|")
            for custom_name, rel, subdir, modified in custom_domains:
                lines.append(f"| {custom_name} | `{rel}` | {subdir} | {modified} |")

        lines.append("")
        lines.append("**Usage:**")
        lines.append("- `mode=read domain=<name>` — View a domain's full content")
        lines.append("- `mode=append domain=<name> entry=\"...\"` — Add a timestamped entry")
        lines.append("- `mode=update domain=<name> section=\"...\" new_content=\"...\"` — Replace a section")
        lines.append("- `mode=search query=<term>` — Search across all KB files")
        lines.append("- `mode=status` — Show current status and recent activity")
        lines.append("- `mode=create_domain domain=<name> category=<project|personal>` — Add a new domain")
        lines.append("- `mode=archive domain=<name> older_than_days=<n>` — Move dated entries older than n days (default 30) into `_archive/`")
        lines.append("- `mode=report_friction friction=\"...\" error_type=<type>` — Record a tool/permission/protocol limitation in the friction ledger")
        lines.append("- `mode=verify domain=<name> verified_against=[<path>, ...]` — Re-stamp a domain file's `last_verified`/`verified_against` front matter, record each resolvable entry's git blob sha in `verified_blobs`, body untouched")
        return "\n".join(lines)

    def _mode_list_global(self, kb_root: Path) -> str:
        """List all domains in the global knowledge base.

        Lists domains from system/ and user/ (both read-only for agents).
        """
        lines = ["## Global Knowledge Base - Available Domains\n"]
        lines.append("> **Scope:** `global` — the knowledge base at `~/.thoughtmachine/global/`")
        lines.append("> Domains in `system/` are read-only built-in reference materials.")
        lines.append("> Domains in `user/` are read-only too: the global knowledge base is **read-only for agents**.")
        lines.append("> Use `scope=workspace` for writable notes.\n")

        for section_label, subdir, icon in [
            ("### System Domains (read-only)", "system", "🔒"),
            ("### User Domains (read-only)", "user", "📄"),
        ]:
            dir_path = kb_root / subdir
            if not dir_path.exists():
                continue
            domain_list = []
            try:
                for fpath in sorted(dir_path.iterdir()):
                    if fpath.suffix != ".md":
                        continue
                    domain_name = fpath.stem
                    modified = "N/A"
                    try:
                        mtime = fpath.stat().st_mtime
                        modified = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                    except OSError:
                        modified = "unreadable"
                    domain_list.append((domain_name, f"{subdir}/{fpath.name}", modified))
            except OSError:
                continue

            if domain_list:
                lines.append("")
                lines.append(f"{icon} {section_label}")
                lines.append("| Domain | File | Last Modified |")
                lines.append("|--------|------|---------------|")
                for domain_name, rel, modified in domain_list:
                    lines.append(f"| {domain_name} | `{rel}` | {modified} |")

        lines.append("")
        lines.append("**Usage:**")
        lines.append("- `mode=read domain=<name> scope=global` — View a global domain")
        lines.append("- `mode=search query=<term> scope=global` — Search across all global KB files")
        lines.append("- `mode=status scope=global` — Show current status and recent activity")
        lines.append("- Writes (`append`, `update`, `create_domain`, `archive`, `verify`) are not available for `scope=global`; use `scope=workspace` instead")
        return "\n".join(lines)

    def _mode_search(self, kb_root: Path) -> str:
        """Search all KB files for a query (case-insensitive substring match)."""
        if not self.query:
            return "Error: `query` parameter is required for search mode."

        query_lower = self.query.lower()
        self._log_debug(f"Searching KB for '{query_lower}'")

        lines = [f"## Search results for: \"{self.query}\"\n"]
        found_any = False

        # Collect all .md files: built-in domains + any custom files
        all_files = []  # list of (domain_name, rel_path)

        if self.scope == "global":
            # Global scope: scan system/ and user/ directories
            for subdir in ["system", "user"]:
                dir_path = kb_root / subdir
                if not dir_path.exists():
                    continue
                try:
                    for fpath in dir_path.iterdir():
                        if fpath.suffix != ".md":
                            continue
                        rel = f"{subdir}/{fpath.name}"
                        custom_name = fpath.stem
                        all_files.append((custom_name, rel))
                except OSError:
                    continue
        else:
            # Workspace scope: built-in domains first
            for domain_name, rel_path in DOMAINS.items():
                all_files.append((domain_name, rel_path))

            # Custom files from filesystem
            for subdir in ["project", "personal"]:
                dir_path = kb_root / subdir
                if not dir_path.exists():
                    continue
                try:
                    for fpath in dir_path.iterdir():
                        if fpath.suffix != ".md":
                            continue
                        rel = f"{subdir}/{fpath.name}"
                        # Skip if already in DOMAINS
                        if rel in DOMAINS.values():
                            continue
                        custom_name = fpath.stem
                        all_files.append((custom_name, rel))
                except OSError:
                    continue

        for domain_name, rel_path in all_files:
            file_path = kb_root / rel_path
            if not file_path.exists():
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except OSError as e:
                self._log_tool_warning(f"Could not read {rel_path} for search: {e}")
                continue

            if query_lower not in content.lower():
                continue

            found_any = True
            lines.append(f"### {rel_path}\n")

            # Split into lines for context extraction
            content_lines = content.split("\n")

            # Find matching lines and their surrounding context
            # Also track the nearest ## section heading above each match
            current_section = "(top)"
            section_line_map = {}  # line_idx -> section heading
            for i, cl in enumerate(content_lines):
                if cl.startswith("## "):
                    current_section = cl.strip()
                section_line_map[i] = current_section

            # Find all matching line indices
            matching_lines = []
            for i, cl in enumerate(content_lines):
                if query_lower in cl.lower():
                    matching_lines.append(i)

            # Group contiguous matches
            groups = []
            if matching_lines:
                current_group = [matching_lines[0]]
                for i in range(1, len(matching_lines)):
                    if matching_lines[i] - matching_lines[i - 1] <= 4:
                        current_group.append(matching_lines[i])
                    else:
                        groups.append(current_group)
                        current_group = [matching_lines[i]]
                groups.append(current_group)

            for group in groups:
                start = max(0, group[0] - 2)
                end = min(len(content_lines), group[-1] + 3)
                section = section_line_map.get(group[0], "")
                if section and section != "(top)":
                    lines.append(f"  *{section}*")

                for i in range(start, end):
                    prefix = ">" if i in group else " "
                    lines.append(f"  {prefix} {content_lines[i]}")
                lines.append("")

        if not found_any:
            return (
                f"No results found for \"{self.query}\".\n\n"
                f"💡 **Suggestions:**\n"
                f"- Try a different search term\n"
                f"- Use broader keywords\n"
                f"- Check `mode=list` to see available domains\n"
                f"- The knowledge base may not contain that topic yet"
            )

        return "\n".join(lines)

    def _mode_create_domain(self, kb_root: Path) -> str:
        """Create a new domain file."""
        if not self.domain:
            return "Error: `domain` parameter is required for create_domain mode."

        domain_name = self.domain.lower().replace(" ", "_").strip()

        # Validate domain name: alphanumeric + underscores, no path separators
        if not _re.match(r"^[a-zA-Z0-9_]+$", domain_name):
            return (
                f"Error: Invalid domain name '{self.domain}'. "
                f"Domain names must contain only letters, numbers, and underscores "
                f"(no spaces, slashes, or special characters)."
            )

        if self.scope == "global":
            # Global scope: the global KB is read-only for agents, so there is
            # no creatable category or write target at all. Defence in depth:
            # `execute()` already refuses every global write mode before
            # dispatch, so this is a second, unconditional refusal.
            return self._global_write_refusal()
        else:
            # Workspace scope
            category = self.category
            if category is None:
                category = "personal"
                self._log_debug(f"No category specified, defaulting to 'personal'")
            else:
                category = category.lower().strip()
                if category not in ("project", "personal"):
                    return (
                        f"Error: Invalid category '{self.category}'. "
                        f"Category must be 'project' (shared) or 'personal' (private)."
                    )

            # Check if domain already exists in built-in registry
            if domain_name in DOMAINS:
                existing_path = DOMAINS[domain_name]
                return f"Domain '{domain_name}' already exists (built-in) at `{existing_path}`."

            # Check if file already exists on disk
            rel_path = f"{category}/{domain_name}.md"
            file_path = kb_root / rel_path
            if file_path.exists():
                return f"Domain '{domain_name}' already exists at `{rel_path}`."

            # The caller-supplied description is the only claim in a new domain;
            # the front matter and headings below are tool-generated boilerplate.
            # With no description there is no claim to classify, and the domain
            # is born a skeleton -- which is not a statement about the world.
            if self.description:
                refusal = self._require_evidence_class(
                    self.description, mode="create_domain", rel_path=rel_path
                )
                if refusal:
                    return refusal


        # Create the file with a template header
        title = domain_name.replace("_", " ").title()
        desc = self.description if self.description else "Documentation and notes for this topic."
        # --- kb_schema: birth docs with front matter ---
        front_matter = ""
        if kb_schema is not None:
            front_matter = kb_schema.render_front_matter({
                "tier": 2,
                "title": title,
                "owner": category,
                "last_verified": datetime.now().strftime("%Y-%m-%d"),
                "verified_against": [],
                "expires_when": "never",
            })
        template = (
            f"{front_matter}# {title}\n\n"
            f"{desc}\n\n"
            f"## Overview\n"
            f"(To be populated)\n"
        )

        lock = _get_file_lock(str(file_path))
        with lock:
            try:
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(template, encoding="utf-8")
            except OSError as e:
                self._log_tool_error(f"Could not create domain file {rel_path}: {e}")
                return f"Error creating domain file '{rel_path}': {e}. Check permissions."

        self._log_debug(f"Created new domain '{domain_name}' at {rel_path}")
        return (
            f"✅ New domain **{domain_name}** created!\n\n"
            f"**Path:** `{rel_path}`\n"
            f"**Category:** {category}\n"
            f"**Description:** {desc}\n\n"
            f"You can now use it with `read`, `append`, or `update` modes. "
            f"It will appear automatically in `mode=list`."
        )

    def _build_section_index(self, content: str, rel_path: str) -> List[Tuple[str, int, int, int]]:
        """
        Build a list of (heading, start_line, end_line, token_estimate) for all
        ##-level sections in the given content.

        Line numbers are 1-indexed. Token estimate uses len(text)//4.
        """
        lines = content.split("\n")
        sections: List[Tuple[str, int, int, int]] = []

        # Find all ## (but not ###) heading lines
        heading_indices = []
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("## ") and not stripped.startswith("### "):
                heading_indices.append(i)

        if not heading_indices:
            # No ## headings — treat entire file as one section
            token_est = len(content) // 4
            sections.append("(entire file)", 1, len(lines), token_est)
            return sections

        for idx, line_idx in enumerate(heading_indices):
            start_line = line_idx + 1  # 1-indexed
            if idx + 1 < len(heading_indices):
                end_line = heading_indices[idx + 1]  # next heading line (exclusive end)
            else:
                end_line = len(lines)  # until EOF

            # Content of this section (heading line inclusive)
            section_content = "\n".join(lines[line_idx:end_line])
            token_est = len(section_content) // 4
            heading_text = lines[line_idx].strip()
            sections.append((heading_text, start_line, end_line, token_est))

        return sections

    def _find_section(self, content: str, rel_path: str) -> Optional[Tuple[str, int, int]]:
        """Locate a ``##`` section by name using read-mode matching semantics.

        Matching is case-insensitive and tolerates a leading ``#`` in the
        requested section name. When several headings match, the one spanning
        the most content wins (first such heading on ties).

        Returns ``(heading_text, start_line, end_line)`` where ``start_line`` is
        1-indexed and ``end_line`` is an exclusive slice index (as produced by
        ``_build_section_index``), or ``None`` if no section matches.
        """
        if not self.section:
            return None

        clean_section = self.section.lstrip("#").strip()
        match_heading = None
        match_start = None
        match_end = None
        match_size = 0
        for candidate_heading, sline, eline, _ in self._build_section_index(content, rel_path):
            candidate_clean = candidate_heading.lstrip("#").strip()
            if candidate_clean == clean_section or candidate_clean.lower() == clean_section.lower():
                size = eline - sline
                if size > match_size:
                    match_heading = candidate_heading
                    match_start = sline
                    match_end = eline
                    match_size = size

        if match_heading is None or match_start is None or match_end is None:
            return None
        return (match_heading, match_start, match_end)

    def _kb_metadata_line(self, kb_root: Path, meta: dict) -> str:
        """Return the metadata lines placed right after the `## Domain:` header.

        Empty string for a legacy doc (no front matter) or when the schema
        module is gone, so those reads stay byte-identical.
        """
        # --- kb_schema: read/summary metadata line ---
        if kb_schema is None or not meta:
            return ""
        status, reason = kb_schema.staleness(meta, _kb_git_tree(kb_root) or kb_root)
        line = kb_schema.badge(meta, "unknown", "") if status == "unknown" else kb_schema.badge(meta, status, reason)
        errors = kb_schema.validate(meta)
        if errors:
            line += "\n> WARNING: invalid front matter - " + "; ".join(errors[:3])
        return line + "\n\n"

    def _mode_read(self, kb_root: Path) -> str:
        """Return content of the specified domain file.

        Supports optional parameters:
        - section: extract only content under a matching ## heading
        - max_tokens: truncate output to token limit
        - If neither is given and file >4000 tokens, auto-truncate with smart suggestion.
        """
        if not self.domain:
            return "Error: `domain` parameter is required for read mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name)
        except ValueError as e:
            return str(e)

        if not file_path.exists():
            return f"File not found for domain '{domain_name}'. Try `mode=list` to see available domains."

        try:
            content = file_path.read_text(encoding="utf-8")
        except PermissionError:
            self._log_tool_warning(f"Permission denied reading {file_path}")
            return f"Error: Permission denied reading '{rel_path}'. Check file permissions."
        except OSError as e:
            self._log_tool_error(f"Error reading {file_path}: {e}")
            return f"Error reading '{rel_path}': {e}"

        self._log_debug(f"Read {len(content)} characters from {rel_path}")

        # --- kb_schema: strip front matter, badge the header ---
        # Everything below measures the BODY: section lookup, token accounting
        # and truncation, so the badge line never eats the max_tokens budget.
        # A legacy doc yields body == content, byte for byte.
        meta: dict = {}
        preamble = ""
        if kb_schema is not None:
            meta, content = kb_schema.parse_front_matter(content)
            preamble = self._kb_metadata_line(kb_root, meta)

        # --- Step 1: Handle section extraction (if section is provided) ---
        if self.section:
            found_section = self._find_section(content, rel_path)
            if found_section is None:
                # Section not found — build and show available sections
                available = self._build_section_index(content, rel_path)
                avail_lines = [f"Section \"{self.section}\" not found in **{domain_name}**. Available sections:\n"]
                for h, sl, el, tok in available:
                    avail_lines.append(f"- {h} (lines {sl}–{el}, ~{tok} tokens)")
                return "\n".join(avail_lines)

            match_heading, match_start_line, match_end_line = found_section

            # Extract section content (heading line inclusive)
            lines = content.split("\n")
            section_content = "\n".join(lines[match_start_line - 1:match_end_line])

            # If max_tokens is also set, apply truncation after section extraction
            if self.max_tokens is not None:
                full_tokens = len(section_content) // 4
                if full_tokens > self.max_tokens:
                    trunc_chars = self.max_tokens * 4
                    section_content = section_content[:trunc_chars]
                    section_content += (
                        f"\n\n... [truncated from {full_tokens} tokens to {self.max_tokens} tokens. "
                        f"Use mode=search query=\"...\" for targeted results, "
                        f"or mode=read section=\"{match_heading}\" with a larger max_tokens.]"
                    )
                    self._log_debug(f"Truncated section to {self.max_tokens} tokens")

            return f"## Domain: {domain_name}\n\n{preamble}{section_content}"

        # --- Step 2: Handle max_tokens-only truncation ---
        if self.max_tokens is not None:
            full_tokens = len(content) // 4
            if full_tokens <= self.max_tokens:
                result = f"## Domain: {domain_name}\n\n{preamble}{content}"
                self._log_debug(f"Content fits within {self.max_tokens} tokens ({full_tokens} total)")
                return result

            trunc_chars = self.max_tokens * 4
            truncated = content[:trunc_chars]
            truncated += (
                f"\n\n... [truncated from {full_tokens} tokens to {self.max_tokens} tokens. "
                f"Use mode=search query=\"...\" for targeted results, "
                f"mode=summary domain={domain_name} for section index, "
                f"or mode=read section=\"...\" for specific sections.]"
            )
            self._log_debug(f"Truncated content to {self.max_tokens} tokens (was {full_tokens})")
            return f"## Domain: {domain_name}\n\n{preamble}{truncated}"

        # --- Step 3: Auto-truncation (neither section nor max_tokens given) ---
        full_tokens = len(content) // 4
        if full_tokens <= 4000:
            # File is small enough — return full content
            self._log_debug(f"File is {full_tokens} tokens, <= 4000, returning full content")
            return f"## Domain: {domain_name}\n\n{preamble}{content}"

        # Auto-truncate to 4000 tokens with smart suggestion
        trunc_chars = 4000 * 4
        truncated = content[:trunc_chars]
        warning = (
            f"⚠️ This file is ~{full_tokens} tokens. Automatically showing first 4000 tokens.\n"
            f"💡 Better alternatives:\n"
            f"   - mode=search query=\"...\" for keyword search\n"
            f"   - mode=summary domain={domain_name} for a section index\n"
            f"   - mode=read section=\"Section Name\" for a specific section\n"
        )
        truncated += (
            f"\n\n... [truncated from {full_tokens} tokens to 4000 tokens. "
            f"Use the alternatives above for better results.]"
        )
        self._log_debug(f"Auto-truncated {domain_name} from {full_tokens} tokens to 4000")
        return f"## Domain: {domain_name}\n\n{preamble}{warning}\n{truncated}"

    def _mode_summary(self, kb_root: Path) -> str:
        """
        Return a lightweight section index of a domain file:
        all ## headings, line ranges, and estimated tokens per section.
        """
        if not self.domain:
            return "Error: `domain` parameter is required for summary mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name)
        except ValueError as e:
            return str(e)

        if not file_path.exists():
            return f"File not found for domain '{domain_name}'. Try `mode=list` to see available domains."

        try:
            content = file_path.read_text(encoding="utf-8")
        except PermissionError:
            self._log_tool_warning(f"Permission denied reading {file_path}")
            return f"Error: Permission denied reading '{rel_path}'. Check file permissions."
        except OSError as e:
            self._log_tool_error(f"Error reading {file_path}: {e}")
            return f"Error reading '{rel_path}': {e}"

        # --- kb_schema: summary badge (body measured, front matter excluded) ---
        meta: dict = {}
        preamble = ""
        if kb_schema is not None:
            meta, content = kb_schema.parse_front_matter(content)
            preamble = self._kb_metadata_line(kb_root, meta)

        file_size = len(content)
        total_tokens = file_size // 4
        line_count = len(content.split("\n"))

        sections = self._build_section_index(content, rel_path)

        # Build the table
        lines = [
            f"📐 **{domain_name}** ({file_size:,} bytes / ~{total_tokens:,} tokens — {line_count} lines)\n" + preamble,
            "| Section | Lines | Tokens |",
            "|---------|-------|--------|",
        ]

        # Find largest section(s) for warning
        max_tokens = max((tok for _, _, _, tok in sections), default=0)

        for heading, start_line, end_line, tok in sections:
            line_range = f"{start_line}–{end_line}"
            warning_emoji = " ⚠️ LARGE" if tok == max_tokens and tok > 2000 else ""
            lines.append(f"| {heading} | {line_range} | ~{tok}{warning_emoji} |")

        lines.append("")
        lines.append(
            f"💡 Use `mode=read domain={domain_name} section=\"...\"` "
            f"to read a specific section, or `mode=read domain={domain_name} max_tokens=N` "
            f"for limited content."
        )

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # KB evidence gate
    # ------------------------------------------------------------------
    def _require_evidence_class(self, entry_text, *, mode: str, rel_path: str) -> str | None:
        """Refuse an entry that names no evidence class; ``None`` when compliant.

        A claim that does not say how it was established is a rumour with a
        filing date, so ``append``, ``update`` and ``create_domain`` call this
        before any byte is written -- a refusal leaves the file byte-identical.

        The rule is the whole gate: at least one line must OPEN with a known
        class in brackets, followed by whitespace and the claim.  A class inside
        a sentence, inside backticks, with nothing after it, or naming a class
        that does not exist classifies nothing.

        Escape hatch: ``TM_KB_EVIDENCE_OFF=1`` (or ``true``) skips the gate for
        emergencies.  The default is ENFORCE.  There is deliberately no
        workspace-config key: an operator switching this off for a minute and a
        workspace never enforcing it are different decisions.

        ``report_friction``, ``archive`` and ``verify`` deliberately do NOT call
        this -- a friction-log line is not knowledge, and ``verify`` rewrites
        only the front-matter stamp rather than appending a claim.
        """
        if os.environ.get("TM_KB_EVIDENCE_OFF", "").strip().lower() in ("1", "true"):
            return None
        if kb_schema is None:  # pragma: no cover - fail-soft, as everywhere here
            return None

        text = entry_text if isinstance(entry_text, str) else ""
        if kb_schema.parse_evidence_tag(text):
            return None

        prefix = f"Error: refusing to {mode} '{rel_path}': KB evidence gate"
        allowed = ", ".join(kb_schema.EVIDENCE_CLASSES)

        # A bracket that opens a line is the only place a class can sit, so any
        # line-start bracket that is not a working tag says which defect this is.
        for match in _re.finditer(r"^\[([^\]\n]*)\](.*)$", text, _re.MULTILINE):
            token = match.group(1).strip()
            if not token or token in kb_schema.EVIDENCE_CLASSES:
                return (
                    f"{prefix} found the class tag but no claim after it -- write "
                    f"[CLASS] followed by a space and the claim it applies to; "
                    f"nothing was written."
                )
            return (
                f"{prefix} does not know the class {token!r} -- allowed: {allowed} "
                f"(upper case, in brackets); nothing was written."
            )

        # No tag opens a line. If a class sits among the words, the author meant
        # to classify and put it where it classifies nothing.
        for token in _re.findall(r"\[([^\]\n]*)\]", text):
            if token.strip() in kb_schema.EVIDENCE_CLASSES:
                return (
                    f"{prefix} requires the tag to begin a line -- a class inside a "
                    f"sentence or in backticks classifies nothing; nothing was written."
                )

        return (
            f"{prefix} requires the entry to start with an evidence class -- one of "
            f"[MEASURED] [INFERRED] [PLAN] [REFUTED] [UNVERIFIED] followed by a "
            f"space and the claim; nothing was written."
        )

    def _mode_append(self, kb_root: Path) -> str:
        """Append a timestamped entry to the specified domain file.

        The entry is written under a ``## {date} — {summary}`` heading, unless
        the entry already starts with its own ``## `` heading (then it is
        written as-is, so it is never double-headed).

        If ``append_section`` is set, the entry is inserted under that ## heading
        (creating it if missing). Otherwise the entry is appended at the end.

        After writing, a warning is returned if the file exceeds ~25,000 tokens.
        """
        if not self.domain:
            return "Error: `domain` parameter is required for append mode."
        if not self.entry:
            return "Error: `entry` parameter is required for append mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name, for_write=True)
        except ValueError as e:
            return str(e)

        # Generate the entry block
        today = datetime.now().strftime("%Y-%m-%d")
        entry_summary = self.summary if self.summary else (self.entry[:60] + "..." if len(self.entry) > 60 else self.entry)
        # An entry that already starts with its own `## ` heading is written
        # as-is: synthesising the `## {today} — {summary}` heading on top of it
        # produced two headings per entry (a duplicated, unparseable block for
        # `archive`).
        stripped_entry = self.entry.lstrip()
        if _re.match(r"##[ \t]", stripped_entry):
            entry_block = f"\n{stripped_entry.rstrip()}\n"
            if not self.summary:
                own_heading = stripped_entry.splitlines()[0][2:].strip()
                if own_heading:
                    entry_summary = own_heading
        else:
            entry_block = f"\n## {today} — {entry_summary}\n\n{self.entry}\n"

        lock = _get_file_lock(str(file_path))
        with lock:
            try:
                # --- kb_schema: refuse to extend an invalid doc ---
                meta: dict = {}
                if kb_schema is not None and file_path.exists():
                    try:
                        meta, _body = kb_schema.parse_front_matter(file_path.read_text(encoding="utf-8"))
                    except OSError:
                        meta = {}
                errors = kb_schema.validate(meta) if meta else []
                if errors:
                    keys = [k for k in ("tier", "last_verified", "verified_against", "expires_when") if k in meta and kb_schema.validate({k: meta[k]})]
                    return (
                        f"Error: refusing to append to '{rel_path}'; invalid front matter in "
                        f"{', '.join(keys) or 'front matter'} ({'; '.join(errors)}). "
                        f"Fix the front matter in {rel_path} before appending."
                    )
                # The file itself is sound, so the incoming claim is checked
                # before a single byte is written. The front-matter check above
                # comes first: a broken file is the more urgent thing to fix.
                refusal = self._require_evidence_class(self.entry, mode="append", rel_path=rel_path)
                if refusal:
                    return refusal
                legacy_no_meta = kb_schema is not None and not meta
                if self.append_section:
                    # Section-aware append: insert under a named ## heading
                    self._log_debug(f"append_section='{self.append_section}', inserting under that heading")
                    content = file_path.read_text(encoding="utf-8")
                    clean_section = self.append_section.lstrip("#").strip()
                    pattern = _re.compile(rf"^## {_re.escape(clean_section)}\s*$", _re.MULTILINE)
                    match = pattern.search(content)

                    if match:
                        # Heading found — find the next ## heading after it (or EOF)
                        after_heading = match.end()
                        next_section = content.find("\n## ", after_heading)
                        if next_section == -1:
                            # No next section — append at end
                            updated = content + entry_block
                        else:
                            # Insert before the next heading
                            updated = content[:next_section] + entry_block + content[next_section:]
                    else:
                        # Section not found — create it at the end
                        section_header = f"## {clean_section}"
                        updated = content.rstrip() + f"\n\n{section_header}\n{entry_block}\n"

                    file_path.write_text(updated, encoding="utf-8")
                else:
                    # Simple append to end of file (existing behavior)
                    with open(file_path, "a", encoding="utf-8") as f:
                        f.write(entry_block)
            except PermissionError:
                self._log_tool_warning(f"Permission denied appending to {file_path}")
                return f"Error: Permission denied writing to '{rel_path}'. Check file permissions."
            except OSError as e:
                self._log_tool_error(f"Error appending to {file_path}: {e}")
                return f"Error appending to '{rel_path}': {e}"

        # --- Size warning ---
        APPEND_SIZE_WARNING_TOKENS = 25000
        try:
            current_size = file_path.stat().st_size
            token_est = current_size // 4
        except OSError:
            token_est = 0

        result = f"✅ Entry appended to **{domain_name}** (`{rel_path}`).\n\n**Summary:** {entry_summary}"
        if legacy_no_meta:
            result += (
                f"\n\n(hint: {rel_path} has no front matter; "
                f"tiers, lifetimes and staleness stay dark for this doc)"
            )
        if token_est > APPEND_SIZE_WARNING_TOKENS:
            result += (
                f"\n\n⚠️ This file is now ~{token_est:,} tokens. "
                f"Consider archiving old entries or using mode=read with section= for targeted access."
            )

        self._log_debug(f"Appended entry to {rel_path}: {entry_summary}")
        return result

    def _mode_report_friction(self, kb_root: Path) -> str:
        """Append one line to the workspace friction ledger.

        The ledger is append-only: a single line is added per call and nothing
        already on disk is read back, re-sorted, deduplicated or rewritten.
        """
        if kb_schema is None:
            return "Error: knowledge-base schema module unavailable."

        description = kb_schema.normalize_friction_description(self.friction)
        if not description:
            return "Error: `friction` parameter is required for report_friction mode."

        # An unknown error_type is recorded verbatim: the ledger is a record of
        # what happened, not a schema-conforming write.
        error_type = kb_schema.normalize_friction_description(self.error_type) or "other"
        seat = kb_schema.normalize_friction_description(self.seat) or None

        record = kb_schema.make_friction_record(description, error_type, seat=seat)
        ledger = kb_schema.friction_path(kb_root)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        try:
            with open(ledger, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as exc:
            return f"Error: could not append to the friction ledger `{ledger}`: {exc}"

        try:
            rel_ledger = ledger.relative_to(self._resolve_workspace_root())
        except Exception:
            rel_ledger = ledger

        self._log_debug(f"Recorded friction ({error_type}) in {rel_ledger}")
        return (
            f"✅ Friction recorded in `{rel_ledger}` at {record['ts']}.\n\n"
            f"**Type:** {error_type}\n\n"
            f"**Description:** {description}"
        )

    def _mode_archive(self, kb_root: Path) -> str:
        """Move dated entries older than ``older_than_days`` into ``_archive/``.

        Only ``## `` blocks whose heading starts with an ISO date (the shape
        ``mode=append`` writes: ``## YYYY-MM-DD — <summary>``) are candidates.
        Structural headings and headings with an unparseable date are never
        moved: they stay in the live file and are counted as skipped. Both the
        archive and the live file are written atomically, and a run with nothing
        old enough writes nothing at all (idempotent, byte-identical file).
        """
        if not self.domain:
            return "Error: `domain` parameter is required for archive mode."

        days = _KB_ARCHIVE_DEFAULT_DAYS if self.older_than_days is None else self.older_than_days
        if days < 0:
            return "Error: `older_than_days` must be 0 or greater for archive mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name, for_write=True)
        except ValueError as e:
            return str(e)

        if not file_path.exists():
            return f"Error: `{rel_path}` does not exist; nothing to archive."

        cutoff = (datetime.now() - timedelta(days=days)).date()
        cutoff_str = cutoff.isoformat()

        lock = _get_file_lock(str(file_path))
        with lock:
            try:
                content = file_path.read_text(encoding="utf-8")
            except OSError as e:
                self._log_tool_error(f"Could not read {file_path} for archive: {e}")
                return f"Error reading '{rel_path}': {e}"

            preamble, blocks = _kb_split_blocks(content)

            archived_blocks: List[str] = []
            kept_blocks: List[str] = []
            skipped_undated = 0
            for heading, block in blocks:
                match = _KB_ENTRY_DATE_RE.match(heading)
                entry_date = None
                if match:
                    try:
                        entry_date = datetime.strptime(match.group(0), "%Y-%m-%d").date()
                    except ValueError:
                        entry_date = None
                if entry_date is None:
                    skipped_undated += 1
                    kept_blocks.append(block)
                elif entry_date < cutoff:
                    archived_blocks.append(block)
                else:
                    kept_blocks.append(block)

            entries_kept = len(kept_blocks) - skipped_undated

            if not archived_blocks:
                return "\n".join([
                    f"Nothing to archive in **{domain_name}** (`{rel_path}`): "
                    f"no dated entry is older than {days} days (cutoff {cutoff_str}).",
                    "",
                    f"- Dated entries kept: {entries_kept}",
                    f"- Headings without a parseable ISO date kept in place: {skipped_undated}",
                    "- File left unchanged.",
                ])

            archived_text = "".join(archived_blocks)
            new_live = preamble + "".join(kept_blocks)

            # Safety net: the split must be lossless — every byte of the original
            # is either still in the live file or preserved verbatim in the archive.
            if len(new_live) + len(archived_text) != len(content):
                self._log_tool_error(
                    f"Archive split mismatch for {rel_path}: "
                    f"{len(new_live)} + {len(archived_text)} != {len(content)}"
                )
                return f"Error: internal archive split mismatch for '{rel_path}'; nothing was written."

            archive_rel = f"_archive/{rel_path}"
            archive_path = kb_root / "_archive" / rel_path
            try:
                if archive_path.exists():
                    existing = archive_path.read_text(encoding="utf-8").rstrip("\n")
                    archive_text = f"{existing}\n\n{archived_text}"
                else:
                    archive_text = (
                        f"# Archive — {rel_path}\n\n"
                        f"> Entries moved out of `{rel_path}` by `mode=archive` "
                        f"(older than {days} days as of {cutoff_str}). Oldest first.\n\n"
                        f"{archived_text}"
                    )
                # Archive first: a failure after this point can duplicate entries
                # on a retry, but can never lose them.
                _kb_atomic_write(archive_path, archive_text)
                _kb_atomic_write(file_path, new_live)
            except OSError as e:
                self._log_tool_error(f"Archive write failed for {rel_path}: {e}")
                return f"Error archiving entries from '{rel_path}': {e}"

        freed = len(content) - len(new_live)
        self._log_debug(
            f"Archived {len(archived_blocks)} entries from {rel_path} into {archive_rel}"
        )
        return "\n".join([
            f"✅ Archived {len(archived_blocks)} entr"
            f"{'y' if len(archived_blocks) == 1 else 'ies'} from **{domain_name}** (`{rel_path}`).",
            "",
            f"- Cutoff: dated entries older than {days} days (before {cutoff_str})",
            f"- Entries archived: {len(archived_blocks)}",
            f"- Dated entries kept: {entries_kept}",
            f"- Headings without a parseable ISO date kept in place: {skipped_undated}",
            f"- Bytes freed from the live file: {freed}",
            f"- Archive: `{archive_rel}` (outside `project/` and `personal/`, so "
            f"`mode=list` omits it; read it with a filesystem read)",
        ])

    def _mode_verify(self, kb_root: Path) -> str:
        """Re-stamp one workspace-scope domain file's front matter.

        Rewrites ONLY the front matter of the target file: ``last_verified``
        becomes today (``YYYY-MM-DD``, the ``create_domain`` convention) and
        ``verified_against`` becomes the caller's artefact paths. The meta dict
        is the one ``kb_schema.parse_front_matter`` read, so every other key
        survives and the result re-parses; the body is spliced back from the RAW
        text (see :func:`_kb_front_matter_body_offset`), so it is preserved
        byte-for-byte rather than re-rendered.

        ``verified_blobs`` is rewritten alongside: each entry's git blob sha
        (:func:`kb_schema.blob_sha`, rendered ``"<path>=<sha>"``) is recorded,
        an entry whose sha cannot be resolved is left out of the list (it stays
        date-covered only), and when nothing resolves the key is dropped rather
        than written empty.

        Refused, before any byte is written: an entry that is not a path at all
        (glob, ref, whitespace, trailing '/', a comma or a quote, an absolute
        path, a '..' segment), an entry that is a path but does
        not exist under the workspace root, an empty ``verified_against``, a file
        with no front matter to rewrite, an unknown domain, and every global-scope
        call (the global KB is read-only for agents).

        The KB evidence gate is deliberately not applied: ``verify`` rewrites a
        front-matter stamp, not an appended claim.
        """
        if kb_schema is None:
            return "Error: knowledge-base schema module unavailable."

        # Defence in depth: `execute()` refuses every write mode against the
        # global KB before dispatch, so this guard is unreachable through the
        # tool surface -- and unconditional if a caller ever reaches the handler
        # directly.
        if self.scope == "global":
            return self._global_write_refusal()

        if not self.domain:
            return "Error: `domain` parameter is required for verify mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            # for_write=True: this rewrites the file, so a system domain is a
            # refused target rather than a read-only hit.
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name, for_write=True)
        except ValueError as e:
            return str(e)

        if not file_path.exists():
            return f"Error: `{rel_path}` does not exist; nothing to verify."

        # The artefact paths are measured against the SAME workspace root the
        # other modes anchor at, so `tools/knowledge_base.py` means what the
        # caller's file tools mean by it.
        try:
            ws_root = Path(self._resolve_workspace_root() or Path.cwd())
        except ValueError as exc:
            return f"Error: {exc}"

        entries: List[str] = list(self.verified_against or [])
        if not entries:
            return (
                f"Error: refusing to verify '{rel_path}': `verified_against` is "
                f"empty -- a verification stamp names at least one artefact path "
                f"the content was checked against; nothing was written."
            )

        # Two refusal classes, checked in this order per entry: not a path at
        # all, then a path that is not on disk. Nothing is written until every
        # entry has passed both.
        checked = 0
        for entry in entries:
            defect = _kb_verify_entry_defect(entry)
            if defect:
                return (
                    f"Error: refusing to verify '{rel_path}': verified_against "
                    f"entry {entry!r} is not a path -- {defect}; verified_against "
                    f"takes artefact paths, not globs, refs or handles; nothing "
                    f"was written."
                )
            checked += 1
            if not (ws_root / entry).exists():
                return (
                    f"Error: refusing to verify '{rel_path}': verified_against "
                    f"entry {entry!r} does not exist on disk (checked against the "
                    f"workspace root '{ws_root}'); nothing was written."
                )

        lock = _get_file_lock(str(file_path))
        with lock:
            try:
                text = file_path.read_text(encoding="utf-8")
            except PermissionError:
                self._log_tool_warning(f"Permission denied reading {file_path} for verify")
                return f"Error: Permission denied reading '{rel_path}'. Check file permissions."
            except OSError as e:
                self._log_tool_error(f"Error reading {file_path} for verify: {e}")
                return f"Error reading '{rel_path}': {e}"

            offset = _kb_front_matter_body_offset(text)
            if offset is None:
                return (
                    f"Error: refusing to verify '{rel_path}': there is no front "
                    f"matter to rewrite (the file does not open with a closed "
                    f"'---' block); nothing was written."
                )

            meta, _body = kb_schema.parse_front_matter(text)
            today = datetime.now().strftime("%Y-%m-%d")
            previous = meta.get("last_verified")
            previous_label = str(previous) if previous not in (None, "") else "(unset)"
            meta["last_verified"] = today
            meta["verified_against"] = entries
            # Content hashes, so a later staleness check can compare an
            # artefact's blob instead of trusting the date. Built from
            # `entries` alone, so a recorded blob for a path no longer
            # verified is pruned; an entry whose sha cannot be resolved (no
            # git, uncommitted path) is simply left out -- it stays
            # date-covered -- and an empty result drops the key rather than
            # writing an empty list.
            stamps: List[str] = []
            unstamped: List[str] = []
            for entry in entries:
                sha = kb_schema.blob_sha(ws_root, entry)
                if sha:
                    stamps.append(f"{entry}={sha}")
                else:
                    unstamped.append(entry)
            if stamps:
                meta["verified_blobs"] = stamps
            else:
                meta.pop("verified_blobs", None)
            new_text = kb_schema.render_front_matter(meta) + text[offset:]

            try:
                _kb_atomic_write(file_path, new_text)
            except PermissionError:
                self._log_tool_warning(f"Permission denied writing {file_path} for verify")
                return f"Error: Permission denied writing to '{rel_path}'. Check file permissions."
            except OSError as e:
                self._log_tool_error(f"Error writing {file_path} for verify: {e}")
                return f"Error writing to '{rel_path}': {e}"

        self._log_debug(f"Verified {rel_path}: last_verified {previous_label} -> {today}")
        noun = "entry" if len(entries) == 1 else "entries"
        receipt = [
            f"✅ Verified **{domain_name}** (`{rel_path}`).",
            f"- last_verified: {previous_label} -> {today}",
            f"- verified_against: {len(entries)} {noun} written",
            f"- verified_blobs: {len(stamps)} of {len(entries)} {noun} stamped",
        ]
        if unstamped:
            receipt.append(
                f"- not blob-stamped (date-covered only): {', '.join(unstamped)}"
            )
        receipt += [
            f"- Entries existence-checked: {checked}",
            "- Body: untouched (byte-for-byte)",
        ]
        return "\n".join(receipt)

    def _mode_update(self, kb_root: Path) -> str:
        """Replace a section's content in a domain file.

        Section lookup uses the same (case-insensitive) semantics as read mode,
        so any section ``read`` can locate, ``update`` can also replace in place.
        When the section cannot be found, no write is performed and the file is
        left byte-identical — previously a missing match appended a duplicate
        ``## <section>`` block (see bug/knowledgebase-tool-update-duplicates-section).
        """
        if not self.domain:
            return "Error: `domain` parameter is required for update mode."
        if not self.section:
            return "Error: `section` parameter is required for update mode."
        if self.new_content is None:
            return "Error: `new_content` parameter is required for update mode."

        domain_name = self.domain.lower().replace(" ", "_")
        try:
            # for_write=True: resolve as a WRITE target so a system domain is
            # refused (the read branch would hand back system/<domain>.md and
            # the write below would overwrite a read-only system doc).
            file_path, rel_path = self._resolve_domain_path(kb_root, domain_name, for_write=True)
        except ValueError as e:
            return str(e)

        if not file_path.exists():
            return f"File not found for domain '{domain_name}'. Try `mode=list` to see available domains."

        # The replacement text is a claim too, so it is classified before the
        # file is opened for writing.
        refusal = self._require_evidence_class(
            self.new_content, mode="update", rel_path=rel_path
        )
        if refusal:
            return refusal

        lock = _get_file_lock(str(file_path))
        with lock:
            try:
                content = file_path.read_text(encoding="utf-8")
            except PermissionError:
                self._log_tool_warning(f"Permission denied reading {file_path} for update")
                return f"Error: Permission denied reading '{rel_path}'. Check file permissions."
            except OSError as e:
                self._log_tool_error(f"Error reading {file_path} for update: {e}")
                return f"Error reading '{rel_path}': {e}"

            # --- kb_schema: body only -- front matter is re-rendered on top ---
            meta: dict = {}
            if kb_schema is not None:
                meta, content = kb_schema.parse_front_matter(content)
            front_matter = kb_schema.render_front_matter(meta) if (kb_schema is not None and meta) else ""

            # Locate the section with the SAME matcher used by read mode, so a
            # section that read() resolves is never silently missed by update().
            found_section = self._find_section(content, rel_path)

            if found_section is None:
                # Genuinely not found — DO NOT write. (Previously this appended a
                # duplicate "## <section>" block and corrupted the file.)
                available = self._build_section_index(content, rel_path)
                avail_lines = [
                    f"Section \"{self.section}\" not found in **{domain_name}**. "
                    f"No changes were made. Available sections:\n"
                ]
                for h, sl, el, tok in available:
                    avail_lines.append(f"- {h} (lines {sl}–{el}, ~{tok} tokens)")
                self._log_debug(f"Section '{self.section}' not found in {rel_path}; no write performed")
                return "\n".join(avail_lines)

            match_heading, match_start_line, match_end_line = found_section
            # Normalize the replacement header the same way as before.
            clean_section = self.section.lstrip('#').strip()

            # Replace the section in place: keep everything before the heading,
            # write the new heading + content, then keep everything from the next
            # section heading (or EOF) onward.
            lines = content.split("\n")

            def _line_start(idx: int) -> int:
                return sum(len(line) + 1 for line in lines[:idx])

            section_start = _line_start(match_start_line - 1)
            if match_end_line < len(lines):
                next_section = _line_start(match_end_line) - 1
                updated_content = (
                    front_matter
                    + content[:section_start]
                    + f"## {clean_section}\n{self.new_content}\n"
                    + content[next_section:]
                )
            else:
                updated_content = front_matter + content[:section_start] + f"## {clean_section}\n{self.new_content}\n"

            try:
                file_path.write_text(updated_content, encoding="utf-8")
            except PermissionError:
                self._log_tool_warning(f"Permission denied writing {file_path} for update")
                return f"Error: Permission denied writing to '{rel_path}'. Check file permissions."
            except OSError as e:
                self._log_tool_error(f"Error writing {file_path} for update: {e}")
                return f"Error writing to '{rel_path}': {e}"

        self._log_debug(f"Updated section '{self.section}' in {rel_path}")
        return f"✅ Section **{self.section}** updated in **{domain_name}** (`{rel_path}`)."

    def _mode_status(self, kb_root: Path) -> str:
        """Return the 'Current Status' section from task_tracker plus the 5 most recent
        date-headed entries across all files (sorted descending)."""
        lines = ["## Knowledge Base — Current Status\n"]

        if self.scope == "global":
            # Global scope: no task_tracker, just show recent entries
            lines.append("> **Global Knowledge Base** — showing recent activity across all domains.\n")
        else:
            # Workspace scope: read the "Current Status" from task_tracker
            task_file = kb_root / DOMAINS["task_tracker"]
            current_status = "No status available."
            if task_file.exists():
                try:
                    content = task_file.read_text(encoding="utf-8")
                    # Extract "## Current Status" section
                    status_start = content.find("## Current Status")
                    if status_start != -1:
                        after_header = content.index("\n", status_start) + 1
                        next_section = content.find("\n## ", after_header)
                        if next_section == -1:
                            current_status = content[after_header:].strip()
                        else:
                            current_status = content[after_header:next_section].strip()
                except OSError as e:
                    self._log_tool_warning(f"Could not read task_tracker for status: {e}")
                    current_status = f"Error reading task_tracker: {e}"
            else:
                current_status = "task_tracker.md not found. The knowledge base may need initialization."

            lines.append(f"### Task Tracker Status\n\n{current_status}\n")

        # Collect all date-headed entries (## YYYY-MM-DD) across all files
        all_entries = []  # List of (date, domain_name, content_preview)

        # Collect all .md files
        all_domain_files_for_entries = []

        if self.scope == "global":
            # Global scope: scan system/ and user/ directories
            for subdir in ["system", "user"]:
                dir_path = kb_root / subdir
                if not dir_path.exists():
                    continue
                try:
                    for fpath in sorted(dir_path.iterdir()):
                        if fpath.suffix != ".md":
                            continue
                        rel = f"{subdir}/{fpath.name}"
                        custom_name = fpath.stem
                        all_domain_files_for_entries.append((custom_name, rel))
                except OSError:
                    continue
        else:
            # Workspace scope: built-in domains
            for domain_name, rel_path in DOMAINS.items():
                all_domain_files_for_entries.append((domain_name, rel_path))

            # Custom files from filesystem
            for subdir in ["project", "personal"]:
                dir_path = kb_root / subdir
                if not dir_path.exists():
                    continue
                try:
                    for fpath in sorted(dir_path.iterdir()):
                        if fpath.suffix != ".md":
                            continue
                        rel = f"{subdir}/{fpath.name}"
                        if rel in DOMAINS.values():
                            continue
                        custom_name = fpath.stem
                        all_domain_files_for_entries.append((custom_name, rel))
                except OSError:
                    continue

        for domain_name, rel_path in all_domain_files_for_entries:
            file_path = kb_root / rel_path
            if not file_path.exists():
                continue
            try:
                content = file_path.read_text(encoding="utf-8")
            except OSError:
                continue

            # Find all ## YYYY-MM-DD entries
            for match in _re.finditer(r"^## (\d{4}-\d{2}-\d{2})\s*[—\-–]\s*(.+)$", content, _re.MULTILINE):
                date_str = match.group(1)
                entry_summary = match.group(2).strip()
                all_entries.append((date_str, domain_name, entry_summary))

        # Sort by date descending
        all_entries.sort(key=lambda x: x[0], reverse=True)

        # Take the 5 most recent entries
        recent_entries = all_entries[:5]

        if recent_entries:
            lines.append("### Recent Activity\n")
            lines.append("| Date | Domain | Summary |")
            lines.append("|------|--------|---------|")
            for date_str, domain_name, entry_summary in recent_entries:
                lines.append(f"| {date_str} | {domain_name} | {entry_summary} |")
            lines.append("")

            if len(all_entries) > 5:
                lines.append(f"*(Showing 5 of {len(all_entries)} total entries)*\n")
        else:
            lines.append("*No dated entries found in the knowledge base yet.*\n")

        # --- KB Storage Statistics ---
        all_domain_files = []
        for subdir in ["project", "personal"]:
            dir_path = kb_root / subdir
            if not dir_path.exists():
                continue
            try:
                for fpath in dir_path.iterdir():
                    if fpath.suffix == ".md":
                        all_domain_files.append(fpath)
            except OSError:
                continue

        total_bytes = 0
        file_stats = []  # (stem, size_bytes, token_est)
        for fpath in all_domain_files:
            try:
                size = fpath.stat().st_size
                total_bytes += size
                tok_est = size // 4
                file_stats.append((fpath.stem, size, tok_est))
            except OSError:
                continue

        # Sort by token count descending, take top 3
        file_stats.sort(key=lambda x: x[2], reverse=True)
        top3 = file_stats[:3]

        total_tokens = total_bytes // 4
        lines.append("")
        lines.append(f"📊 **KB Storage:** total {total_bytes:,} bytes / ~{total_tokens:,} tokens across {len(all_domain_files)} files")
        lines.append("⚠️ **Largest files:**")
        for stem, size_bytes, tok_est in top3:
            lines.append(f"   - {stem}.md: ~{tok_est:,} tokens")
        lines.append("💡 **Tip:** Use `mode=search` for targeted queries, `mode=summary` for section indexes, "
                      "and `mode=read` with `max_tokens` for safe reading.")

        return "\n".join(lines)

    def _mode_health(self, kb_root: Path) -> str:
        """Report KB schema health: front matter, tiers, staleness, links.

        Read-only and cheap: one discovery walk, one front-matter read and at
        most one staleness verdict per file.
        """
        # --- kb_schema: health mode ---
        if kb_schema is None:
            return (
                f"KB root: {kb_root}\n"
                "Problems:\n"
                "  - schema module unavailable (tools/kb_schema.py)"
            )

        kb = kb_schema.discover(kb_root)

        # Repo root for staleness: nearest `.git` at or above the KB (a
        # directory in a main checkout, a pointer file in a linked worktree).
        # With none, staleness is asked about the KB root itself, where it
        # answers 'unknown' instead of judging some unrelated tree.
        repo_root = _kb_git_tree(kb_root) or kb_root
        today = datetime.now().date()

        tier_counts = {"0": 0, "1": 0, "2": 0, "3": 0}
        unset_tiers = 0
        with_meta = 0
        problems: List[str] = []
        stale_lines: List[str] = []
        staleness_counts = {"fresh": 0, "stale": 0, "expired": 0, "unknown": 0}
        unknown_causes: dict = {}
        lifetime: List[str] = []

        for key in sorted(kb):
            meta = _kb_front_matter(kb[key])
            if meta:
                with_meta += 1

            tier = meta.get("tier")
            tier_text = str(tier).strip() if tier is not None else ""
            if tier_text in tier_counts:
                tier_counts[tier_text] += 1
            else:
                unset_tiers += 1

            errors = kb_schema.validate(meta)
            if errors:
                problems.append(f"  - {key}: {'; '.join(errors)}")

            # Exactly one verdict per file: staleness shells out to git, and it
            # already returns 'unknown' without a git call when a file makes no
            # verification claims.
            status, reason = kb_schema.staleness(meta, repo_root)
            staleness_counts[status] = staleness_counts.get(status, 0) + 1
            if status in ("stale", "expired"):
                stale_lines.append(f"  - {key}: {status} ({reason})")
            elif status == "unknown":
                cause = _kb_staleness_cause(reason)
                unknown_causes[cause] = unknown_causes.get(cause, 0) + 1

            expires = kb_schema.parse_date(meta.get("expires_when"))
            if expires is not None:
                days = (expires - today).days
                if days < 0:
                    lifetime.append(f"  - {key}: expired ({expires.isoformat()})")
                elif days <= _KB_LIFETIME_WINDOW_DAYS:
                    unit = "day" if days == 1 else "days"
                    lifetime.append(
                        f"  - {key}: expires {expires.isoformat()} (in {days} {unit})"
                    )

        # An 'unknown' verdict is NOT a clean bill of health: the reason names
        # what could not be measured. Dropping it would report a KB nobody
        # verified as problem-free, so each cause becomes one problem line -
        # aggregated by cause (never one line per file) and capped with an
        # explicit remainder so no cause disappears silently.
        ranked_causes = sorted(unknown_causes.items(), key=lambda item: (-item[1], item[0]))
        for cause, count in ranked_causes[:_KB_STALENESS_CAUSE_CAP]:
            unit = "file" if count == 1 else "files"
            problems.append(f"  - staleness unknown ({cause}): {count} {unit}")
        if len(ranked_causes) > _KB_STALENESS_CAUSE_CAP:
            problems.append(
                f"  - ... and {len(ranked_causes) - _KB_STALENESS_CAUSE_CAP} more staleness causes"
            )

        graph = kb_schema.link_graph(kb)
        link_total = sum(len(targets) for targets in graph["out"].values())

        lines = [f"KB root: {kb_root}"]
        lines.append(
            f"Files: {len(kb)} found, {with_meta} with front matter, "
            f"{len(kb) - with_meta} legacy (no front matter)"
        )
        lines.append(
            "Tiers: "
            + " ".join(f"t{name}={count}" for name, count in tier_counts.items())
            + f" unset={unset_tiers}"
        )

        lines.append("Problems:")
        lines.extend(problems or ["  none"])

        lines.append(
            "Staleness: "
            + " ".join(f"{name}={count}" for name, count in staleness_counts.items())
        )
        lines.extend(stale_lines[:_KB_REPORT_CAP] or ["  none"])
        if len(stale_lines) > _KB_REPORT_CAP:
            lines.append(f"  ... and {len(stale_lines) - _KB_REPORT_CAP} more")

        # A link whose target is not a discovered key is NOT automatically a
        # defect: it may point outside the KB (fine) or at a file the view
        # deliberately excludes (fine too).  Only a target that exists nowhere
        # is broken, so report the three classes separately and loudly favour
        # the only one a reader can act on.
        edges = kb_schema.classify_dangling(kb, graph["dangling"])
        broken = edges["broken"]
        excluded = edges["excluded"]
        external = edges["external"]

        lines.append(
            f"Links: {len(graph['out'])} files, {link_total} links, "
            f"{len(graph['dangling'])} not a KB key"
        )

        lines.append(f"Broken: {len(broken)}")
        if broken:
            lines.extend(f"  - {edge['source']} -> {edge['target']}" for edge in broken)
        else:
            lines.append("  none")

        lines.append(f"Excluded by view: {len(excluded)}")
        if excluded:
            lines.extend(
                f"  - {edge['source']} -> {edge['target']} ({edge['resolved']})"
                for edge in excluded
            )
        else:
            lines.append("  none")

        lines.append(f"External (not a defect): {len(external)}")
        if external:
            lines.extend(
                f"  - {edge['source']} -> {edge['target']}"
                for edge in external[:_KB_REPORT_CAP]
            )
            if len(external) > _KB_REPORT_CAP:
                lines.append(f"  ... and {len(external) - _KB_REPORT_CAP} more")
        else:
            lines.append("  none")

        lines.append(f"Unreachable: {len(graph['unreachable'])}")
        for key in graph["unreachable"][:_KB_REPORT_CAP]:
            lines.append(f"  - {key}")
        if len(graph["unreachable"]) > _KB_REPORT_CAP:
            lines.append(
                f"  ... and {len(graph['unreachable']) - _KB_REPORT_CAP} more"
            )

        lines.append("Lifetime:")
        lines.extend(lifetime or ["  none"])

        return "\n".join(lines)

    def _mode_list_tree(self, kb_root: Path) -> str:
        """Render the workspace KB as an indented navigation tree.

        Directories are ``dir/`` header lines, two spaces of indent per path
        depth; every file line is ``<name>.md  <badge>``, the badge being
        ``kb_schema.badge`` -- ``[tier | staleness | owner]`` with absent
        segments omitted.
        """
        # --- kb_schema: tree view ---
        kb = kb_schema.discover(kb_root)
        repo_root = _kb_git_tree(kb_root) or kb_root

        lines = ["## Knowledge Base - Workspace Tree\n"]
        if not kb:
            lines.append("(no domain files yet)")
            return "\n".join(lines)

        # Nested dict of the discovered keys: directory name -> subtree, file
        # name -> Path. Walking sorted keys keeps the output stable.
        tree: Dict[str, object] = {}
        for key in sorted(kb):
            node = tree
            parts = key.split("/")
            for part in parts[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    child = {}
                    node[part] = child
                node = child
            node[parts[-1]] = kb[key]

        def _render(node: Dict[str, object], depth: int) -> None:
            indent = "  " * depth
            for name in sorted(node):
                child = node[name]
                if isinstance(child, dict):
                    lines.append(f"{indent}{name}/")
                    _render(child, depth + 1)
                    continue
                meta = _kb_front_matter(child)
                status, reason = kb_schema.staleness(meta, repo_root)
                lines.append(
                    f"{indent}{child.name}  {kb_schema.badge(meta, status, reason)}"
                )

        _render(tree, 0)
        return "\n".join(lines)



# The `mode` Literal is a field annotation on `KnowledgeBaseTool`, so the
# table <- Literal consistency check can only run once that class exists; it
# still runs at import time, and refuses to load a drifted table.
_assert_mode_table_matches_literal()

