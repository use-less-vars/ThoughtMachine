"""Static guard: the host_bash badge has exactly ONE source, wired end to end.

The two bugs this pins
----------------------
``PUT /api/session/{id}/permissions`` publishes a cross-tab websocket frame
``permissions_changed``.  Nothing in the UI listened for it, and the header
danger pill read a SECOND source as a fallback::

    SessionTab.jsx:  sessionConfig?.permissions?.host_bash
                     ?? config?.session_permissions?.host_bash   # stale snapshot

The ``config`` snapshot is only refreshed by a ``config_changed`` apply, so a
grant revoked from another tab (or from ``PUT /api/workspace/{ws}/permissions``)
left the pill lit: the snapshot was older than the grant.  Deleting that
fallback was not enough on its own: the pill then DERIVED its state from the
effective grant, and the grant cannot express it.  ``armed`` vs ``off`` vs
``capped`` lives on Python-side provenance -- the veto carrier's own attribute
and the workspace ceiling's annotations, neither of which crosses a JSON
boundary -- so a client-side derivation can paint the RED "host shell is on"
chip for a session the workspace refuses.  The server now ships
``host_bash_state`` as a top-level sibling of ``permissions`` and the badge maps
that string only.

Five things must stay true for it to STAY fixed, and each one is a separate
assertion here:

1. ``SessionTab.jsx`` never reads a ``session_permissions`` snapshot for the
   host_bash pill (the pattern is matched, not the bare word, and JS comments are
   stripped first -- so prose explaining the removal, or a reader of a DIFFERENT
   permission, does not trip it); it reads ``sessionConfig?.hostBashState``
   EXACTLY ONCE, a second read being a re-derivation creeping back; and it never
   touches the ``host_bash`` GRANT at all -- no property read of that key and no
   comparison of it against an 'allow' / true grant.  The four server states
   plus the 'unknown' default are pinned positively too, so "delete the badge"
   is not a way to pass.
2. The store keeps a real ``receivePermissionsChanged`` PATCH reducer and
   ``SessionTab.jsx`` dispatches the frame's ``session_id`` into it -- a refactor
   that renames the reducer or drops the case severs the wire silently, because
   the pill would simply stop updating instead of crashing.
3. The backend publisher and the frontend handler agree on the event NAME.  This
   is the cross-layer contract that was missing: the literal published by
   ``web_ui/backend/event_forwarder.py::broadcast_permissions_changed`` is
   compared with the ``case`` labels ``SessionTab.jsx`` actually switches on.

4. ``ConfigPanel.jsx`` passes the enforced profile into SessionWorkspaceTab
   from the ONE store-derived value, and renders one per-ENTRY policy editor per
   session resource fed by the SERVED vocabulary (``GET /api/permission-vocab``)
   -- the old single-level "Effective profile (enforced):" box is gone.  The
   store field is the PRIMARY supplier: the tab-local ``sessionPerms.effective``
   snapshot may survive only as the single mount-time fallback, and even that
   is OPTIONAL (the payload-only ``storeEnforcedPermissions ?? null`` is a
   stricter fix and passes), and BOTH the GET and the PUT echo into the same
   ``receivePermissionsChanged`` writer as the frame, so the two paths cannot
   diverge.
5. ``permissionsResolvedAt`` has a READER outside the store: a field nothing
   reads is a field that silently never reaches the screen.

Hermetic: a handful of source files are read as text, nothing is imported and
no node/npm is required, so this runs in plain pytest on any machine.
"""

import ast
import os
import re

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SESSION_TAB = os.path.join(
    _ROOT, "web_ui", "frontend", "src", "components", "SessionTab.jsx"
)
_STORE = os.path.join(_ROOT, "web_ui", "frontend", "src", "store", "useStore.js")
_EVENT_FORWARDER = os.path.join(_ROOT, "web_ui", "backend", "event_forwarder.py")
_CONFIG_PANEL = os.path.join(
    _ROOT, "web_ui", "frontend", "src", "components", "ConfigPanel.jsx"
)
_SRC_DIR = os.path.join(_ROOT, "web_ui", "frontend", "src")

_EVENT_TYPE = "permissions_changed"


# ==========================================================================
# helpers
# ==========================================================================
def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _strip_js_comments(text: str) -> str:
    """Blank out ``/* ... */`` and ``// ...`` comments.

    The invariant is about CODE that reads a stale snapshot; a comment that
    explains why such a read was removed is documentation, not a second source.
    ``//`` inside a URL (``https://...``) is preceded by ``:`` and is left
    alone, so string literals are not mangled into false negatives.  The
    newlines inside a block comment are kept, so line numbers reported from
    the stripped text still point at the real source line.
    """
    text = re.sub(
        r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.DOTALL
    )
    return re.sub(r"(?<![:\w])//[^\n]*", "", text)


# ==========================================================================
# 1. one source for the host_bash badge: the server-decided state field
# ==========================================================================
# A read of the config SNAPSHOT for the host_bash key, in any of the shapes it
# has legitimately taken: config?.session_permissions?.host_bash,
# config.session_permissions.host_bash, config?.session_permissions?.['host_bash'].
_SNAPSHOT_HOST_BASH = re.compile(
    r"session_permissions\s*(?:\?\.|\.)\s*(?:host_bash\b|\[\s*['\"]host_bash['\"]\s*\])"
)
# The ONE live source: the server-decided state string the store patches into
# sessionConfigs[id].hostBashState.  It must be read exactly ONCE -- a second
# read is a re-derivation creeping back in.
_SERVER_STATE_READ = re.compile(r"sessionConfig\s*\?\s*\.\s*hostBashState\b")
# The GRANT is not consulted at all: no property read of the host_bash key ...
_HOST_BASH_GRANT_READ = re.compile(
    r"\.\s*host_bash\b|\[\s*['\"]host_bash['\"]\s*\]"
)
# ... and no comparison of a host_bash value against an open grant.
_HOST_BASH_GRANT_COMPARE = re.compile(
    r"\bhost_bash\b\s*(?:===|!==|==|!=)\s*"
    r"(?:['\"](?:allow|true)['\"]|true\b|false\b)"
)
# The badge's four server states plus the honest default, pinned POSITIVELY on
# the render side so deleting the pill is not a way to pass.  'off' is
# deliberately absent: it must render NOTHING.
_BADGE_RENDERINGS = ("armed", "live", "capped", "unknown")


def test_session_tab_badge_reads_the_server_state_field_once_and_never_the_grant():
    code = _strip_js_comments(_read(_SESSION_TAB))

    hits = [
        (code.count("\n", 0, m.start()) + 1, m.group(0))
        for m in _SNAPSHOT_HOST_BASH.finditer(code)
    ]
    assert not hits, (
        "SessionTab.jsx reads the host_bash grant from a config *snapshot* at "
        f"line(s) {[h[0] for h in hits]} ({[h[1] for h in hits]}).  A config "
        "snapshot can be older than the grant, so it must not be a fallback: "
        "the badge's only source is sessionConfig?.hostBashState, fed by the "
        "server's host_bash_state sibling."
    )

    reads = [
        code.count("\n", 0, m.start()) + 1 for m in _SERVER_STATE_READ.finditer(code)
    ]
    assert len(reads) == 1, (
        "SessionTab.jsx must read the server-decided badge state "
        "(`sessionConfig?.hostBashState`) exactly ONCE (found "
        f"{len(reads)} at line(s) {reads}).  A second read is a second "
        "derivation of a safety verdict: 'armed' / 'capped' / 'off' live on "
        "Python-side provenance -- the veto carrier's own attribute and the "
        "workspace ceiling's annotations -- and no JSON in the payload "
        "distinguishes them, so a client-side derivation can paint the RED "
        "'host shell is on' chip for a session the workspace refuses."
    )

    grant_reads = [
        (code.count("\n", 0, m.start()) + 1, m.group(0))
        for m in _HOST_BASH_GRANT_READ.finditer(code)
    ]
    assert not grant_reads, (
        "SessionTab.jsx reads the host_bash GRANT at line(s) "
        f"{[g[0] for g in grant_reads]} ({[g[1] for g in grant_reads]}).  The "
        "badge must not consult the grant: an effective grant cannot express "
        "'granted but the switch is off' or 'granted but the workspace ceiling "
        "refuses it', and a chip derived from it can light RED on a session the "
        "workspace refuses."
    )

    grant_compares = [m.group(0) for m in _HOST_BASH_GRANT_COMPARE.finditer(code)]
    assert not grant_compares, (
        "SessionTab.jsx compares a host_bash grant against an open grant "
        f"({grant_compares}): that is the deleted derivation returning.  The "
        "badge maps the server's host_bash_state string and nothing else."
    )

    for state in _BADGE_RENDERINGS:
        assert re.search(
            r"hostBashBadge\s*===\s*['\"]%s['\"]" % state, code
        ), (
            f"SessionTab.jsx no longer renders the '{state}' badge (no "
            f"`hostBashBadge === '{state}'` branch).  Dropping the second "
            "source must not mean deleting the badge: the chip is a safety "
            "affordance and needs exactly one live reader."
        )
    assert not re.search(r"hostBashBadge\s*===\s*['\"]off['\"]", code), (
        "SessionTab.jsx renders a chip for host_bash_state 'off': 'off' must be "
        "silence, so it has to map to no badge at all."
    )


# ==========================================================================
# 2. reducer exists AND the frame is dispatched into it
# ==========================================================================
def _reducer_body(source: str, name: str) -> str:
    """The text of action ``name`` up to the next top-level action key."""
    start = source.find(name)
    assert start != -1, f"{name} not found in the store"
    rest = source[start + len(name):]
    nxt = re.search(r"\n {2}[A-Za-z_][\w]*\s*:\s*\(", rest)
    return rest[: nxt.start()] if nxt else rest


def test_store_has_a_real_receive_permissions_changed_patch_reducer():
    store = _read(_STORE)
    assert re.search(r"\n {2}receivePermissionsChanged\s*:\s*\(", store), (
        "useStore.js has no receivePermissionsChanged reducer: the "
        "permissions_changed frame would have nowhere to land and the pill "
        "would keep rendering the last config_changed snapshot."
    )
    body = _reducer_body(store, "receivePermissionsChanged")
    assert "sessionConfigs" in body and "set(" in body, (
        "receivePermissionsChanged is not a sessionConfigs patch: it must "
        f"update the existing entry rather than replace it.  Body was:\n{body}"
    )


def test_session_tab_dispatches_permissions_changed_into_that_reducer():
    code = _strip_js_comments(_read(_SESSION_TAB))

    labels = set(re.findall(r"\bcase\s+['\"]([A-Za-z0-9_]+)['\"]\s*:", code))
    assert _EVENT_TYPE in labels, (
        f"SessionTab.jsx does not switch on '{_EVENT_TYPE}' (case labels "
        f"found: {sorted(labels)}).  The backend publishes the frame but no "
        "tab would act on it."
    )

    assert re.search(
        r"useStore\s*\.\s*getState\(\)\s*\.\s*receivePermissionsChanged\s*\(\s*"
        r"msg\.session_id\s*\|\|\s*currentSessionIdRef\.current",
        code,
    ), (
        "SessionTab.jsx does not dispatch '{0}' into "
        "receivePermissionsChanged(msg.session_id || currentSessionIdRef.current). "
        "That fallback is what lets an agent-less tab receive its own frame; "
        "a tab-local session id would leave cross-tab updates unapplied.".format(
            _EVENT_TYPE
        )
    )


# ==========================================================================
# 3. backend publisher and frontend handler agree on the event name
# ==========================================================================
def _published_event_type() -> str:
    """The event-type literal ``broadcast_permissions_changed`` actually sends."""
    tree = ast.parse(_read(_EVENT_FORWARDER))
    funcs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "broadcast_permissions_changed"
    ]
    assert funcs, (
        "event_forwarder.py has no broadcast_permissions_changed: the HTTP PUT "
        "publishes nothing, so no tab can ever learn about a permission write."
    )

    literals = set()
    for func in funcs:
        for call in ast.walk(func):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", None) == "broadcast":
                assert len(call.args) >= 2, (
                    "broadcast() call without an event-type argument"
                )
                arg = call.args[1]
                assert isinstance(arg, ast.Constant) and isinstance(arg.value, str), (
                    "broadcast_permissions_changed sends a non-literal event "
                    f"name ({ast.dump(arg)}); the cross-layer contract cannot "
                    "be checked, and a computed name drifts unnoticed."
                )
                literals.add(arg.value)

    assert len(literals) == 1, (
        f"broadcast_permissions_changed publishes several event names: {sorted(literals)}"
    )
    return literals.pop()


def test_backend_and_frontend_agree_on_the_event_name():
    published = _published_event_type()
    labels = set(
        re.findall(
            r"\bcase\s+['\"]([A-Za-z0-9_]+)['\"]\s*:",
            _strip_js_comments(_read(_SESSION_TAB)),
        )
    )
    assert published == _EVENT_TYPE, (
        "the publisher no longer sends the event schema {0!r} (it sends "
        "{1!r}); the frame, its store reducer and the docs must move together."
        .format(_EVENT_TYPE, published)
    )
    assert published in labels, (
        f"cross-layer contract broken: the backend publishes {published!r} but "
        f"SessionTab.jsx only handles {sorted(labels)}.  This is exactly the "
        "state that produced a permanently stale permission pill."
    )


# ==========================================================================
# 4. the displayed profile (the per-ENTRY editors and the SessionWorkspaceTab
#    prop pass) reads the store-derived `enforcedPermissions` / the SERVED
#    vocabulary, never the tab-local `sessionPerms` snapshot
# ==========================================================================
# ``ConfigPanel.jsx`` keeps TWO things per session: a tab-local REST snapshot
# (``sessionPerms``, refreshed only by this panel's own GET/PUT) and the ONE
# store field (``sessionConfigs[id].permissions``, written by both the
# ``permissions_changed`` frame and the GET/PUT echo).  The display must read
# the STORE -- otherwise a grant revoked from another tab leaves the editors and
# the SessionWorkspaceTab prop pass showing the older tab-local profile.  The
# snapshot may survive ONLY as the mount-time fallback, in exactly one place::
#
#     const enforcedPermissions = storeEnforcedPermissions ?? sessionPerms?.effective ?? null
#
# The fallback is OPTIONAL.  Dropping it altogether is a STRICTER fix, not a
# regression::
#
#     const enforcedPermissions = storeEnforcedPermissions ?? null
#
# so the guard accepts BOTH shapes: the invariant is that the STORE is the
# primary supplier and the tab-local snapshot is at most a fallback -- never
# that the snapshot must still be there.  What it refuses is the snapshot as
# the sole or the primary supplier.
#
# Each guard below asserts a COUNT, so a grep that matches nothing (anchor
# renamed, control deleted, file moved) fails loudly instead of passing
# silently.
_TAB_LOCAL_EFFECTIVE = re.compile(r"sessionPerms\s*(?:\?\.|\.)\s*effective")
# The ONE store-first derivation of ``enforcedPermissions``.
# ``storeEnforcedPermissions`` MUST come FIRST (the primary supplier); the
# tab-local fallback tail is OPTIONAL, so both shapes match:
#   storeEnforcedPermissions ?? sessionPerms?.effective ?? null   (fallback kept)
#   storeEnforcedPermissions ?? null                              (payload only)
_STORE_FIRST_DERIVATION = re.compile(
    r"const\s+enforcedPermissions\s*=\s*storeEnforcedPermissions\s*\?\?\s*"
    r"(?:sessionPerms\s*\?\.\s*effective\s*\?\?\s*)?null"
)
# The Permissions tab's per-ENTRY policy editors (the displayed profile).
# The old "Effective profile (enforced):" box was DELETED together with the
# single-level grain controls, so this guard now anchors on the
# EntryPolicyControl render site and runs to the tab's closing prose.  The
# INVARIANT is unchanged: what the operator edits/reads here comes from the ONE
# served vocabulary and from the ONE store-derived enforced profile -- never
# from a local table and never from the tab-local snapshot.
_ENTRY_CONTROLS_ANCHOR = "<EntryPolicyControl"
_ENTRY_CONTROLS_END = "Changes take effect on the next tool call."
# The served-vocabulary prop handed to every editor.
_SERVED_VOCAB_PROP = re.compile(r"vocab\s*=\s*\{\s*permissionVocab\s*\}")
# ...read from the store mirror of GET /api/permission-vocab, not a local copy.
_SERVED_VOCAB_READ = re.compile(
    r"const\s+permissionVocab\s*=\s*usePermissionVocab\s*\(\s*\)"
)
# The value each editor edits: the tab's raw grant map, keyed by resource.
_RAW_VALUE_PROP = re.compile(r"value\s*=\s*\{\s*permsRaw\s*\[\s*resource\s*\]\s*\}")
# The prop pass into the SessionWorkspaceTab pill.
_PROP_PASS_ENFORCED = re.compile(
    r"effectivePermissions\s*=\s*\{\s*enforcedPermissions\s*\}"
)
_PROP_PASS_TAB_LOCAL = re.compile(r"effectivePermissions\s*=\s*\{[^}]*sessionPerms")


def _config_panel_code() -> str:
    return _strip_js_comments(_read(_CONFIG_PANEL))


def _slice_between(code: str, start_anchor: str, end_anchor: str) -> str:
    """The text from ``start_anchor`` up to the next ``end_anchor`` after it."""
    start = code.find(start_anchor)
    assert start != -1, (
        f"anchor {start_anchor!r} not found in ConfigPanel.jsx: the guard can no "
        "longer locate what it is supposed to protect, so it must fail rather "
        "than pass on an empty slice."
    )
    end = code.find(end_anchor, start + len(start_anchor))
    assert end != -1, (
        f"end anchor {end_anchor!r} not found after {start_anchor!r} in "
        "ConfigPanel.jsx; the guarded block was restructured and this "
        "guard's slice would otherwise be unbounded."
    )
    return code[start:end]


def test_permission_entry_controls_read_the_served_vocabulary():
    code = _config_panel_code()
    block = _slice_between(code, _ENTRY_CONTROLS_ANCHOR, _ENTRY_CONTROLS_END)

    served = _SERVED_VOCAB_PROP.findall(block)
    assert len(served) >= 1, (
        "the per-entry permission editors no longer read the SERVED vocabulary "
        "(`vocab={permissionVocab}` is absent between "
        f"{_ENTRY_CONTROLS_ANCHOR!r} and {_ENTRY_CONTROLS_END!r}).  The entry "
        "set, its ORDER, the entry labels, the policy tokens and the "
        "cannot-edit reason all come from GET /api/permission-vocab; a local "
        "table would invent a vocabulary the backend never enforces."
    )

    assert _SERVED_VOCAB_READ.search(code), (
        "ConfigPanel.jsx no longer reads the served vocabulary into "
        "`const permissionVocab = usePermissionVocab()`.  The prop above must "
        "be the STORE mirror of GET /api/permission-vocab, not a local copy."
    )

    raw_edits = _RAW_VALUE_PROP.findall(block)
    assert len(raw_edits) >= 1, (
        "the editors no longer take their value from the tab's raw grant map "
        "(`value={permsRaw[resource]}` is absent between "
        f"{_ENTRY_CONTROLS_ANCHOR!r} and {_ENTRY_CONTROLS_END!r}).  Each row "
        "must show the STORED grant for its own resource; a row fed from any "
        "other map would display a grant the PUT cannot write back."
    )

    tab_local = _TAB_LOCAL_EFFECTIVE.findall(block)
    assert len(tab_local) == 0, (
        f"the permission editors read the tab-local snapshot {tab_local} "
        "instead of the raw map / the store-derived `enforcedPermissions`.  A "
        "tab-local snapshot is only refreshed by THIS panel's GET/PUT, so a "
        "grant revoked from another tab would leave it showing a stale "
        "profile."
    )


def test_tab_local_effective_survives_only_as_the_single_fallback():
    code = _config_panel_code()

    derivation = _STORE_FIRST_DERIVATION.search(code)
    assert derivation is not None, (
        "no `enforcedPermissions = storeEnforcedPermissions ?? ...` derivation "
        "in ConfigPanel.jsx.  The store field must be the PRIMARY supplier; "
        "both `storeEnforcedPermissions ?? sessionPerms?.effective ?? null` and "
        "the payload-only `storeEnforcedPermissions ?? null` qualify, so a "
        "dropped tab-local fallback is NOT a failure here.  Either the store "
        "read was dropped (no live updates), the tab-local snapshot was "
        "promoted to primary supplier, or the derivation was renamed -- all "
        "three sever the single source."
    )

    hits = [
        (code.count("\n", 0, m.start()) + 1, m.group(0), m.start(), m.end())
        for m in _TAB_LOCAL_EFFECTIVE.finditer(code)
    ]
    assert len(hits) <= 1, (
        "ConfigPanel.jsx reads the tab-local `sessionPerms.effective` snapshot "
        f"{len(hits)} time(s) (line(s) {[(h[0], h[1]) for h in hits]}); it may "
        "appear at most ONCE, and only inside the fallback derivation "
        "`storeEnforcedPermissions ?? sessionPerms?.effective ?? null` (0 hits "
        "is the payload-only shape and is fine).  Every additional reader is "
        "a second source that a cross-tab permissions_changed frame cannot "
        "update."
    )
    if hits:
        line, text, start, end = hits[0]
        assert derivation.start() <= start and end <= derivation.end(), (
            f"the only `sessionPerms.effective` reader is at line {line} "
            f"({text!r}), which is OUTSIDE the fallback derivation: a consumer "
            "was re-pointed at the tab-local snapshot instead of the store "
            "field."
        )


def test_session_workspace_tab_prop_pass_uses_the_store_derived_value():
    code = _config_panel_code()

    enforced = _PROP_PASS_ENFORCED.findall(code)
    assert len(enforced) >= 1, (
        "ConfigPanel.jsx no longer passes `effectivePermissions={enforcedPermissions}` "
        "into SessionWorkspaceTab.  The permission pill the operator sees in the "
        "workspace bar would fall back to whatever that component derives "
        "locally, i.e. a second source."
    )

    tab_local = _PROP_PASS_TAB_LOCAL.findall(code)
    assert len(tab_local) == 0, (
        f"the SessionWorkspaceTab prop pass feeds the tab-local snapshot "
        f"({tab_local}) instead of the store-derived `enforcedPermissions`."
    )


# ==========================================================================
# 5. the websocket frame and the REST (GET/PUT) echo share ONE writer
# ==========================================================================
def _js_function_block(code: str, name: str) -> str:
    """From ``const name = ...`` up to the next top-level ``const`` binding."""
    start = code.find(f"const {name} =")
    assert start != -1, (
        f"ConfigPanel.jsx no longer defines `{name}`: the guard cannot check "
        "its write path, so it fails rather than passing on an empty slice."
    )
    nxt = re.search(r"\n  const ", code[start + 1:])
    return code[start: start + 1 + nxt.start()] if nxt else code[start:]


def test_get_and_put_paths_both_echo_into_receive_permissions_changed():
    code = _config_panel_code()

    for func, path in (
        ("loadSessionPermissions", "GET /api/session/{id}/permissions"),
        ("putSessionPermissions", "PUT /api/session/{id}/permissions"),
    ):
        block = _js_function_block(code, func)
        calls = re.findall(
            r"useStore\s*\.\s*getState\(\)\s*\.\s*receivePermissionsChanged\s*\(", block
        )
        assert len(calls) >= 1, (
            f"`{func}` ({path}) does not echo its response into "
            "`useStore.getState().receivePermissionsChanged(...)` (0 call sites "
            f"found in the {func} body).  Without that echo the REST path and the "
            "permissions_changed frame become two writers, and whichever ran "
            "last wins on screen."
        )


def test_store_field_written_by_the_frame_is_the_one_the_panel_reads():
    panel = _config_panel_code()
    selectors = re.findall(
        r"s\.sessionConfigs\s*\[\s*sessionId\s*\]\s*\?\.\s*permissions\b", panel
    )
    assert len(selectors) >= 1, (
        "ConfigPanel.jsx no longer selects `s.sessionConfigs[sessionId]?.permissions` "
        "from the store: the field the permissions_changed frame patches has no "
        "reader on this panel, so the frame would update nothing on screen."
    )


# ==========================================================================
# 6. `permissionsResolvedAt` has a READER (today's defect was a write-only field)
# ==========================================================================
def test_permissions_resolved_at_has_a_reader_outside_the_store():
    store_abs = os.path.abspath(_STORE)
    readers = []
    for dirpath, _dirnames, filenames in os.walk(_SRC_DIR):
        for name in filenames:
            if not name.endswith((".js", ".jsx")):
                continue
            path = os.path.join(dirpath, name)
            if os.path.abspath(path) == store_abs:
                continue
            code = _strip_js_comments(_read(path))
            found = code.count("permissionsResolvedAt")
            if found:
                readers.append((os.path.relpath(path, _ROOT), found))

    assert len(readers) >= 1, (
        "no file under web_ui/frontend/src reads `permissionsResolvedAt` outside "
        "useStore.js.  The store WRITES it from the permissions_changed frame / "
        "REST echo, but a field with no reader is invisible: the resolved "
        "timestamp never reaches the screen, so a stale profile cannot be "
        "recognised as stale."
    )

    panel = _config_panel_code()
    selector_reads = re.findall(
        r"sessionConfigs\s*\[\s*sessionId\s*\]\s*\?\.\s*permissionsResolvedAt\b", panel
    )
    assert len(selector_reads) >= 1, (
        "`permissionsResolvedAt` is mentioned outside useStore.js "
        f"({sorted(readers)}) but ConfigPanel.jsx never READS it as "
        "`sessionConfigs[sessionId]?.permissionsResolvedAt`; the field must be "
        "consumed as store state, not merely named."
    )


# ==========================================================================
# 7. NO snapshot writer may BLANK a known permissions map by omission
#    (the STORE half of the same single-source invariant)
#
# The tab-local fallback is at most optional (section 4 above), so every
# consumer of the enforced profile reads the STORE field: ConfigPanel's
# `storeEnforcedPermissions` -> the `effectivePermissions` prop ->
# SessionWorkspaceTab's `effectivePermissions || permissions ||
# permissionDefaults`.  A writer that nulls a KNOWN permissions map because its
# payload omitted the key therefore drops the pill straight onto the safe-deny
# DEFAULTS -- silently, with no error anywhere on screen.  An absent
# `permissions` key is not a revocation: only a payload that CARRIES a map (or
# a first load, where there is nothing to preserve) may change the field.
# `receivePermissionsChanged` already documents that rule and never nulls a
# known set; the two SNAPSHOT writers used to.
# ==========================================================================
_PERMISSIONS_ASSIGN = re.compile(
    r"\bpermissions:\s*payload\?\s*\.\s*permissions\s*\?\?"
)
_PRESERVED_PERMISSIONS = re.compile(
    r"\bpermissions:\s*payload\?\s*\.\s*permissions\s*\?\?\s*"
    r"(?:state\.sessionConfigs\[sessionId\]\s*\?\s*\.\s*permissions"
    r"|existing\.permissions)\s*\?\?\s*null"
)


def test_no_snapshot_writer_blanks_a_known_permissions_map_by_omission():
    store = _strip_js_comments(_read(_STORE))

    for action in ("receiveSessionLoaded", "receiveConfigChanged"):
        body = _reducer_body(store, action)

        assert _PERMISSIONS_ASSIGN.search(body) is not None, (
            f"`{action}` in useStore.js no longer assigns `permissions:` from "
            "the payload.  Either the field was renamed or the writer was "
            "moved -- the guard cannot check the write, so it fails rather "
            "than passing on an empty slice."
        )
        assert _PRESERVED_PERMISSIONS.search(body) is not None, (
            f"`{action}` assigns `permissions: payload?.permissions ?? null`: a "
            "snapshot that OMITS the key blanks a permissions map the store "
            "already knew.  With the tab-local fallback gone, the pill then "
            "renders the safe-deny DEFAULTS (SessionWorkspaceTab: "
            "`effectivePermissions || permissions || permissionDefaults`) with "
            "no error anywhere on screen.  An absent key is not a revocation "
            "-- preserve the known map on omission, e.g. "
            "`payload?.permissions ?? existing.permissions ?? null`."
        )

