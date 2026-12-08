"""Shared, dependency-free schema helpers for the workspace knowledge base.

This module is deliberately standalone: stdlib only, no YAML library, no
pydantic, and no imports from the rest of the repository.  ``tools/knowledge_base.py``
and ``scripts/kb_audit.py`` are expected to import it later.

Nothing here may assume the knowledge base is about software.  A
``verified_against`` entry simply names a file that, *if it changes, invalidates
my claims* -- a code path or a document path are equally valid.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable

__all__ = [
    "SKIP_DIRS",
    "SKIP_FILES",
    "LEGACY_ALIASES",
    "LINK_RE",
    "PRIORITY_KEYS",
    "DEFAULT_ROOTS",
    "Runner",
    "parse_front_matter",
    "render_front_matter",
    "validate",
    "parse_date",
    "discover",
    "resolve",
    "link_graph",
    "classify_dangling",
    "default_runner",
    "staleness",
    "badge",
    "FRICTION_FILENAME",
    "FRICTION_ERROR_TYPES",
    "FRICTION_TOP_N",
    "FRICTION_RETRACTION_TYPE",
    "normalize_friction_description",
    "parse_friction_line",
    "make_friction_record",
    "make_friction_retraction",
    "is_friction_retraction",
    "friction_group_id",
    "friction_path",
    "read_friction",
    "aggregate_friction",
    "friction_retractions",
    "friction_report",
]


# ---------------------------------------------------------------------------
# 1. Front matter
# ---------------------------------------------------------------------------

#: Fixed emission order for the well-known keys (VERSION 1 of the format).
PRIORITY_KEYS: tuple[str, ...] = (
    "tier",
    "title",
    "owner",
    "last_verified",
    "verified_against",
    "expires_when",
)

#: A ``key: value`` line.  The key may not contain a colon; everything after the
#: first colon is the (still unparsed) value.
_KV_RE = re.compile(r"^([^:]+):(.*)$")

_NULLS = ("", "null", "~")

_TIER_VALUES = (0, 1, 2, 3)


def _unquote(value: str) -> str:
    """Strip one layer of matching single or double quotes."""
    s = value.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _parse_scalar(raw: str):
    """Parse one front-matter value.  Never coerces dates or ints."""
    s = raw.strip()
    if s.lower() in _NULLS:
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",") if part.strip()]
    return s


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Split ``text`` into ``(meta, body)``.

    A document whose first line is not ``---`` (a legacy doc) returns
    ``({}, text)`` untouched, as does a document whose ``---`` block is never
    closed.
    """
    if not isinstance(text, str) or not text:
        return {}, text

    lines = [line.rstrip("\r") for line in text.split("\n")]
    if lines[0].strip() != "---":
        return {}, text

    close = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            close = index
            break
    if close is None:
        return {}, text

    meta: dict = {}
    index = 1
    while index < close:
        stripped = lines[index].strip()
        if not stripped or stripped.startswith("#"):
            index += 1
            continue
        match = _KV_RE.match(stripped)
        if match is None:
            index += 1
            continue

        key = match.group(1).strip()
        raw = match.group(2).strip()
        index += 1

        # A bare ``key:`` may be followed by an indented block list.
        if raw == "":
            items: list[str] = []
            cursor = index
            while cursor < close:
                candidate = lines[cursor]
                if not candidate.strip() or candidate[:1] not in (" ", "\t"):
                    break
                item = candidate.strip()
                if item == "-" or item.startswith("- "):
                    items.append(item[1:])
                    cursor += 1
                    continue
                break
            if items:
                meta[key] = [
                    _unquote(item) for item in items if item.strip() != ""
                ]
                index = cursor
                continue

        meta[key] = _parse_scalar(raw)

    body = "\n".join(lines[close + 1:])
    if body.startswith("\n"):
        body = body[1:]
    return meta, body


def _render_scalar(value) -> str:
    s = "" if value is None else str(value)
    needs_quotes = (
        s == ""
        or s != s.strip()
        or s.lower() in ("null", "~")
        or (s.startswith("[") and s.endswith("]"))
        or s[0] in ("'", '"')
        or "," in s
        or "\n" in s
    )
    if needs_quotes:
        return '"' + s.replace('"', "'") + '"'
    return s


def _render_value(value) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_render_scalar(item) for item in value) + "]"
    return _render_scalar(value)


def render_front_matter(meta: dict) -> str:
    """Render ``meta`` as a ``---`` block that ``parse_front_matter`` can read back."""
    meta = meta if isinstance(meta, dict) else {}
    present = [key for key, value in meta.items() if value is not None]

    ordered = [key for key in PRIORITY_KEYS if key in present]
    ordered += sorted(key for key in present if key not in PRIORITY_KEYS)

    lines = ["---"]
    for key in ordered:
        lines.append(f"{key}: {_render_value(meta[key])}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def parse_date(value) -> datetime.date | None:
    """Tolerant date parse: ``YYYY-MM-DD``, ``YYYY-MM``, ``YYYY``, or a date."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    match = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?$", text)
    if match is None:
        return None

    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else 1
    day = int(match.group(3)) if match.group(3) else 1
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def validate(meta: dict) -> list[str]:
    """Return human-readable errors; an empty list means valid."""
    errors: list[str] = []
    if not isinstance(meta, dict):
        return ["front matter must be a mapping"]

    if meta.get("tier") is not None:
        tier = meta["tier"]
        ok = False
        if isinstance(tier, bool):
            ok = False
        elif isinstance(tier, int):
            ok = tier in _TIER_VALUES
        elif isinstance(tier, str):
            text = tier.strip()
            if text.isdigit():
                ok = int(text) in _TIER_VALUES
        if not ok:
            errors.append(
                f"invalid tier {tier!r}: must be 0, 1, 2 or 3"
            )

    if meta.get("last_verified") is not None:
        if parse_date(meta["last_verified"]) is None:
            errors.append(
                f"invalid last_verified {meta['last_verified']!r}: "
                "must be a date (YYYY, YYYY-MM or YYYY-MM-DD)"
            )

    if meta.get("verified_against") is not None:
        against = meta["verified_against"]
        if isinstance(against, str):
            errors.append(
                "invalid verified_against: must be a list of strings, not a bare string"
            )
        elif not isinstance(against, list) or not all(
            isinstance(item, str) for item in against
        ):
            errors.append(
                "invalid verified_against: must be a list of strings"
            )

    if meta.get("expires_when") is not None:
        expires = meta["expires_when"]
        if isinstance(expires, str) and expires.strip().lower() == "never":
            pass
        elif parse_date(expires) is None:
            errors.append(
                f"invalid expires_when {expires!r}: must be a date or the string 'never'"
            )

    return errors


# ---------------------------------------------------------------------------
# 2. Discovery
# ---------------------------------------------------------------------------

#: Directory names never descended into, anywhere in the tree.
SKIP_DIRS: frozenset[str] = frozenset({"PRIVATE", "_archive", "__pycache__"})

#: File names never discovered, anywhere in the tree. HANDOFF.md is machine-generated
#: from a manifest by scripts/gen_handoff.py: its digests are derived, so editorial
#: front matter on it is destroyed on the next generation and would be a lie.
SKIP_FILES: frozenset[str] = frozenset({"HANDOFF.md"})

#: The six historical flat domain names mapped onto their modern keys.
LEGACY_ALIASES: dict[str, str] = {
    "system_architecture": "project/system_architecture",
    "development_guides": "project/development_guides",
    "roadmap": "project/roadmap",
    "bugs_and_fixes": "personal/bugs_and_fixes",
    "lessons_learned": "personal/lessons_learned",
    "task_tracker": "personal/task_tracker",
}


def discover(kb_root: Path) -> dict[str, Path]:
    """Map ``key -> Path`` for every ``*.md`` under ``kb_root`` (recursive)."""
    root = Path(kb_root)
    found: dict[str, Path] = {}
    try:
        if not root.is_dir():
            return {}
        candidates = sorted(root.rglob("*.md"))
    except OSError:
        return {}

    for path in candidates:
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        parts = relative.parts
        if any(
            part in SKIP_DIRS or part.startswith(".") for part in parts
        ):
            continue
        if not relative.name.endswith(".md"):
            continue
        if relative.name in SKIP_FILES:
            continue
        key = relative.as_posix()[:-3]
        if not key:
            continue
        found[key] = path
    return found


def resolve(kb: dict, name: str) -> Path | None:
    """Resolve a caller-supplied name against a ``discover()`` mapping."""
    if not name or not isinstance(name, str):
        return None

    key = name.strip().replace("\\", "/")
    while key.startswith("./"):
        key = key[2:]
    if key.endswith(".md"):
        key = key[:-3]
    if not key:
        return None

    if key in kb:
        return kb[key]

    alias = LEGACY_ALIASES.get(key)
    if alias is not None and alias in kb:
        return kb[alias]

    suffix = "/" + key
    matches = [candidate for candidate in sorted(kb) if candidate.endswith(suffix)]
    if len(matches) == 1:
        return kb[matches[0]]
    return None


# ---------------------------------------------------------------------------
# 3. Link graph
# ---------------------------------------------------------------------------

#: Inline markdown link: ``[text](target)``.
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]*)\)")

#: Entry points used to decide reachability when the caller names none.
DEFAULT_ROOTS: tuple[str, ...] = ("project/ORIENTATION", "project/LOG")

_SKIP_SCHEMES = ("http://", "https://", "mailto:")


def _norm_segments(segments: list[str]) -> list[str]:
    """POSIX-style normalisation of a ``/``-split path (no ``os`` needed)."""
    out: list[str] = []
    for segment in segments:
        if segment in ("", "."):
            continue
        if segment == "..":
            if out and out[-1] != "..":
                out.pop()
            else:
                out.append("..")
            continue
        out.append(segment)
    return out


def _clean_target(raw_target: str) -> str | None:
    """Strip a raw link target down to its path part, or ``None`` to ignore it."""
    target = raw_target.strip()
    if not target:
        return None

    # Drop an optional markdown title: (path "Title").
    head, _, tail = target.partition(" ")
    if head and tail.strip()[:1] in ('"', "'"):
        target = head

    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()

    if target.lower().startswith(_SKIP_SCHEMES):
        return None
    if target.startswith("#"):
        return None

    target = target.split("#", 1)[0].strip()
    return target or None


def _link_to_key(source_key: str, raw_target: str) -> str | None:
    """Turn a raw link target into a ``discover()`` key, or ``None`` to ignore."""
    target = _clean_target(raw_target)
    if target is None:
        return None

    if target.startswith("/"):
        segments = target.lstrip("/").split("/")
    else:
        segments = source_key.split("/")[:-1] + target.split("/")

    normalised = _norm_segments(segments)
    if not normalised:
        return None

    key = "/".join(normalised)
    if key.endswith(".md"):
        key = key[:-3]
    return key or None


def _read_body(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return parse_front_matter(text)[1]


def link_graph(kb: dict, roots: list[str] | None = None) -> dict:
    """Build the out/in link graph, the dangling edges and the unreachable keys.

    ``dangling`` holds one ``[source_key, target as written]`` record per
    distinct (source, target) pair -- a file that links the same target twice
    contributes one record, not two.  These are simply the links whose target
    is not a discovered key: use :func:`classify_dangling` to tell the real
    defects (``broken``) from the ones that resolve fine on disk.
    """
    out: dict[str, list[str]] = {}
    incoming: dict[str, list[str]] = {key: [] for key in kb}
    dangling: list[list[str]] = []
    seen_dangling: set[tuple[str, str]] = set()

    for source_key in sorted(kb):
        targets: list[str] = []
        for match in LINK_RE.finditer(_read_body(kb[source_key])):
            target_key = _link_to_key(source_key, match.group(1))
            if target_key is None:
                continue
            if target_key not in kb:
                edge = (source_key, match.group(1).strip())
                if edge not in seen_dangling:
                    seen_dangling.add(edge)
                    dangling.append([source_key, match.group(1).strip()])
                continue
            if target_key not in targets:
                targets.append(target_key)
            if source_key not in incoming[target_key]:
                incoming[target_key].append(source_key)
        out[source_key] = targets

    entry_points = list(DEFAULT_ROOTS if roots is None else roots)

    reachable: set[str] = set()
    stack = [key for key in entry_points if key in kb]
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        for target in out.get(current, ()):
            if target in kb and target not in reachable:
                stack.append(target)

    unreachable = sorted(key for key in kb if key not in reachable)

    return {
        "out": out,
        "in": incoming,
        "dangling": dangling,
        "unreachable": unreachable,
    }


def _kb_root_of(kb: dict) -> Path | None:
    """Recover the discovery root of a ``discover()`` mapping (``None`` if empty)."""
    if not kb:
        return None
    shallowest = min(kb, key=lambda candidate: (candidate.count("/"), candidate))
    root = Path(kb[shallowest])
    for _ in shallowest.split("/"):
        root = root.parent
    return root


def _target_path(source_path: Path, kb_root: Path, target: str) -> Path:
    """Filesystem path *target* names, resolved from the SOURCE file's directory.

    A leading ``/`` is KB-root-relative (the convention ``_link_to_key`` uses),
    everything else is relative to the directory of the file holding the link.
    """
    if target.startswith("/"):
        joined = kb_root.joinpath(*_norm_segments(target.lstrip("/").split("/")))
    else:
        joined = source_path.parent.joinpath(*_norm_segments(target.split("/")))
    return Path(os.path.normpath(joined))


def classify_dangling(kb: dict, dangling: list[list[str]]) -> dict[str, list[dict]]:
    """Split ``link_graph``'s dangling edges into ``broken``/``excluded``/``external``.

    ``link_graph`` records every link whose target is not a discovered key, which
    conflates three very different situations:

    * ``external`` -- the target resolves, from the source file's own directory,
      to a real file OUTSIDE the knowledge base root (``docs/*`` and friends).
      Not a defect: the KB does not own that file;
    * ``excluded`` -- the target resolves to a real file INSIDE the root that
      ``discover()`` deliberately drops (``SKIP_FILES``/``SKIP_DIRS``).  Not a
      defect either: the file exists, the view just does not index it;
    * ``broken`` -- nothing exists at that path.  The only real defect.

    Each entry is ``{"source", "target", "resolved"}``: ``target`` as written in
    the document, and ``resolved`` the concrete file path (KB-root-relative) for
    ``excluded`` edges -- the path as written for the other two, where there is
    nothing on disk to name.
    """
    classes: dict[str, list[dict]] = {"broken": [], "excluded": [], "external": []}
    root = _kb_root_of(kb)
    if root is None:
        return classes

    for source_key, raw_target in dangling:
        key = _link_to_key(source_key, raw_target)
        target = _clean_target(raw_target)
        source_path = kb.get(source_key)
        if key is None or target is None or source_path is None:
            continue

        resolved = _target_path(Path(source_path), root, target)
        outside_root = key.startswith("..")
        if not resolved.exists():
            kind = "broken"
        elif outside_root:
            kind = "external"
        else:
            kind = "excluded"

        display = target
        if kind == "excluded":
            try:
                display = resolved.relative_to(root).as_posix()
            except ValueError:
                display = resolved.as_posix()

        classes[kind].append(
            {"source": source_key, "target": raw_target, "resolved": display}
        )

    return classes


# ---------------------------------------------------------------------------
# 4. Staleness
# ---------------------------------------------------------------------------


@runtime_checkable
class Runner(Protocol):
    """Runs a command and returns ``(returncode, stdout)``."""

    def __call__(self, args: list[str], cwd: str) -> tuple[int, str]:  # pragma: no cover
        ...


def default_runner(args: list[str], cwd: str) -> tuple[int, str]:
    """Run ``args`` under ``cwd`` with a hard timeout; return ``(rc, stdout)``.

    Host execution has exactly ONE door in this repository: ``host_run()``
    (``thoughtmachine/host_port.py``) owns the kill switch, the grant check,
    the timeout and the audit trail, and a module that spawns processes
    directly is a kill-switch violation.  The import is local so this module
    stays stdlib-only at import time.

    The bound is kept, not dropped: ``host_run`` kills the whole process group
    on timeout and reports ``TIMEOUT_EXIT_CODE`` (a non-zero code).  A missing
    binary, an OS error or a refusal raises ``OSError`` exactly as the plain
    ``subprocess.run`` call did, and :func:`staleness` turns that into
    ``unknown``.
    """
    from thoughtmachine.host_port import host_run  # local: keeps import cost off spawn

    result = host_run(
        list(args),
        workspace_id=os.environ.get("THOUGHTMACHINE_WORKSPACE_ID", ""),
        session_id=os.environ.get("THOUGHTMACHINE_SESSION_ID", ""),
        grain="git",
        cwd=cwd,
        timeout=10,
    )
    return result.exit_code, result.stdout


def staleness(
    meta: dict,
    repo_root: Path,
    *,
    runner: Runner | None = None,
    today: datetime.date | None = None,
) -> tuple[str, str]:
    """Return ``(status, reason)`` for one front-matter block."""
    meta = meta if isinstance(meta, dict) else {}
    today = today if today is not None else datetime.date.today()
    run = runner if runner is not None else default_runner

    # (a) an explicit expiry wins over everything else.
    expires = meta.get("expires_when")
    if expires is not None:
        never = isinstance(expires, str) and expires.strip().lower() == "never"
        if not never:
            expiry = parse_date(expires)
            if expiry is not None and expiry < today:
                return ("expired", f"expired when: {expiry.isoformat()}")

    # (b) no claims to check.
    last_verified = meta.get("last_verified")
    verified_against = meta.get("verified_against")
    if last_verified is None or verified_against is None:
        return ("unknown", "no last_verified/verified_against")

    verified_date = parse_date(last_verified)
    if verified_date is None:
        return ("unknown", f"unparseable last_verified: {last_verified}")

    if isinstance(verified_against, str):
        watched = [verified_against]
    elif isinstance(verified_against, list):
        watched = [item for item in verified_against if isinstance(item, str)]
    else:
        watched = []

    # (c) ask git what changed since the verification date.
    args = [
        "git",
        "log",
        f"--since={verified_date.isoformat()}",
        "--name-only",
        "--pretty=format:",
    ]
    try:
        code, output = run(args, str(repo_root))
    except OSError:
        # Missing git, an OS error, or a refused host port (``PermissionError``
        # is an ``OSError``): the default runner raises, an injected one may too.
        return ("unknown", "git unavailable")
    if code != 0:
        return ("unknown", "git unavailable")

    # (d) intersect the changed set with the watched set.
    changed = {
        line.strip() for line in (output or "").splitlines() if line.strip()
    }
    tracked = sorted(changed.intersection(watched))
    if tracked:
        listed = ", ".join(tracked[:3])
        return (
            "stale",
            f"{len(tracked)} tracked file(s) changed since "
            f"{verified_date.isoformat()}: {listed}",
        )
    return ("fresh", "")


def badge(meta: dict, status: str, reason: str = "") -> str:
    """Render a single-line, ASCII-safe badge for one domain."""
    meta = meta if isinstance(meta, dict) else {}

    def _squash(value) -> str:
        return " ".join(str(value).split())

    parts: list[str] = []

    tier = meta.get("tier")
    if tier is not None and _squash(tier):
        parts.append(f"tier {_squash(tier)}")

    state = _squash(status)
    if state:
        detail = _squash(reason)
        parts.append(f"{state}: {detail}" if detail else state)

    owner = meta.get("owner")
    if owner is not None and _squash(owner):
        parts.append(f"owner: {_squash(owner)}")

    line = "[" + " | ".join(parts) + "]"
    try:
        line.encode("ascii")
    except UnicodeEncodeError:
        line = line.encode("ascii", "replace").decode("ascii")
    return line


# ---------------------------------------------------------------------------
# 5. Friction log
# ---------------------------------------------------------------------------

#: The append-only ledger an agent writes when the KB, or a tool, got in its way.
#: One JSON object per line: a crash mid-write loses one entry, not the file.
FRICTION_FILENAME = "friction.jsonl"

#: The record type that WITHDRAWS a group of events.  A line with no ``type`` is
#: an EVENT record (that is what every line written before retraction existed
#: looks like), so no ledger ever has to be migrated or rewritten.
FRICTION_RETRACTION_TYPE = "retraction"

# --- the two record shapes ------------------------------------------------
#
# 1. a friction EVENT (one thing that got in the way), five keys:
#
#        {"ts": "2026-01-01T00:00:00Z", "seat": "w1", "error_type": "tool_gap",
#         "description": "no ripgrep in the sandbox", "count": 1}
#
#    ``count`` defaults to 1 and never drops below it.  A line may also carry an
#    ``id``; it is honoured when present, but never written by this module.
#
# 2. a RETRACTION of one event group ("that entry was wrong"), five keys:
#
#        {"type": "retraction", "target": "<group id>",
#         "reason": "why the entry was wrong", "seat": "w1",
#         "ts": "2026-01-01T00:10:00Z"}
#
#    It is APPENDED, never substituted: the refuted lines stay on disk byte for
#    byte, so a reader can still see what was claimed and what withdrew it.
#    ``target`` is the id the report prints beside each group - twelve hex chars
#    derived on READ from ``error_type`` + ``description`` (``friction_group_id``),
#    so records written before retraction existed are addressable without any
#    migration.  ``target`` and ``reason`` are required and non-empty on WRITE
#    (``make_friction_retraction`` refuses a blank one); on READ both are
#    tolerated, and a retraction naming no known group is a warning in the
#    report (``unknown_retractions``), never an error - the same tolerance an
#    unknown ``error_type`` gets.  ``seat``/``ts`` are the attribution every
#    event record carries.
#
# Neither shape can move an exit code: the ledger records observations, not
# defects.

#: The error types the report knows how to group by.  A record carrying anything
#: else is still stored and still reported - it is named in the report's
#: ``unknown_error_types`` instead of being silently rewritten to ``other``.
FRICTION_ERROR_TYPES: tuple[str, ...] = (
    "tool_gap",
    "tool_bug",
    "silent_failure",
    "false_negative",
    "permission",
    "timeout",
    "doc_rot",
    "protocol",
    "other",
)

#: How many aggregated entries a report shows unless the caller says otherwise.
FRICTION_TOP_N = 5

#: Defaults that make a half-written record usable instead of fatal.
_FRICTION_DEFAULT_ERROR_TYPE = "other"
_FRICTION_DEFAULT_SEAT = "unattributed"


def _utc_now_iso() -> str:
    """Now in UTC, ISO-8601, second resolution, with the trailing ``Z``."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    return now.isoformat().replace("+00:00", "Z")


def _text_or(value: Any, default: str) -> str:
    """``str(value).strip()``, or ``default`` when the value is absent or blank."""
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


def _friction_count(value: Any) -> int:
    """``int(value)`` when that works and lands at 1 or more, else ``1``."""
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 1
    return count if count >= 1 else 1


def _friction_record(payload: dict[str, Any]) -> dict[str, Any]:
    """Coerce one mapping into the five-key record shape; never raises.

    An explicit ``id`` on the line is kept as a sixth key (the writer never sets
    one, so an id-less line stays exactly five keys): it is one more way to
    address the record's group, and is never invented and never rewritten.
    """
    ts = payload.get("ts")
    row = {
        "ts": "" if ts is None else str(ts).strip(),
        "seat": _text_or(payload.get("seat"), _FRICTION_DEFAULT_SEAT),
        "error_type": _text_or(payload.get("error_type"), _FRICTION_DEFAULT_ERROR_TYPE),
        "description": normalize_friction_description(payload.get("description")),
        "count": _friction_count(payload.get("count")),
    }
    explicit = payload.get("id")
    if explicit is not None and str(explicit).strip():
        row["id"] = str(explicit).strip()
    return row


def normalize_friction_description(text: Any) -> str:
    """Collapse every whitespace run to a single space, so near-duplicates group."""
    if text is None:
        return ""
    try:
        return " ".join(str(text).split())
    except Exception:  # pragma: no cover - str() on a pathological object
        return ""


def parse_friction_line(line: str) -> dict[str, Any] | None:
    """One parsed record, or ``None`` for a blank line or a malformed one.

    A blank line is not malformed: an editor may end the file that way.  A
    malformed line is one that is not JSON, or is JSON that is not an object -
    the caller counts those separately and never treats them as a record.
    """
    text = line.strip() if isinstance(line, str) else ""
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("type") == FRICTION_RETRACTION_TYPE:
        return _friction_retraction_record(payload)
    return _friction_record(payload)


def make_friction_record(description: str, error_type: str, seat: str | None = None,
                         ts: str | None = None) -> dict[str, Any]:
    """Build one ledger record.  ``count`` is always 1: one row is one event."""
    return _friction_record({
        "ts": _utc_now_iso() if ts is None else ts,
        "seat": seat,
        "error_type": error_type,
        "description": description,
        "count": 1,
    })


def friction_group_id(error_type: Any, description: Any) -> str:
    """The deterministic id of one ``(error_type, description)`` group.

    Twelve hex chars, computed on READ from the canonical fields and never
    stored, so every record written before retraction existed is addressable by
    the id the report prints - no migration, no edit, no rewrite.
    """
    canonical = "\x1f".join((_text_or(error_type, _FRICTION_DEFAULT_ERROR_TYPE),
                             normalize_friction_description(description)))
    return hashlib.sha256(("friction-group:v1\x1f" + canonical).encode("utf-8")).hexdigest()[:12]


def is_friction_retraction(record: Any) -> bool:
    """True for a retraction record, False for an event record or anything unusable."""
    return isinstance(record, dict) and record.get("type") == FRICTION_RETRACTION_TYPE


def _friction_retraction_record(payload: dict[str, Any]) -> dict[str, Any]:
    """Coerce one mapping into the retraction shape; never raises.

    Read-time tolerance, deliberately: a blank ``target`` or ``reason`` parses
    into a record that says nothing and the report says so, instead of turning
    one hand-written line into a failed run for every other reader.
    """
    return {
        "type": FRICTION_RETRACTION_TYPE,
        "target": _text_or(payload.get("target"), ""),
        "reason": normalize_friction_description(payload.get("reason")),
        "seat": _text_or(payload.get("seat"), _FRICTION_DEFAULT_SEAT),
        "ts": "" if payload.get("ts") is None else str(payload.get("ts")).strip(),
    }


def make_friction_retraction(target: str, reason: str, seat: str | None = None,
                             ts: str | None = None) -> dict[str, Any]:
    """Build one retraction of the group ``target`` (see ``friction_group_id``).

    ``target`` and ``reason`` are required and must not be blank: a retraction
    that names nothing, or states no reason, is evidence of nothing, so it is
    refused here rather than appended.  This is the write-time half of the
    tolerance above - strict where a record is created, forgiving where one is
    read.
    """
    record = _friction_retraction_record({
        "target": target,
        "reason": reason,
        "seat": seat,
        "ts": _utc_now_iso() if ts is None else ts,
    })
    if not record["target"] or not record["reason"]:
        raise ValueError("a retraction needs a non-empty `target` id and `reason`")
    return record


def friction_path(root: Path) -> Path:
    """Where the ledger lives under one kb-root."""
    return Path(root) / FRICTION_FILENAME


def read_friction(root: Path) -> tuple[list[dict[str, Any]], int]:
    """``(records, malformed_line_count)``; a missing or unreadable ledger is empty.

    Both record shapes come back in one list, in file order: event records as
    five (or six, with an explicit ``id``) keys and retractions as the
    ``type``/``target``/``reason``/``seat``/``ts`` shape.  Callers that want the
    aggregates should use ``friction_report`` instead of sorting this out.
    """
    try:
        text = friction_path(root).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return [], 0
    records: list[dict[str, Any]] = []
    malformed = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        record = parse_friction_line(line)
        if record is None:
            malformed += 1
            continue
        records.append(record)
    return records, malformed


def _friction_groups(records: Sequence[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """``(groups by id, retractions)``; retractions are only collected, not applied."""
    groups: dict[str, dict[str, Any]] = {}
    retractions: list[dict[str, Any]] = []
    for record in records or ():
        if not isinstance(record, dict):
            continue
        if is_friction_retraction(record):
            retractions.append(_friction_retraction_record(record))
            continue
        row = _friction_record(record)
        group_id = friction_group_id(row["error_type"], row["description"])
        group = groups.get(group_id)
        if group is None:
            group = groups[group_id] = {
                "id": group_id,
                "error_type": row["error_type"],
                "description": row["description"],
                "count": 0,
                "last_seen": "",
                "seats": set(),
                "aliases": set(),
            }
        group["count"] += row["count"]
        group["last_seen"] = max(group["last_seen"], row["ts"])
        if row["seat"]:
            group["seats"].add(row["seat"])
        if row.get("id"):
            group["aliases"].add(row["id"])
    return groups, retractions


def _friction_entry(group: dict[str, Any]) -> dict[str, Any]:
    """One group as the report has always shown it: exactly these five keys."""
    return {
        "error_type": group["error_type"],
        "description": group["description"],
        "count": group["count"],
        "last_seen": group["last_seen"],
        "seats": sorted(group["seats"]),
    }


def _friction_sorted(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Most painful first; a total order, so two runs never disagree."""
    # Two stable passes, tie-breakers first: the second sort is the dominant one.
    entries.sort(key=lambda entry: (entry["error_type"], entry["description"]))
    entries.sort(key=lambda entry: (entry["count"], entry["last_seen"]), reverse=True)
    return entries


def _refuted_from_groups(groups: dict[str, dict[str, Any]],
                         retractions: Sequence[dict[str, Any]],
                         ) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """``(refuted entries by group id, sorted unknown targets)``.

    A retraction names a group id (or, when the line carries one, a record's own
    explicit ``id`` - one more alias for whatever group that record is in).
    Retracting the same group twice is harmless: the first retraction wins and
    the repeat is not counted again, so the report never shows a group twice.
    A target naming no known group is not an error - it lands in the returned
    unknown list and the report states it; nothing raises, nothing is dropped
    from disk.
    """
    refuted: dict[str, dict[str, Any]] = {}
    unknown: set[str] = set()
    for retraction in retractions:
        target = retraction["target"]
        group = groups.get(target)
        if group is None and target:
            group = next((g for g in groups.values() if target in g["aliases"]), None)
        if group is None:
            unknown.add(target)
            continue
        if group["id"] in refuted:
            continue
        entry = _friction_entry(group)
        entry["reason"] = retraction["reason"]
        entry["retracted_by"] = retraction["seat"]
        entry["retracted_at"] = retraction["ts"]
        refuted[group["id"]] = entry
    return refuted, sorted(unknown)


def _aggregate_friction(records: Sequence[dict[str, Any]]
                        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """``(active entries, refuted entries, unknown retraction targets)``."""
    groups, retractions = _friction_groups(records)
    refuted, unknown = _refuted_from_groups(groups, retractions)
    active = [_friction_entry(group) for group_id, group in groups.items()
              if group_id not in refuted]
    return _friction_sorted(active), _friction_sorted(list(refuted.values())), unknown


def aggregate_friction(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group by ``(error_type, normalized description)``, most painful first.

    Order is count DESC, then most recently seen DESC, then error type and
    description ASC - a total order, so two runs never disagree.

    Groups that a later retraction refutes are NOT part of this ranking: an
    entry that was withdrawn is not evidence of friction.  They are not hidden
    either - ``friction_retractions`` returns them, and ``friction_report``
    carries them under ``refuted`` so the withdrawal itself stays visible.
    """
    return _aggregate_friction(records)[0]


def friction_retractions(records: Sequence[dict[str, Any]]
                         ) -> tuple[list[dict[str, Any]], list[str]]:
    """``(refuted entries, unknown retraction targets)`` for one set of records.

    Each refuted entry is the five report keys plus ``reason`` (why it was
    withdrawn), ``retracted_by`` (the seat that withdrew it) and ``retracted_at``
    (when).  The unknown list names retractions that match no group; a ledger
    holding one is still perfectly readable, it just says so.
    """
    _active, refuted, unknown = _aggregate_friction(records)
    return refuted, unknown


def friction_report(root: Path, top_n: int | None = None) -> dict[str, Any]:
    """The aggregated friction report for one kb-root: read-only, never raises."""
    records, malformed = read_friction(root)
    entries, refuted, unknown_retractions = _aggregate_friction(records)
    limit = FRICTION_TOP_N if top_n is None else max(int(top_n), 0)
    unknown = sorted({entry["error_type"] for entry in entries
                      if entry["error_type"] not in FRICTION_ERROR_TYPES})
    report = {
        "entries": entries[:limit],
        "count": len(entries),
        "total_events": sum(entry["count"] for entry in entries),
        "malformed_lines": malformed,
        "unknown_error_types": unknown,
        "truncated": len(entries) > limit,
    }
    # Both extras appear only when the ledger actually holds a retraction, so a
    # ledger written before retraction existed still reports exactly the same
    # six keys it always did.
    if refuted:
        report["refuted"] = refuted
    if unknown_retractions:
        report["unknown_retractions"] = unknown_retractions
    return report
