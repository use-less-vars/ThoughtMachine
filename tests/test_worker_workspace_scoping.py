"""B6 — workspace scoping of the active-worker listing (RED regression).

Shape (A) defect: a worker registered with an empty ``session_id`` (``""``) has
no workspace attribution, yet ``_collect_active_workers(ws_id)`` falls back to a
full-registry scan whose guard

    if sid and owner_ws != ws_id:
        continue

treats ``sid == ""`` as falsy, so the unscoped worker is appended for *every*
``ws_id``.  The hidden invariant — an empty-session worker must not be listed in
*any* workspace — is asserted here against the real production function.

``test_empty_session_worker_not_listed_in_any_workspace`` is the RED test; the
two characterisation tests pin the current registry surface (the 4-tuple key
that carries ``workspace_id`` as its LAST component) and the session-agnostic
``find_workers_by_name``.

Fakes follow ``tests/test_active_workers.py``: lightweight ``SimpleNamespace``
threads, with ``SessionRegistry.get_default`` and ``_get_worker_manager`` patched
at the module attribute the production code reads lazily at call time.
"""

from types import SimpleNamespace

import pytest

from tools.workspace.worker_registry import WorkerRegistry, key_matches, make_key
from web_ui.backend import workspace_routes

#: The workspace every registration in this module is scoped to.  Registry keys
#: carry a workspace component, so a registration without one is not expressible
#: -- this is the value under test, not a placeholder for a missing argument.
_WS = "ws-test"


# ── helpers (mirroring tests/test_active_workers.py) ────────────────────────


def _thread(worker_name, instance_id=1, status="ready", started_at=None,
            session_id="", last_heartbeat=None, container_id=None):
    """Dict-free stand-in for a live WorkerThread (no real thread)."""
    return SimpleNamespace(
        worker_name=worker_name,
        instance_id=instance_id,
        status=status,
        started_at=started_at,
        session_id=session_id,
        last_heartbeat=last_heartbeat,
        container_id=container_id,
    )


def _patch_session_registry(monkeypatch, sessions):
    """Patch ``SessionRegistry.get_default`` (imported lazily inside
    workspace_routes at call time, so patching the module attr is enough)."""
    import session.session_registry as sreg

    fake = SimpleNamespace(get_all=lambda: sessions)
    monkeypatch.setattr(
        sreg.SessionRegistry, "get_default", classmethod(lambda cls: fake)
    )


def _patch_manager(monkeypatch, manager):
    monkeypatch.setattr(workspace_routes, "_get_worker_manager", lambda: manager)


@pytest.fixture(autouse=True)
def _isolate_worker_registry():
    """Snapshot/restore the shared registry so no test pollutes its peers."""
    reg = WorkerRegistry.get_instance()
    with reg._registry_lock:
        before = dict(reg._worker_registry)
    yield
    with reg._registry_lock:
        reg._worker_registry.clear()
        reg._worker_registry.update(before)


# ── RED: an unscoped worker leaks into every workspace ────────────────────


def test_empty_session_worker_not_listed_in_any_workspace(monkeypatch):
    """An empty-session worker must not appear for *any* ``ws_id``.

    Forces the fallback branch of ``_collect_active_workers`` (no open session
    maps to the workspace) and drives the real production function against the
    real (shared) WorkerRegistry.
    """
    reg = WorkerRegistry.get_instance()
    reg.register_worker("", "ghost", _thread("ghost", session_id=""),
                        workspace_id=_WS)

    manager = SimpleNamespace(_registry=reg)
    _patch_manager(monkeypatch, manager)
    _patch_session_registry(monkeypatch, {})  # no open session -> fallback path

    ws_a = workspace_routes._collect_active_workers("ws-A")
    ws_b = workspace_routes._collect_active_workers("ws-B")

    names_a = [e["worker_name"] for e in ws_a]
    names_b = [e["worker_name"] for e in ws_b]
    assert "ghost" not in names_a, (
        "empty-session worker leaked into workspace ws-A active workers: "
        f"{names_a}"
    )
    assert "ghost" not in names_b, (
        "empty-session worker leaked into workspace ws-B active workers: "
        f"{names_b}"
    )


# ── characterisation: current registry surface ──────────────────────────────


def test_registry_key_carries_workspace_scope():
    """Registry keys are 4-tuples
    ``(session_id, worker_name, instance_id, workspace_id)`` -- the workspace is
    the LAST component, so ``key[:3]`` still reads as the old key.

    This test REPLACES ``test_registry_key_has_no_workspace_scope``, which
    pinned the pre-flip contract ("the key carries no workspace scope").  That
    property is retired by this chunk on purpose: the absent workspace
    component was the F4 hole -- an entry that cannot name its workspace cannot
    be filtered on that axis, so two workspaces reusing the same
    ``(session_id, worker_name, instance_id)`` collided.  The invariant asserted
    below is the new, deliberately-true one; it is not a weakening of the old
    test but its inversion.
    """
    reg = WorkerRegistry.get_instance()
    reg.register_worker("sess-2", "scoped",
                        _thread("scoped", session_id="sess-2"), instance_id=1,
                        workspace_id=_WS)

    all_workers = reg.get_all_workers()
    key = ("sess-2", "scoped", 1, _WS)
    assert key in all_workers, f"registered key {key!r} absent from {list(all_workers)!r}"
    assert key == ("sess-2", "scoped", 1, _WS)
    # (session_id, worker_name, instance_id, workspace_id) -- workspace LAST.
    assert len(key) == 4
    assert key[0] == "sess-2"
    assert key[1] == "scoped"
    assert key[2] == 1
    assert key[3] == _WS


def test_find_workers_by_name_is_session_agnostic():
    """``find_workers_by_name`` matches on the worker name alone, so the same
    name under two session ids yields both entries."""
    reg = WorkerRegistry.get_instance()
    reg.register_worker("sess-a", "dup", _thread("dup", session_id="sess-a"),
                        workspace_id=_WS)
    reg.register_worker("sess-b", "dup",
                        _thread("dup", session_id="sess-b"), instance_id=1,
                        workspace_id=_WS)

    found = reg.find_workers_by_name("dup")
    assert len(found) == 2
    assert {sid for sid, _t in found} == {"sess-a", "sess-b"}


# ── S2 chunk 2b: the workspace axis is STRICT ──────────────────────────────
#
# The workspace axis shipped FAIL-OPEN as a migration bypass: a key with no
# workspace component matched ANY ``workspace_id`` filter.  That was only ever
# correct while the writers still stored 3-tuples.  Every writer now calls
# :func:`make_key`, so the bypass can no longer be "temporarily harmless" --
# it means the FIRST production caller that filters by workspace matches every
# workspace.  The three tests below pin the strict rule from both ends: the
# registry cannot confuse two workspaces in practice, and ``key_matches``
# refuses a workspace-less key by construction.


def test_two_workspaces_with_the_same_session_and_worker_do_not_collide():
    """One identity, two workspaces: two entries, and neither read sees the other.

    This is the structural F4 proof, and the reason the workspace component
    exists.  While ``(session_id, worker_name, instance_id)`` was the WHOLE key,
    registering the same worker in a second workspace EVICTED the first, and
    every read was whichever workspace wrote last.  Driving the real registry
    API (``register_worker`` / ``get_worker`` / ``unregister_worker``) with one
    session id and one worker name in two workspaces is the only way to show the
    collision is now impossible rather than merely absent from the current call
    sites -- a test that renamed the worker to dodge the collision would prove
    nothing about it.

    Fails if ``make_key`` ever drops the workspace component (the two
    registrations collapse onto one key and the count check reads 1) or if
    ``get_worker`` ever resolves without it (ws-a's read returns ws-b's object).
    """
    sid, name = "sess-shared", "w-shared"
    reg = WorkerRegistry.get_instance()
    thread_a = _thread(name, session_id=sid, status="ready")
    thread_b = _thread(name, session_id=sid, status="busy")
    assert thread_a is not thread_b

    reg.register_worker(sid, name, thread_a, instance_id=1, workspace_id="ws-a")
    reg.register_worker(sid, name, thread_b, instance_id=1, workspace_id="ws-b")
    try:
        stored = reg.get_all_workers()
        same_identity = [k for k in stored if k[0] == sid and k[1] == name]
        assert len(same_identity) == 2, (
            "the registry could not hold one (session_id, worker_name, "
            f"instance_id) in two workspaces: keys={sorted(stored)!r}"
        )
        assert sorted(str(k[3]) for k in same_identity) == ["ws-a", "ws-b"]

        assert reg.get_worker(sid, name, 1, workspace_id="ws-a") is thread_a
        assert reg.get_worker(sid, name, 1, workspace_id="ws-b") is thread_b
        # Neither read can see the other workspace's object ...
        assert reg.get_worker(sid, name, 1, workspace_id="ws-a") is not thread_b
        assert reg.get_worker(sid, name, 1, workspace_id="ws-b") is not thread_a
        # ... and a workspace that registered nothing gets ``None``, not a
        # consolation hit from whatever else shares the session id.
        assert reg.get_worker(sid, name, 1, workspace_id="ws-c") is None
    finally:
        reg.unregister_worker(sid, name, instance_id=1, workspace_id="ws-a")
        reg.unregister_worker(sid, name, instance_id=1, workspace_id="ws-b")

    assert reg.get_worker(sid, name, 1, workspace_id="ws-a") is None
    assert reg.get_worker(sid, name, 1, workspace_id="ws-b") is None


def test_legacy_key_without_workspace_matches_no_named_workspace():
    """A 3-tuple key must match NO workspace filter -- the bypass is gone.

    This is the regression test for the deleted clause, and it can only pass
    while ``key_matches`` is strict.  While the fail-open bypass existed, a key
    with no workspace component returned ``True`` for EVERY ``workspace_id``
    filter -- i.e. one production caller filtering by workspace would have
    swept the whole registry.  Restoring the bypass (in any spelling: an
    ``is not None`` guard on the key's component, a defaulted workspace in
    ``key_parts``, or a padded ``""``/``None`` workspace) makes this fail.
    """
    legacy_key = ("sess-legacy", "w-legacy", 1)
    assert len(legacy_key) == 3  # no workspace component at all

    assert key_matches(legacy_key, workspace_id=_WS) is False
    # Every named workspace is refused, not just the one under test: the rule is
    # "no workspace on the key matches NO workspace", not an accidental miss.
    assert key_matches(legacy_key, workspace_id="ws-any-other") is False
    # A supplied session filter does not resurrect it -- the workspace axis
    # refuses on its own, independently of the other axes.
    assert key_matches(legacy_key, session_id="sess-legacy",
                       workspace_id=_WS) is False

    # The flip is scoped to the workspace axis: "None means do not narrow" still
    # holds everywhere else, so a legacy key stays addressable without a filter.
    assert key_matches(legacy_key) is True
    assert key_matches(legacy_key, session_id="sess-legacy") is True
    assert key_matches(legacy_key, worker_name="w-legacy", instance_id=1) is True


def test_key_matches_requires_the_keys_own_workspace():
    """A workspace-carrying key matches its own workspace and no other.

    ``key_matches`` is the single narrowing decision for the whole registry, so
    the rule it enforces at unit level is the rule every caller inherits: the
    key's own workspace must BE the workspace asked for.  Asserting it directly
    (not only through ``get_worker``) keeps a tolerant comparison -- ``in``, a
    ``startswith``, or a missing ``!=`` -- from slipping past the registry tests
    while still matching foreign workspaces here.
    """
    key_a = make_key("sess-km", "w-km", 1, workspace_id="ws-a")
    key_b = make_key("sess-km", "w-km", 1, workspace_id="ws-b")
    assert key_a != key_b  # the workspace is the only thing telling them apart

    assert key_matches(key_a, workspace_id="ws-a") is True
    assert key_matches(key_b, workspace_id="ws-b") is True
    assert key_matches(key_a, workspace_id="ws-b") is False
    assert key_matches(key_b, workspace_id="ws-a") is False

    # No filter still matches: strictness lives on the FILTER axis, it is not a
    # licence to stop matching keys that no filter addresses.
    assert key_matches(key_a) is True
    assert key_matches(key_b) is True
