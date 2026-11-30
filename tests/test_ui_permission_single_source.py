"""Static guard: the host_bash pill has exactly ONE source, wired end to end.

The bug this pins
-----------------
``PUT /api/session/{id}/permissions`` publishes a cross-tab websocket frame
``permissions_changed``.  Nothing in the UI listened for it, and the header
danger pill read a SECOND source as a fallback::

    SessionTab.jsx:  sessionConfig?.permissions?.host_bash
                     ?? config?.session_permissions?.host_bash   # stale snapshot

The ``config`` snapshot is only refreshed by a ``config_changed`` apply, so a
grant revoked from another tab (or from ``PUT /api/workspace/{ws}/permissions``)
left the pill lit: the snapshot was older than the grant.  Deleting the fallback
fixed the rendering, but three things must stay true for it to STAY fixed, and
each one is a separate assertion here:

1. ``SessionTab.jsx`` never reads a ``session_permissions`` snapshot for the
   host_bash pill (the pattern is matched, not the bare word, and JS comments are
   stripped first -- so prose explaining the removal, or a reader of a DIFFERENT
   permission, does not trip it).  The surviving single source is pinned
   positively too, so "delete the badge" is not a way to pass.
2. The store keeps a real ``receivePermissionsChanged`` PATCH reducer and
   ``SessionTab.jsx`` dispatches the frame's ``session_id`` into it -- a refactor
   that renames the reducer or drops the case severs the wire silently, because
   the pill would simply stop updating instead of crashing.
3. The backend publisher and the frontend handler agree on the event NAME.  This
   is the cross-layer contract that was missing: the literal published by
   ``web_ui/backend/event_forwarder.py::broadcast_permissions_changed`` is
   compared with the ``case`` labels ``SessionTab.jsx`` actually switches on.

Hermetic: three source files are read as text, nothing is imported and no
node/npm is required, so this runs in plain pytest on any machine.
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
# 1. one source for the host_bash pill
# ==========================================================================
# A read of the config SNAPSHOT for the host_bash key, in any of the shapes it
# has legitimately taken: config?.session_permissions?.host_bash,
# config.session_permissions.host_bash, config?.session_permissions?.['host_bash'].
_SNAPSHOT_HOST_BASH = re.compile(
    r"session_permissions\s*(?:\?\.|\.)\s*(?:host_bash\b|\[\s*['\"]host_bash['\"]\s*\])"
)
# The surviving single source: the live effective set published over the WS.
_LIVE_HOST_BASH = re.compile(
    r"sessionConfig\s*\?\.\s*permissions\s*\?\.\s*host_bash\b"
)


def test_session_tab_reads_host_bash_from_one_source_only():
    code = _strip_js_comments(_read(_SESSION_TAB))

    hits = [
        (code.count("\n", 0, m.start()) + 1, m.group(0))
        for m in _SNAPSHOT_HOST_BASH.finditer(code)
    ]
    assert not hits, (
        "SessionTab.jsx reads the host_bash grant from a config *snapshot* at "
        f"line(s) {[h[0] for h in hits]} ({[h[1] for h in hits]}).  A config "
        "snapshot can be older than the grant, so it must not be a fallback: "
        "the pill's only source is sessionConfig?.permissions?.host_bash, fed "
        "by the permissions_changed frame."
    )

    assert _LIVE_HOST_BASH.search(code), (
        "SessionTab.jsx no longer derives the host_bash pill from the live "
        "effective set (sessionConfig?.permissions?.host_bash).  Deleting the "
        "second source must not mean deleting the badge: the danger pill is a "
        "safety affordance and needs exactly one live reader."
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
