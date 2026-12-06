"""Unit tests for stale worker-container cleanup in infra/container_manager.

Covers the module-level ``cleanup_stale_worker_containers`` helper and its
invocation from ``ContainerManager.start(worker_name=...)`` on the fresh-create
path: when a worker session crashed/hung without teardown, its leftover
containers (same owner identity, state created/exited/dead) must be removed
BEFORE a new container for the same owner is spawned.

No live Docker: docker SDK objects are faked with ``SimpleNamespace`` shaped
like ``docker.models.containers.Container`` (``id`` / ``name`` / ``labels`` /
``status`` / ``attrs`` plus ``remove(force=True)``).

NOTE: ``infra.container_manager`` is imported LAZILY (inside setUp / tests),
never at module import time — see tests/docker/test_container_lifecycle.py:
a top-level import triggers a circular-import cascade (agent.logging is left
mid-import while thoughtmachine.security runs its ``from agent.events
import global_event_bus, EventType, create_event``).
"""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from docker.types import Mount

_SRC_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)

_WORKER_LABEL = "thoughtmachine.worker"
_RESOURCE_LABEL = "thoughtmachine.resource"


def _fake_container(cid, status, labels=None, name=None):
    """SimpleNamespace shaped like a docker Container (unit-test friendly)."""
    container = SimpleNamespace(
        id=cid,
        name=name or cid,
        labels=labels or {},
        status=status,
    )
    container.remove = mock.Mock(return_value=None)
    return container


class _FakeDockerClient:
    """Minimal docker client: containers.list returns a fixed list, records kwargs."""

    def __init__(self, containers):
        self._containers = containers
        self.list_calls = []
        self.containers = SimpleNamespace(list=self._list)

    def _list(self, all=False, filters=None):
        self.list_calls.append({"all": all, "filters": filters})
        return self._containers


class StaleWorkerContainerCleanupTest(unittest.TestCase):
    def setUp(self):
        from infra import container_manager  # lazy (see module docstring)
        self.container_manager = container_manager
        self.cleanup = container_manager.cleanup_stale_worker_containers

    # ── standalone helper: cleanup_stale_worker_containers ─────────────────

    def test_removes_created_exited_dead_matching_owner(self):
        owner = "sess-1:w1"
        created = _fake_container("c1", "created", {_WORKER_LABEL: owner})
        exited = _fake_container("c2", "exited", {_WORKER_LABEL: owner})
        dead = _fake_container("c3", "dead", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([created, exited, dead])

        removed = self.cleanup(client, owner)

        self.assertEqual(removed, ["c1", "c2", "c3"])
        for container in (created, exited, dead):
            container.remove.assert_called_once_with(force=True)
        self.assertEqual(len(client.list_calls), 1)
        self.assertTrue(client.list_calls[0]["all"])
        self.assertEqual(client.list_calls[0]["filters"],
                         {"label": {_WORKER_LABEL: owner}})

    def test_skips_running_and_paused_matching_owner(self):
        owner = "sess-1:w1"
        running = _fake_container("run1", "running", {_WORKER_LABEL: owner})
        paused = _fake_container("pau1", "paused", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([running, paused])

        removed = self.cleanup(client, owner)

        self.assertEqual(removed, [])
        running.remove.assert_not_called()
        paused.remove.assert_not_called()

    def test_skips_resource_labeled_containers(self):
        owner = "sess-1:w1"
        resource = _fake_container("res1", "exited",
                                   {_WORKER_LABEL: owner, _RESOURCE_LABEL: "1"})
        client = _FakeDockerClient([resource])

        removed = self.cleanup(client, owner)

        self.assertEqual(removed, [])
        resource.remove.assert_not_called()

    def test_skips_other_owner_identity(self):
        container = _fake_container("o1", "exited", {_WORKER_LABEL: "other-sess:w9"})
        client = _FakeDockerClient([container])

        removed = self.cleanup(client, "sess-1:w1")

        self.assertEqual(removed, [])
        container.remove.assert_not_called()

    def test_skips_containers_without_labels(self):
        container = _fake_container("nol1", "exited", {})
        client = _FakeDockerClient([container])

        removed = self.cleanup(client, "sess-1:w1")

        self.assertEqual(removed, [])
        container.remove.assert_not_called()

    def test_returns_empty_list_when_no_matches(self):
        client = _FakeDockerClient([])

        removed = self.cleanup(client, "sess-1:w1")

        self.assertEqual(removed, [])
        self.assertEqual(len(client.list_calls), 1)
        self.assertTrue(client.list_calls[0]["all"])

    # ── invocation from the fresh-create path in start() ───────────────────

    # -- phase 2.1a: DETACHED workers are exempt from the sweep ---------------

    def test_detached_worker_containers_survive_sweep(self):
        owner = "sess-1:w1"
        exited = _fake_container("c1", "exited", {_WORKER_LABEL: owner})
        dead = _fake_container("c2", "dead", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([exited, dead])

        self.container_manager.register_detached_worker(owner)
        try:
            removed = self.cleanup(client, owner)
        finally:
            self.container_manager.unregister_detached_worker(owner)

        self.assertEqual(removed, [])
        exited.remove.assert_not_called()
        dead.remove.assert_not_called()
        self.assertEqual(client.list_calls, [])

    def test_explicit_detached_status_skips_without_registry(self):
        owner = "sess-1:w1"
        exited = _fake_container("c1", "exited", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([exited])

        removed = self.cleanup(client, owner, "detached")

        self.assertEqual(removed, [])
        exited.remove.assert_not_called()

    def test_stale_non_detached_worker_containers_still_reaped(self):
        owner = "sess-1:w2"
        exited = _fake_container("c1", "exited", {_WORKER_LABEL: owner})
        dead = _fake_container("c2", "dead", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([exited, dead])

        self.container_manager.unregister_detached_worker(owner)
        removed = self.cleanup(client, owner)

        self.assertEqual(removed, ["c1", "c2"])
        exited.remove.assert_called_once_with(force=True)
        dead.remove.assert_called_once_with(force=True)

    def test_stale_non_detached_worker_reaped_with_explicit_status(self):
        owner = "sess-1:w2"
        exited = _fake_container("c1", "exited", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([exited])

        removed = self.cleanup(client, owner, "failed")

        self.assertEqual(removed, ["c1"])
        exited.remove.assert_called_once_with(force=True)

    def test_unknown_detach_state_does_not_reap(self):
        owner = "sess-1:w1"
        exited = _fake_container("c1", "exited", {_WORKER_LABEL: owner})
        client = _FakeDockerClient([exited])

        with mock.patch.object(self.container_manager,
                               "_DETACHED_WORKER_IDENTITIES", None):
            removed = self.cleanup(client, owner)

        self.assertEqual(removed, [])
        exited.remove.assert_not_called()
        self.assertEqual(client.list_calls, [])

    def test_detached_registry_roundtrip(self):
        owner = "sess-1:w3"
        self.assertEqual(self.container_manager.is_worker_detached(owner), False)
        self.container_manager.register_detached_worker(owner)
        try:
            self.assertTrue(self.container_manager.is_worker_detached(owner))
        finally:
            self.container_manager.unregister_detached_worker(owner)
        self.assertEqual(self.container_manager.is_worker_detached(owner), False)

    def test_start_invokes_cleanup_before_fresh_worker_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self.container_manager.ContainerManager.__new__(
                self.container_manager.ContainerManager)
            manager.image = "agent-executor"
            manager.workspace_path = tmp
            manager.session_id = "sess-1"
            manager.session_permissions = {}
            manager._session_config = None
            manager.workspace_id = "ws1"
            manager.vault_root = tmp
            manager.workspace_config = {}
            manager.max_containers = 4
            manager.container_notes = {}
            manager._containers = {}
            manager.mem_limit = "512m"
            manager.cpu_quota = 50000

            events = []
            client = mock.Mock()
            created = SimpleNamespace(id="new1", reload=lambda: None)
            client.containers.run.side_effect = \
                lambda *args, **kw: (events.append("create"), created)[1]
            client.containers.list.return_value = []
            manager.client = client

            # Shadow methods whose real implementations need __init__-built
            # docker state (fresh create path only exercises these).
            manager.list_containers = lambda: []
            manager._get_max_containers = lambda: 4
            manager._compute_config = lambda *a, **k: ("none", "rw")
            manager._find_by_labels = lambda name: None
            manager._write_note = lambda *a, **k: None

            with mock.patch.object(
                    self.container_manager, "cleanup_stale_worker_containers",
                    side_effect=lambda *a, **k: events.append("cleanup")) as cleanup_mock, \
                    mock.patch.object(self.container_manager, "_audit"), \
                    mock.patch.object(self.container_manager, "log_container_event"), \
                    mock.patch.object(self.container_manager, "Mount",
                                      return_value=Mount(
                                          target="/workspace",
                                          source="/tmp/ws",
                                          type="bind")):
                result = manager.start(worker_name="sess-1:w1")

            cleanup_mock.assert_called_once_with(client, "sess-1:w1")
            self.assertEqual(events, ["cleanup", "create"])
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["id"], "new1")


class ContainerLimitCountsActiveOnlyTest(unittest.TestCase):
    """Regression: terminal containers must not occupy a limit slot.

    Bug: ``start()`` compared ``len(list_containers(all=True))`` against the
    limit, so a workspace holding only EXITED/DEAD/REMOVING containers refused
    every fresh create with "Workspace container limit (N) reached." Only
    non-terminal containers may count; terminal states free a slot.

    Fully mocked (``ContainerManager.__new__`` harness): no Docker daemon.
    """

    def setUp(self):
        from infra import container_manager  # lazy (see module docstring)
        self.container_manager = container_manager
        self.ContainerManager = container_manager.ContainerManager

    def _entry(self, cid, status, name=None, labels=None):
        """A list_containers() dict shaped like the real return value."""
        return {
            "container_id": cid,
            "name": name or f"ws-{cid}",
            "image": "agent-executor",
            "status": status,
            "uptime_seconds": 0,
            "workspace_id": "ws1",
            "note": "",
            "labels": labels or {},
        }

    def _make_manager(self, tmp, entries, limit):
        manager = self.ContainerManager.__new__(self.ContainerManager)
        manager.image = "agent-executor"
        manager.workspace_path = tmp
        manager.session_id = "sess-1"
        manager.session_permissions = {}
        manager._session_config = None
        manager.workspace_id = "ws1"
        manager.vault_root = tmp
        manager.workspace_config = {}
        manager.max_containers = limit
        manager.container_notes = {}
        manager._containers = {}
        manager.mem_limit = "512m"
        manager.cpu_quota = 50000

        client = mock.Mock()
        created = SimpleNamespace(id="new1", reload=lambda: None)
        client.containers.run.side_effect = lambda *args, **kw: created
        client.containers.list.return_value = []
        manager.client = client

        # Shadow methods whose real implementations need __init__-built state.
        # ``list(entries)`` copies the LIST but keeps the SAME dict objects, so
        # tests can mutate an entry's status to model a container transition.
        manager.list_containers = lambda: list(entries)
        manager._get_max_containers = lambda: limit
        manager._compute_config = lambda *a, **k: ("none", "rw")
        manager._find_by_labels = lambda name: None
        manager._write_note = lambda *a, **k: None
        return manager

    def _start(self, manager, worker_name=None):
        with mock.patch.object(self.container_manager,
                               "cleanup_stale_worker_containers",
                               return_value=[]), \
                mock.patch.object(self.container_manager, "_audit"), \
                mock.patch.object(self.container_manager, "log_container_event"), \
                mock.patch.object(self.container_manager, "Mount",
                                  return_value=Mount(
                                      target="/workspace",
                                      source="/tmp/ws",
                                      type="bind")):
            return manager.start(worker_name=worker_name)

    # ── helper unit tests ───────────────────────────────────────────────

    def test_counts_toward_limit_terminal_states_free_slot(self):
        manager = self.ContainerManager.__new__(self.ContainerManager)
        for status in ("exited", "dead", "removing", "EXITED", "Dead"):
            with self.subTest(status=status):
                self.assertFalse(
                    manager._counts_toward_limit(self._entry("c1", status)))

    def test_counts_toward_limit_active_states_occupy_slot(self):
        manager = self.ContainerManager.__new__(self.ContainerManager)
        for status in ("running", "created", "restarting", "paused",
                       "new-status"):
            with self.subTest(status=status):
                self.assertTrue(
                    manager._counts_toward_limit(self._entry("c1", status)))

    def test_counts_toward_limit_missing_status_is_fail_safe(self):
        manager = self.ContainerManager.__new__(self.ContainerManager)
        self.assertTrue(manager._counts_toward_limit({}))
        self.assertTrue(manager._counts_toward_limit(None))

    # ── (a) limit full of EXITED containers -> start() SUCCEEDS ─────────

    def test_limit_full_of_exited_containers_allows_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "exited"),
                       self._entry("c2", "exited")]
            manager = self._make_manager(tmp, entries, limit=2)
            result = self._start(manager)
            self.assertEqual(result.get("status"), "created", result)
            self.assertEqual(result.get("id"), "new1")

    # ── (b) limit full of RUNNING containers -> refused ──────────────

    def test_limit_full_of_running_containers_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running"),
                       self._entry("c2", "running")]
            manager = self._make_manager(tmp, entries, limit=2)
            result = self._start(manager)
            self.assertIn("error", result, result)
            self.assertIn("container limit reached (2/2", result["error"])
            self.assertIn("2/2 consuming container(s)", result["error"])

    # ── (b2) the leading phrase is frozen; the enumeration is appended ─────

    def test_start_at_limit_message_pins_the_leading_phrase(self):
        """limit=1 with ONE active container: the leading phrase and its A/L
        numbers are byte-identical to the pre-fix message, so every existing
        matcher keeps matching; the holder enumeration comes after it."""
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running")]
            manager = self._make_manager(tmp, entries, limit=1)
            result = self._start(manager)
            self.assertEqual(set(result), {"error"}, result)
            self.assertTrue(
                result["error"].startswith(
                    "Workspace container limit reached (1/1 consuming "
                    "container(s))"),
                result["error"],
            )

    # ── (f) the at-limit refusal NAMES its holders ─────────────────────────
    #
    # Bug: an operator told "remove an existing container" while no container
    # was named had to go hunting, and nothing said which containers can free
    # a slot. The refusal now enumerates the slot-consuming (persistent-class,
    # non-terminal) entries it is already holding -- no extra daemon call.

    def test_at_limit_refusal_names_every_active_holder(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running"),
                       self._entry("c2", "restarting"),
                       self._entry("c3", "created")]
            manager = self._make_manager(tmp, entries, limit=3)
            error = self._start(manager)["error"]
            self.assertIn("Workspace container limit reached (3/3 consuming "
                          "container(s))", error)
            for name, status in (("ws-c1", "running"),
                                 ("ws-c2", "restarting"),
                                 ("ws-c3", "created")):
                self.assertIn(f"{name} ({status})", error)

    def test_at_limit_refusal_does_not_name_a_terminal_container(self):
        """An EXITED container frees its slot, so naming it would send the
        operator to delete a container that is not the one holding a slot."""
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running"),
                       self._entry("c2", "running"),
                       self._entry("c3", "exited")]
            manager = self._make_manager(tmp, entries, limit=2)
            error = self._start(manager)["error"]
            self.assertIn("(2/2 consuming container(s))", error)
            self.assertIn("ws-c1 (running)", error)
            self.assertIn("ws-c2 (running)", error)
            self.assertNotIn("ws-c3", error)

    def test_at_limit_refusal_is_one_bounded_line(self):
        """Capped enumeration: at most ``_LIMIT_HOLDERS_CAP`` holders named,
        the rest summarised as ``+N more``, and the whole message stays a
        single line under ~400 characters however many holders there are."""
        from infra.container_manager import _LIMIT_HOLDERS_CAP
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry(f"c{i}", "running") for i in range(1, 21)]
            manager = self._make_manager(tmp, entries, limit=20)
            error = self._start(manager)["error"]
            self.assertNotIn("\n", error, error)
            self.assertLess(len(error), 400, f"{len(error)} chars: {error}")
            for i in range(1, _LIMIT_HOLDERS_CAP + 1):
                self.assertIn(f"ws-c{i} (running)", error)
            self.assertIn(f"+{20 - _LIMIT_HOLDERS_CAP} more", error)
            self.assertNotIn("ws-c20 ", error)
            # the remedy is narrowed to what can actually free a slot, and it
            # names the in-app routes rather than a tool name alone
            self.assertIn("stopping/removing a RUNNING holder above", error)
            self.assertIn("max_containers", error)
            self.assertIn("exited containers never consume a slot", error)
            self.assertIn("DELETE /api/workspace/{id}/containers/{name}", error)
            self.assertIn("POST /api/workspace/{id}/containers/{record_id}/action",
                          error)

    def test_the_routes_named_by_the_refusal_exist_in_the_backend(self):
        """The two routes quoted in the message must be the ones the backend
        actually serves (``workspace_container_delete`` and
        ``workspace_container_action``)."""
        server = os.path.join(_SRC_ROOT, "web_ui", "backend", "server.py")
        with open(server, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn(
            '@app.delete("/api/workspace/{workspace_id}/containers/'
            '{container_name}")', source)
        self.assertIn(
            '@app.post("/api/workspace/{workspace_id}/containers/'
            '{record_id}/action")', source)

    # ── (c) stop one of N running -> next start() SUCCEEDS ───────────────

    def test_start_succeeds_after_a_running_container_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = [self._entry("c1", "running"),
                     self._entry("c2", "running")]
            manager = self._make_manager(tmp, state, limit=2)
            self.assertIn("error", self._start(manager))

            # stop() leaves the container in a terminal state, which is what
            # list_containers() then reports for it.
            state[0]["status"] = "exited"
            result = self._start(manager)
            self.assertEqual(result.get("status"), "created", result)

    # ── (d) unknown/new status counts toward limit (fail-safe) ───────────

    def test_unknown_status_container_counts_toward_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running"),
                       self._entry("c2", "restarting")]
            manager = self._make_manager(tmp, entries, limit=2)
            result = self._start(manager)
            self.assertIn("error", result, result)
            self.assertIn("2/2 consuming container(s)", result["error"])

    def test_mixed_statuses_count_only_non_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [self._entry("c1", "running"),
                       self._entry("c2", "exited"),
                       self._entry("c3", "dead")]
            manager = self._make_manager(tmp, entries, limit=2)
            # 1 active < limit 2 -> create allowed despite 3 total entries.
            result = self._start(manager)
            self.assertEqual(result.get("status"), "created", result)

    # ── (e) only PERSISTENT-class containers consume the ceiling ─────────

    def test_counts_toward_limit_persistent_record_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            from thoughtmachine.container_record import (
                LIFECYCLE_PERSISTENT, OWNER_WORKSPACE, RECORD_LABEL_KEY,
                create_record,
            )
            rec = create_record("ws1", LIFECYCLE_PERSISTENT, OWNER_WORKSPACE,
                                vault_root=tmp)
            manager = self.ContainerManager.__new__(self.ContainerManager)
            manager.vault_root = tmp
            entry = self._entry("c1", "running",
                                labels={RECORD_LABEL_KEY: rec.id})
            self.assertTrue(manager._counts_toward_limit(entry))

    def test_counts_toward_limit_ephemeral_record_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            from thoughtmachine.container_record import (
                LIFECYCLE_EPHEMERAL, OWNER_WORKSPACE, RECORD_LABEL_KEY,
                create_record,
            )
            rec = create_record("ws1", LIFECYCLE_EPHEMERAL, OWNER_WORKSPACE,
                                vault_root=tmp)
            manager = self.ContainerManager.__new__(self.ContainerManager)
            manager.vault_root = tmp
            entry = self._entry("c1", "running",
                                labels={RECORD_LABEL_KEY: rec.id})
            self.assertFalse(manager._counts_toward_limit(entry))

    def test_counts_toward_limit_resource_label_excluded(self):
        manager = self.ContainerManager.__new__(self.ContainerManager)
        entry = self._entry("c1", "running",
                            labels={"thoughtmachine.resource": "git"})
        self.assertFalse(manager._counts_toward_limit(entry))

    def test_start_allows_when_only_non_persistent_consume_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            from thoughtmachine.container_record import (
                LIFECYCLE_EPHEMERAL, OWNER_WORKSPACE, RECORD_LABEL_KEY,
                create_record,
            )
            eph = create_record("ws1", LIFECYCLE_EPHEMERAL, OWNER_WORKSPACE,
                                vault_root=tmp)
            entries = [
                self._entry("c1", "running"),
                self._entry("c2", "running",
                            labels={RECORD_LABEL_KEY: eph.id}),
                self._entry("c3", "running",
                            labels={"thoughtmachine.resource": "1"}),
            ]
            manager = self._make_manager(tmp, entries, limit=2)
            # only c1 is persistent -> 1 < 2 -> create allowed.
            result = self._start(manager)
            self.assertEqual(result.get("status"), "created", result)


if __name__ == "__main__":
    unittest.main()
