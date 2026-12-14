"""The live tab registry must survive a ``web_ui.backend*`` module purge.

``tests/integration/harness.py`` drops every ``web_ui.backend`` module from
``sys.modules`` (``_PURGE_PREFIXES`` + ``SysModulesSnapshot.purge``) and lets
the next import build FRESH module objects.  That is a real CI ordering, not a
hypothetical: the restart flow ``stop_fn(rmtree=False, restore_env=False)``
(``harness.py``) deliberately skips ``_restore_module_state()``, so the fresh
objects stay in ``sys.modules`` for the rest of the process and every later
test runs against them.

If the registry is owned by the purged module, the reload hands production a
brand-new EMPTY set while the tab sits in the one the test patched, so the
broadcast reaches zero tabs -- the ``[] == ['providers_list']`` CI ghost,
green when the file runs alone and red in a full-repo run.

This module recreates that ordering deterministically and in-process: patch
the registry, purge the module, then assert a broadcast through the RELOADED
module still reaches the patched tab.  No sleeps, no provider files, no real
socket -- and the failure message names what never arrived.
"""

import importlib
import sys

import web_ui.backend as backend_pkg
import web_ui.backend.event_forwarder as forwarder

_MODULE = "web_ui.backend.event_forwarder"


class _Tab:
    """A bridge-shaped object: the registry only needs ``_forwarder``."""

    def __init__(self):
        self.frames = []
        self._session_id = "sess-purge"
        self._forwarder = forwarder.EventForwarder(owner=self)
        self._forwarder.register_websocket(id(self), self.frames.append)


def test_broadcast_reaches_patched_registry_after_a_backend_module_purge():
    tab = _Tab()
    saved_module = sys.modules[_MODULE]
    saved_attr = getattr(backend_pkg, "event_forwarder", None)
    saved_registry = set(saved_module._active_tab_bridges)
    reloaded = None
    try:
        # ── the "patch the registry" step every fixture in this repo performs ──
        saved_module._active_tab_bridges.clear()
        saved_module._active_tab_bridges.add(tab)

        # ── the harness purge: the name is dropped and re-imported fresh ──────
        del sys.modules[_MODULE]
        reloaded = importlib.import_module(_MODULE)
        assert reloaded is not saved_module, (
            "purge simulation did not build a fresh module object; this test "
            "would not be exercising the reload it exists to cover"
        )
        assert hasattr(reloaded, "_active_tab_bridges"), (
            "the reloaded module lost the _active_tab_bridges name entirely"
        )

        # ── the invariant: one registry identity, however often we reload ─────
        assert reloaded._active_tab_bridges is saved_module._active_tab_bridges, (
            "the tab registry was RE-CREATED by the module reload: the reloaded "
            "module owns a fresh set "
            f"(id={id(reloaded._active_tab_bridges)}, "
            f"size={len(reloaded._active_tab_bridges)}) while the tab was "
            f"registered in id={id(saved_module._active_tab_bridges)}. "
            "Production now reads a registry the test never patched, so a "
            "broadcast reaches zero tabs."
        )
        assert tab in reloaded._active_tab_bridges, (
            "the tab is missing from the reloaded module's registry"
        )

        # ── and the broadcast published through the RELOADED module lands ─────
        reloaded.EventForwarder.broadcast_permissions_changed(
            "sess-purge", {"filesystem": "write"}, {}, "2024-01-01T00:00:00Z"
        )
        assert [f["type"] for f in tab.frames] == ["permissions_changed"], (
            "broadcast_permissions_changed reached no tab after the module "
            f"reload: expected exactly one 'permissions_changed' frame, got "
            f"{tab.frames!r}"
        )
    finally:
        # MANDATORY: leave ``sys.modules``, the package attribute and the
        # registry exactly as found, so no later test is poisoned by this one.
        sys.modules[_MODULE] = saved_module
        if saved_attr is not None:
            backend_pkg.event_forwarder = saved_attr
        saved_module._active_tab_bridges.clear()
        saved_module._active_tab_bridges.update(saved_registry)
        if reloaded is not None:
            reloaded._active_tab_bridges.clear()
