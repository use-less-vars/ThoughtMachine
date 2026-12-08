"""
tab_registry.py -- the process-wide registry of live tab bridges.

Why this module exists SEPARATELY from ``web_ui.backend.event_forwarder``
────────────────────────────────────────────────────────────────────────────
The registry used to be a module-level ``set`` inside
``web_ui.backend.event_forwarder``.  That location made its identity a
function of *which module object* a caller happened to bind, because
``tests/integration/harness.py`` purges every ``web_ui.backend`` module::

    _PURGE_PREFIXES = ("web_ui.backend", "agent.config.provider_profile",
                       "thoughtmachine.bootstrap", "session")

``SysModulesSnapshot.purge()`` drops those names from ``sys.modules`` and the
next import builds FRESH module objects, so a reloaded ``event_forwarder``
gets a brand-new, empty ``_active_tab_bridges``.  Bridges registered through
one module object then live in a set that a publisher bound to another module
object never reads -- the broadcast reaches zero tabs while the HTTP write
still returns 200.  The symptom is a silent one: a tab stops updating.

The previous mitigation was for the publisher to re-resolve the registry at
call time via ``importlib.import_module(__name__)``.  That swapped the bug for
a subtler one: it made the registry a *different object* to test code (which
patches the module object bound at collection time) than to production (which
follows ``sys.modules``).  Any test that patched the registry the obvious way
found its patch invisible, and the broadcast reached the empty set.

Why a module OUTSIDE the purge prefixes
───────────────────────────────────────
The durable property we need is that the registry has exactly ONE identity for
the life of the process, no matter how many times a module is reloaded.
Storing it on the ``EventForwarder`` class does NOT give that: the class is
defined in the purged module, so a reload re-creates the class too, and its
"class attribute" registry is a fresh set again -- the same trap one level up.

So the set is owned here, in a module that no purge prefix matches
(``"web_ui.tab_registry".startswith("web_ui.backend")`` is false), and is
imported ONCE.  Reloading ``event_forwarder`` rebinds the module-level name
``_active_tab_bridges`` to this same object, so:

* every writer (``bridge`` register/unregister) and every reader
  (``broadcast_rename`` / ``broadcast_logging_config`` /
  ``broadcast_permissions_changed`` / ``control_event_sink``) shares one set,
  across reloads;
* a test that mutates the registry -- the pattern every fixture in this repo
  already uses -- is always reaching the set production will read;
* a purge can no longer desynchronise anything, because there is nothing left
  to desynchronise.

This module holds data only.  Routing logic stays in ``event_forwarder``.
"""

from __future__ import annotations

#: Live tab bridges, shared by every module object for the process lifetime.
#: A plain ``set`` of bridge objects: ``.add()`` / ``.discard()`` / ``.clear()``
#: keep working, and nothing here inspects the bridges.
ACTIVE_TAB_BRIDGES: set = set()
