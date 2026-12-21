"""
Tests for session permission coercion and file locking.

Covers:
- coerce_session_permissions() — valid, invalid, missing, non-dict inputs
- FileLock — acquire, release, timeout, context-manager, re-entrance
- Atomic save integration — lock acquired during save/load
"""
import os
import json
import time
import threading
import tempfile
import pytest
from pathlib import Path

from thoughtmachine.security import (
    coerce_session_permissions,
    PERMISSION_SCHEMA,
    SAFE_DEFAULTS,
)
from session.lock import FileLock, FileLockTimeoutError

# ── N+1 entry-policy literals ──────────────────────────────────────────────
#
# The coercion returns an ENTRY map: ``{resource: {entry: policy}}`` over the
# canonical 10-resource ENTRY vocabulary (design §4).  The maps below are
# spelled out LITERALLY -- they are the design, never a value derived from the
# function under test.

#: Every entry of every canonical resource denied (the fail-closed base).
_DENY_ALL_EFFECTIVE = {
    "ci": {"read": "deny"},
    "container": {"use": "deny"},
    "credential": {"use": "deny"},
    "ee_solver": {"use": "deny"},
    "filesystem": {"read": "deny", "write": "deny"},
    "git": {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "host_bash": {"use": "deny"},
    "mcp": {"connect": "deny", "call": "deny"},
    "network": {"use": "deny"},
    "visual": {"view": "deny"},
}


class TestCoerceSessionPermissions:
    """Tests for coerce_session_permissions()."""

    def test_valid_permissions_pass_through(self):
        """All valid values should pass through unchanged."""
        # The canonical permission schema has ten resources.  The legacy
        # ``system``/``execution`` categories and the split
        # ``git_read``/``git_write`` grains no longer exist as permission
        # resources, so keys absent from raw are filled with SAFE_DEFAULTS
        # and unknown legacy keys are dropped, never carried through.
        #
        # Coercion returns an ENTRY map (design §4): each resource maps to the
        # entries its legacy value GRANTS, and the resources the input never
        # named keep their safe-default entry map.
        raw = {
            "network": "write",
            "filesystem": "read",
            "container": True,
            "git": "read",
            "mcp": "connect",
            "host_bash": "ask",
        }
        result = coerce_session_permissions(raw)
        # Every legacy value migrates to the entry map it GRANTS and never
        # widens it: ``network write`` -> ``{use: allow}``, ``container True`` ->
        # ``{use: allow}``, ``mcp connect`` -> ``{connect: allow}`` with NO
        # ``call`` entry, ``host_bash ask`` -> ``{use: ask}`` (the prompt is the
        # POLICY, never an allow).  The resources the input never named keep
        # their safe-default entry map.
        expected = {
            "ci": {"read": "deny"},
            "container": {"use": "allow"},
            "credential": {"use": "deny"},
            "ee_solver": {"use": "deny"},
            "filesystem": {"read": "allow"},
            "git": {"read": "allow"},
            "host_bash": {"use": "ask"},
            "mcp": {"connect": "allow"},
            "network": {"use": "allow"},
            "visual": {"view": "deny"},
        }
        assert result == expected
        # The normalized result carries exactly the ten canonical schema keys
        # (never legacy sub-grains such as git_read/git_write):
        assert set(result.keys()) == set(PERMISSION_SCHEMA.keys())
        assert set(result.keys()) == set(SAFE_DEFAULTS.keys())

    def test_invalid_value_replaced_with_default(self):
        """An invalid value for a known key should be replaced by the safe default."""
        raw = {
            "network": "superadmin",   # invalid
            "filesystem": "full",       # not in VALID_PERMISSION_LEVELS
            "container": 42,            # not True/False
        }
        result = coerce_session_permissions(raw)
        assert result["network"] == SAFE_DEFAULTS["network"]  # "banned"
        assert result["filesystem"] == SAFE_DEFAULTS["filesystem"]  # "read"
        assert result["container"] == SAFE_DEFAULTS["container"]  # False

    def test_unknown_keys_are_omitted(self):
        """Keys not in PERMISSION_SCHEMA should be dropped."""
        raw = {
            "network": "write",
            "filesystem": "read",
            "invalid_extra": "something",
        }
        result = coerce_session_permissions(raw)
        assert "invalid_extra" not in result
        assert result["network"] == {"use": "allow"}

    def test_missing_key_gets_default(self):
        """A key that is in the schema but missing from raw should get the default."""
        raw = {"network": "write"}  # missing all others
        result = coerce_session_permissions(raw)
        for key, default in SAFE_DEFAULTS.items():
            if key != "network":
                assert result[key] == default, f"Expected {key}={default}, got {result[key]}"
        assert result["network"] == {"use": "allow"}

    def test_non_dict_input_returns_defaults(self):
        """If raw_perms is not a dict, return a copy of defaults."""
        for bad in (None, "string", 42, ["list"]):
            result = coerce_session_permissions(bad)
            assert result == SAFE_DEFAULTS, f"Expected defaults for {type(bad)}, got {result}"

    def test_empty_dict_returns_all_defaults(self):
        """An empty dict should produce a dict of all defaults."""
        result = coerce_session_permissions({})
        assert result == SAFE_DEFAULTS

    def test_custom_schema_and_defaults(self):
        """A caller-supplied schema/defaults cannot authorise a resource.

        N+1: the canonical ENTRY vocabulary is the ONLY authority.  A key
        outside it (here a custom ``level`` resource) is dropped from the
        grants -- it can never be coerced to an ``allow`` -- and every
        canonical resource comes back fully denied.
        """
        custom_schema = {"level": ("low", "high")}
        custom_defaults = {"level": "low"}
        result = coerce_session_permissions(
            {"level": "invalid"},
            schema=custom_schema,
            defaults=custom_defaults,
        )
        assert result.get("level", {}) == {}
        assert {k: v for k, v in result.items() if k in _DENY_ALL_EFFECTIVE} == (
            _DENY_ALL_EFFECTIVE
        )

        result = coerce_session_permissions(
            {"level": "high"},
            schema=custom_schema,
            defaults=custom_defaults,
        )
        assert result.get("level", {}) == {}
        assert {k: v for k, v in result.items() if k in _DENY_ALL_EFFECTIVE} == (
            _DENY_ALL_EFFECTIVE
        )

    def test_boolean_container_coercion(self):
        """container=True/False should pass through, invalid becomes default."""
        assert coerce_session_permissions({"container": True})["container"] == {
            "use": "allow"
        }
        assert coerce_session_permissions({"container": False})["container"] == {
            "use": "deny"
        }
        # "true" string is NOT a granting value — gets the safe default
        result = coerce_session_permissions({"container": "true"})
        assert result["container"] == {"use": "deny"}  # default

    def test_none_value_gets_default(self):
        """None for a schema key should be replaced by the default."""
        result = coerce_session_permissions({"network": None, "filesystem": None})
        assert result["network"] == SAFE_DEFAULTS["network"]
        assert result["filesystem"] == SAFE_DEFAULTS["filesystem"]


# ══════════════════════════════════════════════════════════════════════════════
# Tests: FileLock
# ══════════════════════════════════════════════════════════════════════════════

class TestFileLock:
    """Tests for FileLock context manager."""

    def test_acquire_and_release(self, tmp_path: Path):
        """Lock can be acquired and released."""
        target = tmp_path / "test.json"
        lock = FileLock(str(target))
        assert lock.is_locked is False
        lock.acquire()
        assert lock.is_locked is True
        lock.release()
        assert lock.is_locked is False
        # The lock file PERSISTS: it is the rendezvous point every acquirer must
        # open.  Unlinking it on release lets a waiter holding the OLD inode and
        # a caller that re-created the path both hold the lock at once (see
        # tests/test_filelock_mutual_exclusion.py).
        assert lock._lock_path.exists()

    def test_context_manager(self, tmp_path: Path):
        """FileLock works as a context manager."""
        target = tmp_path / "ctx.json"
        with FileLock(str(target)) as lock:
            assert lock.is_locked is True
        assert lock.is_locked is False

    def test_exclusive_locking(self, tmp_path: Path):
        """Two locks on the same path should be exclusive."""
        target = tmp_path / "exclusive.json"
        lock1 = FileLock(str(target), timeout=0.5)
        lock2 = FileLock(str(target), timeout=0.5)

        lock1.acquire()
        assert lock1.is_locked is True
        with pytest.raises(FileLockTimeoutError):
            lock2.acquire()
        lock1.release()
        # Now lock2 should succeed
        lock2.acquire()
        assert lock2.is_locked is True
        lock2.release()

    def test_timeout_raises(self, tmp_path: Path):
        """Acquiring a held lock beyond timeout raises FileLockTimeoutError."""
        target = tmp_path / "timeout.json"
        lock1 = FileLock(str(target), timeout=0.3)
        lock2 = FileLock(str(target), timeout=0.3)

        lock1.acquire()
        with pytest.raises(FileLockTimeoutError):
            lock2.acquire()
        lock1.release()

    def test_reentrant_acquire(self, tmp_path: Path):
        """Acquiring the same lock instance twice is a no-op (re-entrant)."""
        target = tmp_path / "reentrant.json"
        lock = FileLock(str(target), timeout=1.0)
        lock.acquire()
        lock.acquire()  # second acquire should be a no-op
        assert lock.is_locked is True
        lock.release()
        assert lock.is_locked is False

    def test_double_release_no_error(self, tmp_path: Path):
        """Releasing an already-released lock should not raise."""
        target = tmp_path / "double_release.json"
        lock = FileLock(str(target))
        lock.acquire()
        lock.release()
        lock.release()  # should be a no-op
        assert lock.is_locked is False

    def test_lock_file_left_in_place(self, tmp_path: Path):
        """The .lock file must SURVIVE release, on the same inode.

        Deleting it hands a waiter that already has the old inode open a lock on
        an orphaned inode while the next caller locks a freshly created one: two
        concurrent holders by construction.  Pin the persistence, not a cleanup.
        """
        target = tmp_path / "cleanup.json"
        lock_path = target.with_suffix(target.suffix + ".lock")
        lock = FileLock(str(target))
        lock.acquire()
        assert lock_path.exists()
        held_inode = lock_path.stat().st_ino
        lock.release()
        assert lock_path.exists(), "release() must not unlink the lock file"
        assert lock_path.stat().st_ino == held_inode, (
            "release() re-created the lock file instead of leaving the inode alone"
        )

    def test_concurrent_threads_exclusive(self, tmp_path: Path):
        """Two threads should not hold the same lock simultaneously."""
        target = tmp_path / "concurrent.json"
        results = []
        errors = []

        def worker(lock_obj):
            try:
                with lock_obj:
                    results.append(threading.current_thread().name)
                    time.sleep(0.05)  # hold lock briefly
            except Exception as e:
                errors.append(str(e))

        lock = FileLock(str(target), timeout=2.0)
        t1 = threading.Thread(target=worker, args=(lock,), name="t1")
        t2 = threading.Thread(target=worker, args=(lock,), name="t2")
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        # Both should have succeeded sequentially (no timeout)
        assert len(results) == 2, f"Expected 2 results, got {results}"
        assert len(errors) == 0, f"Unexpected errors: {errors}"

    def test_separate_lock_instances_exclusive(self, tmp_path: Path):
        """Two separate FileLock instances on the same path should block."""
        target = tmp_path / "separate.json"
        lock_a = FileLock(str(target), timeout=0.5)
        lock_b = FileLock(str(target), timeout=0.5)

        lock_a.acquire()
        with pytest.raises(FileLockTimeoutError):
            lock_b.acquire()
        lock_a.release()
        # Now lock_b can acquire
        lock_b.acquire()
        assert lock_b.is_locked is True
        lock_b.release()

    def test_custom_timeout(self):
        """A custom timeout is respected."""
        lock = FileLock("/nonexistent/forced_timeout.json", timeout=0.01)
        assert lock._timeout == 0.01
        # No real file needed — just check the attribute


# ══════════════════════════════════════════════════════════════════════════════
# Tests: Integration — atomic save with locking
# ══════════════════════════════════════════════════════════════════════════════

class TestAtomicSaveWithLock:
    """Verify that FileSystemSessionStore uses locking correctly."""

    def test_save_leaves_stable_lock_files(self, session_store, temp_session_dir):
        """After save_session() the .lock files stay — beside their live target.

        ``FileLock.release()`` must not unlink them (see
        tests/test_filelock_mutual_exclusion.py), so the invariant this test can
        hold is: every lock guards a file that is still there, and repeated
        saves reuse it instead of accumulating new ones.
        """
        from session.models import Session
        session = Session(
            session_id="lock-test-001",
            metadata={"name": "Lock Test Session"},
        )
        session_store.save_session(session)

        lock_files = sorted(Path(temp_session_dir).glob("*.lock"))
        assert lock_files, "save_session() persisted nothing to lock"
        for lock_file in lock_files:
            assert Path(str(lock_file)[: -len(".lock")]).exists(), (
                f"{lock_file.name} guards a file that no longer exists"
            )

        session_store.save_session(session)
        assert sorted(p.name for p in Path(temp_session_dir).glob("*.lock")) == [
            p.name for p in lock_files
        ], "a second save must reuse the same lock files, not pile up new ones"

    def test_load_with_locking(self, session_store, temp_session_dir):
        """Loading a saved session should not produce leftover lock files."""
        from session.models import Session
        session = Session(
            session_id="lock-test-002",
            metadata={"name": "Lock Test Load"},
        )
        session_store.save_session(session)
        loaded = session_store.load_session("lock-test-002")
        assert loaded is not None
        assert loaded.metadata.get("name") == "Lock Test Load"

        # Loading takes the lock too, but it must not unlink or duplicate it:
        # the same stable rendezvous points survive, each beside a live target.
        lock_files = sorted(Path(temp_session_dir).glob("*.lock"))
        assert lock_files, "load_session() should have used the persisted locks"
        for lock_file in lock_files:
            assert Path(str(lock_file)[: -len(".lock")]).exists(), (
                f"{lock_file.name} guards a file that no longer exists"
            )
