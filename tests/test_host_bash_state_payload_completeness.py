"""
Static guard: every payload that ships session permissions also ships the badge.

``host_bash_state`` is a TOP-LEVEL sibling of the permission maps, never a key
inside them: ``armed``, ``capped`` and ``off`` all render ``host_bash`` as
denied, so the badge is NOT derivable from the map it rides beside.  A payload
that ships ``permissions`` without the sibling silently leaves the UI with a
wrong chip, and nothing else in the suite would notice -- so this module reads
the backend SOURCE (``ast``, no imports, no network) and refuses such a payload
structurally, plus one runtime arm pinning the response MODEL.

The rules:

RULE 1  a dict literal carrying ``permissions`` -- and which is a SESSION wire
        payload (see ``SESSION_PAYLOAD_MARKERS``) -- must also carry
        ``host_bash_state``.  ``**name`` unpacking is NOT a literal key: the
        unpacked name is resolved against the assignments of the SAME scope,
        and a name that does not resolve is REPORTED (never silently passed).
RULE 2  a dict literal whose ``type`` is the string ``session_loaded`` and
        which does not carry a truthy ``load_error`` must carry
        ``host_bash_state``.

The three ``load_error`` frames are excluded STRUCTURALLY by RULE 2 itself --
there is deliberately NO path/line allowlist for them: those frames are
emitted when NO session could be resolved, so any ``host_bash_state`` on them
would be fabricated.  Only a literal falsy ``load_error`` (``False``/``None``)
re-includes a frame in RULE 2.

Scope note on RULE 1: of the ``permissions`` dict literals in
``web_ui/backend/`` most are WORKSPACE permissions documents (``purpose`` /
``root`` / ``capabilities`` / ``declared_ceiling`` ...), container rows, or
test fixtures (a seeded ``config.json``).  None of those has a session badge to
carry, so RULE 1 is scoped by the sibling keys that make a literal a session
wire payload rather than by a path allowlist -- hence the empty ``EXEMPTIONS``
below.  The broad count of ``permissions`` literals is STILL asserted (the
non-vacuity self-check) so a scan that silently stops seeing dicts cannot pass.
"""

import ast
import sys
from pathlib import Path
from typing import Dict, List, NamedTuple, Tuple

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "web_ui" / "backend"

# Add project root so that the runtime arm's imports work standalone.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


#: Sibling keys that make a ``permissions`` dict literal a SESSION payload
#: shipped to the client (the broadcast frames and the embedded config dicts)
#: rather than a workspace/container document or a test fixture.
SESSION_PAYLOAD_MARKERS = frozenset(
    {"type", "session_id", "config", "settings", "merged_config"}
)

#: NON-VACUITY floors: measured counts in this tree are 37 ``permissions``
#: literals in total, 7 of them session payloads, and 8 ``session_loaded``
#: literals of which 5 carry no ``load_error``.  A scan that reports fewer
#: sites than these floors is broken and must fail loudly, not pass empty.
_MIN_PERMISSIONS_LITERALS = 8
_MIN_SESSION_PERMISSION_PAYLOADS = 5
_MIN_SESSION_LOADED_LITERALS = 3
_MIN_LOADED_FRAMES = 3

#: EXEMPTIONS: (relative path, line-independent payload description, reason).
#: Empty on purpose -- the rules are structural, so nothing needs exempting.
#: If a genuine site ever must be exempt, add ONE entry here matching the
#: site's sorted literal keys (that description survives line moves); never a
#: bare path glob, which would hide a new payload added to the same file.
EXEMPTIONS: Tuple[Tuple[str, str, str], ...] = ()


class _Site(NamedTuple):
    """One dict literal of interest, with everything a failure needs."""

    path: str
    lineno: int
    keys: Tuple[str, ...]
    has_state: bool
    unpack_satisfied: bool
    unresolved: Tuple[str, ...]

    @property
    def description(self) -> str:
        """Line-independent description of the payload (its sorted keys)."""
        return ",".join(self.keys)

    def where(self) -> str:
        """The offending location plus the dict's keys, for the message."""
        return f"{self.path}:{self.lineno} keys={list(self.keys)}"


def _backend_files() -> List[Path]:
    """Every ``.py`` under ``web_ui/backend/`` (no shell, no network)."""
    files: List[Path] = []
    for path in _BACKEND_DIR.rglob("*.py"):
        # Judge hidden/build dirs on the path RELATIVE to the backend root: an
        # absolute path may itself sit under a dotted directory (a git worktree
        # lives in ``.worktrees/``), which must not filter the whole scan away.
        parts = path.relative_to(_BACKEND_DIR).parts
        if "__pycache__" in parts or any(p.startswith(".") for p in parts):
            continue
        files.append(path)
    return sorted(files)


def _dict_keys(node: ast.Dict) -> Tuple[List[str], List[ast.expr]]:
    """Return (literal string keys, ``**unpack`` value expressions)."""
    keys: List[str] = []
    unpacks: List[ast.expr] = []
    for key, value in zip(node.keys, node.values):
        if key is None:
            unpacks.append(value)
        elif isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.append(key.value)
    return keys, unpacks


def _values_for(node: ast.Dict, name: str) -> List[ast.expr]:
    """Value expressions bound to the literal string key *name*."""
    return [
        value
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and key.value == name
    ]


def _is_truthy_literal(node: ast.expr) -> bool:
    """True unless *node* is a literal falsy constant (``False``/``None``/0/'').

    A non-constant expression counts as TRUTHY here, so an undecidable
    ``load_error`` keeps the frame IN scope for RULE 2 (a completeness guard
    fails closed: the missing badge is the bug we are hunting).
    """
    if isinstance(node, ast.Constant):
        return bool(node.value)
    return True


def _scope_assignments(scope: ast.AST) -> Dict[str, List[ast.expr]]:
    """``name -> assigned value expressions`` inside one scope subtree."""
    mapping: Dict[str, List[ast.expr]] = {}
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                mapping.setdefault(target.id, []).append(value)
    return mapping


def _enclosing_scope(node: ast.Dict, parents: Dict[ast.AST, ast.AST]) -> ast.AST:
    """The innermost function (or module) that lexically owns *node*."""
    current = parents.get(node)
    while current is not None and not isinstance(
        current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)
    ):
        current = parents.get(current)
    return current if current is not None else ast.Module(body=[], type_ignores=[])


def _resolve_unpacks(
    node: ast.Dict, scope: ast.AST, assignments: Dict[str, List[ast.expr]]
) -> Tuple[bool, Tuple[str, ...]]:
    """Resolve the ``**name`` arms of *node*.

    Returns ``(satisfied, unresolved)``: ``satisfied`` when an arm resolves --
    in this SAME scope -- to a dict literal that declares ``host_bash_state``;
    ``unresolved`` names every arm that could not be resolved, so the caller
    reports the site instead of passing it silently.
    """
    satisfied = False
    unresolved: List[str] = []
    for value in _dict_keys(node)[1]:
        if isinstance(value, ast.Dict):
            if "host_bash_state" in _dict_keys(value)[0]:
                satisfied = True
            else:
                unresolved.append("**{...} literal without host_bash_state")
            continue
        if isinstance(value, ast.Name):
            resolved = [
                assigned
                for assigned in assignments.get(value.id, [])
                if isinstance(assigned, ast.Dict)
            ]
            if any("host_bash_state" in _dict_keys(a)[0] for a in resolved):
                satisfied = True
            elif resolved:
                unresolved.append(f"**{value.id} (dict literal without host_bash_state)")
            else:
                unresolved.append(f"**{value.id} (no dict assignment in scope)")
            continue
        unresolved.append(f"**{ast.unparse(value)} (not statically resolvable)")
    return satisfied, tuple(unresolved)


def _site(
    node: ast.Dict,
    rel_path: str,
    parents: Dict[ast.AST, ast.AST],
) -> _Site:
    """Build a :class:`_Site` for one dict literal."""
    keys, _unpacks = _dict_keys(node)
    if "host_bash_state" in keys:
        return _Site(rel_path, node.lineno, tuple(sorted(keys)), True, True, ())
    scope = _enclosing_scope(node, parents)
    satisfied, unresolved = _resolve_unpacks(node, scope, _scope_assignments(scope))
    return _Site(
        rel_path,
        node.lineno,
        tuple(sorted(keys)),
        False,
        satisfied,
        unresolved,
    )


def _scan() -> Tuple[List[_Site], List[_Site], int]:
    """Scan the backend sources.

    Returns ``(permission_sites, session_loaded_sites, permission_literal_count)``
    where ``permission_sites`` holds only the SESSION permission payloads and
    ``permission_literal_count`` counts EVERY dict literal carrying
    ``permissions`` (the non-vacuity evidence for the scoped rule).
    """
    permission_sites: List[_Site] = []
    session_loaded_sites: List[_Site] = []
    permission_literal_count = 0

    for path in _backend_files():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        parents: Dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
        try:
            rel_path = path.relative_to(_REPO_ROOT).as_posix()
        except ValueError:  # pragma: no cover - defensive
            rel_path = path.as_posix()

        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys, _unpacks = _dict_keys(node)
            key_set = set(keys)

            if "permissions" in key_set:
                permission_literal_count += 1
                if key_set & SESSION_PAYLOAD_MARKERS:
                    permission_sites.append(_site(node, rel_path, parents))

            type_values = _values_for(node, "type")
            if not any(
                isinstance(value, ast.Constant) and value.value == "session_loaded"
                for value in type_values
            ):
                continue
            # RULE 2's structural exclusion: a frame that declares a truthy
            # ``load_error`` reports a load FAILURE, so no session was resolved
            # and any badge value on it would be fabricated.
            load_errors = _values_for(node, "load_error")
            if any(_is_truthy_literal(value) for value in load_errors):
                continue
            session_loaded_sites.append(_site(node, rel_path, parents))

    permission_sites.sort(key=lambda s: (s.path, s.lineno))
    session_loaded_sites.sort(key=lambda s: (s.path, s.lineno))
    return permission_sites, session_loaded_sites, permission_literal_count


def _is_exempt(site: _Site) -> bool:
    """True when *site* matches an explicit ``(path, description)`` exemption."""
    return any(
        path == site.path and description == site.description
        for path, description, _reason in EXEMPTIONS
    )


def _offenders(sites: List[_Site]) -> List[str]:
    """Render every site that ships a payload without ``host_bash_state``."""
    rendered: List[str] = []
    for site in sites:
        if site.has_state or site.unpack_satisfied or _is_exempt(site):
            continue
        detail = site.where()
        if site.unresolved:
            detail += f" unresolved_unpack={list(site.unresolved)}"
        rendered.append(detail)
    return rendered


def test_every_session_permission_payload_declares_host_bash_state():
    """RULE 1: a session permission payload must carry the badge sibling."""
    permission_sites, _loaded, literal_count = _scan()

    # NON-VACUITY: a scan that stopped seeing dict literals must not pass.
    assert literal_count >= _MIN_PERMISSIONS_LITERALS, (
        f"scan is vacuous: found only {literal_count} dict literal(s) carrying "
        f"'permissions' under {_BACKEND_DIR} (expected at least "
        f"{_MIN_PERMISSIONS_LITERALS}) -- the AST scan is broken, not the tree"
    )
    assert len(permission_sites) >= _MIN_SESSION_PERMISSION_PAYLOADS, (
        f"scan is vacuous: found only {len(permission_sites)} SESSION permission "
        f"payload literal(s) (expected at least "
        f"{_MIN_SESSION_PERMISSION_PAYLOADS}); markers="
        f"{sorted(SESSION_PAYLOAD_MARKERS)}"
    )

    offenders = _offenders(permission_sites)
    assert not offenders, (
        "dict literal(s) shipping a session 'permissions' map WITHOUT the "
        "top-level 'host_bash_state' sibling (the badge state is not derivable "
        "from the map, so the client would render the wrong chip):\n  "
        + "\n  ".join(offenders)
    )


def test_every_loaded_session_frame_declares_host_bash_state():
    """RULE 2: a ``session_loaded`` frame that loaded a session carries it."""
    _permission_sites, loaded_sites, _count = _scan()

    # NON-VACUITY: the three load_error frames are excluded by RULE 2 itself,
    # so the scan must still see the frames that DO load a session.
    assert len(loaded_sites) >= _MIN_SESSION_LOADED_LITERALS, (
        f"scan is vacuous: found only {len(loaded_sites)} 'session_loaded' dict "
        f"literal(s) without a truthy 'load_error' (expected at least "
        f"{_MIN_SESSION_LOADED_LITERALS}) -- the AST scan is broken, not the tree"
    )
    assert len(loaded_sites) >= _MIN_LOADED_FRAMES

    offenders = _offenders(loaded_sites)
    assert not offenders, (
        "session_loaded frame(s) emitted for a RESOLVED session WITHOUT the "
        "top-level 'host_bash_state' sibling (only a truthy 'load_error' frame "
        "may omit it -- no session is resolved there):\n  "
        + "\n  ".join(offenders)
    )


@pytest.mark.trust_harness
def test_session_detail_response_model_declares_host_bash_state():
    """RUNTIME arm: the FastAPI ``response_model`` must not strip the key.

    A route declared ``response_model=SessionDetailResponse`` silently DROPS
    any key the model does not declare, so the static scan above alone cannot
    prove the badge reaches the wire from ``GET /api/session/{id}``.
    """
    from web_ui.backend.session_routes import SessionDetailResponse

    fields = SessionDetailResponse.model_fields
    assert "host_bash_state" in fields, (
        "SessionDetailResponse does not declare 'host_bash_state', so the "
        f"response_model strips it; declared fields: {sorted(fields)}"
    )
