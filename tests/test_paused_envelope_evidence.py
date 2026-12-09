"""A paused query envelope must say WHAT GOT DONE, not just that it stopped.

``Worker._action_query``'s ``except worker_query_paused_type()`` handler
abandons an in-flight query when a pause lands (§4.3): nothing is reported as
the answer, and the worker is left parked rather than killed.  That is the
right verdict -- but "no answer" is not the same as "nothing happened".  The
worker may have run eleven tool calls before the pause reached it, and a caller
looking at a bare ``status: "paused"`` has no way to tell that from a worker
that was parked before its first thought.

So the envelope carries a ``partial`` block BESIDE ``status``: evidence, not
an answer.

Three properties this file exists to pin, in order of how easy they are to get
wrong:

* ``partial`` is a SIBLING of ``status`` -- never nested inside anything
  answer-shaped, because a key underneath a reply is read as a reply;
* every field in it has a SOURCE (``tool_calls`` off the thread's own counter,
  ``last_tool`` off the fenced in-flight journal record, name only -- the
  ``args_hash`` is idempotency bookkeeping and has no business in an envelope a
  human reads);
* and the one field that has NO source is ABSENT, not faked: there is no
  files-touched tracker in this runtime, so the key is missing rather than an
  empty list that would read as "touched no files".

Docker-free: the query never leaves this process (``send_query`` is replaced by
a raise), and the journal is a real file under pytest's ``tmp_path``.
"""

_WS = "ws-test"

import json
import threading
from types import SimpleNamespace

import pytest

from tools import cancellation
from tools.workspace import worker as worker_module
from tools.workspace import worker_thread as worker_thread_module
from tools.workspace.inflight_journal import InflightRecord, write_inflight
from tools.workspace.worker import Worker, WorkerThread

_SESSION = "sess-paused-evidence"
_WORKER = "w-paused-evidence"


class _Paused(Exception):
    """Stand-in for ``WorkerQueryPaused``.

    The real class lives in ``tools.workspace.worker_runtime_process``; patching
    the module-level type LOOKUP (``worker_query_paused_type``) is what lets the
    handler under test match it without dragging the runtime into the test.
    """


class _FakeContext:
    """Minimal WorkerContext stand-in: ``run()`` reads ``user_history``,
    calls ``compact_after_summary()`` and ``estimated_context_tokens()``."""

    def __init__(self):
        self.user_history = [{"role": "system", "content": "test worker"}]

    def compact_after_summary(self):
        pass

    def estimated_context_tokens(self):
        return 10

    def to_persistable_dict(self):
        return {"user_history": self.user_history}


def _spawn_worker(tmp_path, monkeypatch, name=_WORKER):
    monkeypatch.setattr(WorkerThread, "_load_context", lambda self: _FakeContext())
    monkeypatch.setattr(WorkerThread, "_save_context", lambda self: None)
    monkeypatch.setattr(WorkerThread, "_heartbeat_tick", lambda self: None)
    thread = WorkerThread(workspace_id=_WS, 
        name=name,
        definition={"name": name, "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=tmp_path,
        session_id=_SESSION,
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )
    with worker_module._registry_lock:
        worker_module._worker_registry[(_SESSION, name, 1, _WS)] = thread
    thread.start()
    assert _wait_until(lambda: thread.status == "ready"), (
        f"worker {name!r} did not reach ready "
        f"(status={thread.status}, error={thread.error})"
    )
    return thread


def _wait_until(predicate, timeout=10.0, interval=0.05):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@pytest.fixture(autouse=True)
def _registry_teardown():
    """``run()`` does not unregister the thread: pop what this module added,
    then kill() (NOT ``stop()``, which only parks) and join the stragglers."""
    with worker_module._registry_lock:
        preexisting = set(worker_module._worker_registry.keys())
    yield
    with worker_module._registry_lock:
        added = [
            k for k in worker_module._worker_registry.keys() if k not in preexisting
        ]
        threads = [worker_module._worker_registry.pop(k, None) for k in added]
    for t in [t for t in threads if t is not None]:
        try:
            t.kill()
        except Exception:
            pass
        t.join(timeout=10.0)


@pytest.fixture(autouse=True)
def _patch_paused_type(monkeypatch):
    monkeypatch.setattr(
        worker_thread_module, "worker_query_paused_type", lambda: _Paused
    )


def _raise_paused(query, timeout=300.0):
    raise _Paused(f"a pause abandoned the query for '{_WORKER}'")


def _paused_envelope(thread, monkeypatch):
    """Drive one query into the pause verdict and return the envelope."""
    thread.send_query = _raise_paused
    tool = Worker(
        action="query", worker_name=_WORKER, worker_query="hi", session_id=_SESSION
    )
    tool._wait_for_worker_exit = lambda t: True
    envelope = tool._action_query([])
    assert isinstance(envelope, dict), envelope
    assert envelope.get("status") == "paused", envelope
    return envelope


def test_partial_is_a_sibling_of_status_and_never_nested_in_an_answer(
    tmp_path, monkeypatch
):
    """``partial`` sits beside ``status``, and no answer reaches the caller."""
    thread = _spawn_worker(tmp_path, monkeypatch)
    thread._tool_call_count = 4

    envelope = _paused_envelope(thread, monkeypatch)

    assert "partial" in envelope, (
        "the paused envelope must report what got done; a bare "
        f"'status: paused' cannot be told apart from an untouched worker: {envelope}"
    )
    # Beside, never inside: the envelope is FLAT, so nothing answer-shaped can
    # be reading this as a reply.
    assert isinstance(envelope["partial"], dict), envelope["partial"]
    assert "response" not in envelope, envelope
    for key, value in envelope.items():
        if key == "partial":
            continue
        assert not (isinstance(value, dict) and "tool_calls" in value), (
            f"partial evidence leaked into {key!r}: {value}"
        )


def test_partial_reports_the_thread_tool_call_count_as_an_int(tmp_path, monkeypatch):
    """``tool_calls`` is the thread's own counter, and it is an int."""
    thread = _spawn_worker(tmp_path, monkeypatch)
    thread._tool_call_count = 11

    envelope = _paused_envelope(thread, monkeypatch)

    partial = envelope["partial"]
    assert type(partial.get("tool_calls")) is int, partial
    assert partial["tool_calls"] == 11, partial


def test_partial_reports_zero_calls_honestly_when_none_ran(tmp_path, monkeypatch):
    """A worker paused before its first tool call reports 0 -- not "unknown"."""
    thread = _spawn_worker(tmp_path, monkeypatch)
    assert thread._tool_call_count == 0

    envelope = _paused_envelope(thread, monkeypatch)

    assert envelope["partial"]["tool_calls"] == 0, envelope["partial"]


def test_partial_last_tool_names_the_tool_without_its_args_hash(
    tmp_path, monkeypatch
):
    """``last_tool`` is the journal's tool NAME; the args hash is not published."""
    thread = _spawn_worker(tmp_path, monkeypatch)
    now = "2026-01-01T00:00:00+00:00"
    record = InflightRecord(
        query_id="q-1",
        query="hi",
        status="inflight",
        attempts=0,
        requested_by="test",
        created_at=now,
        updated_at=now,
        last_tool={"name": "bash", "args_hash": "deadbeefcafe"},
    )
    assert write_inflight(thread._worker_dir, record, thread._fence()) is None

    envelope = _paused_envelope(thread, monkeypatch)

    partial = envelope["partial"]
    assert partial.get("last_tool") == "bash", partial
    # The hash is idempotency bookkeeping for the journal, not evidence for the
    # caller: it must not surface anywhere in the envelope.
    assert "deadbeefcafe" not in json.dumps(envelope), envelope


def test_partial_last_tool_is_none_when_the_journal_says_nothing(
    tmp_path, monkeypatch
):
    """No journalled tool -> ``None``, never an invented name."""
    thread = _spawn_worker(tmp_path, monkeypatch)

    envelope = _paused_envelope(thread, monkeypatch)

    partial = envelope["partial"]
    assert "last_tool" in partial, partial
    assert partial["last_tool"] is None, partial


def test_partial_never_claims_files_touched(tmp_path, monkeypatch):
    """No files-touched source exists, so the key is ABSENT -- not ``[]``.

    An empty list is a CLAIM ("touched no files"); a missing key is the truth
    ("this runtime does not track that").
    """
    thread = _spawn_worker(tmp_path, monkeypatch)
    thread._tool_call_count = 2

    envelope = _paused_envelope(thread, monkeypatch)

    assert "files_touched" not in envelope["partial"], envelope["partial"]
    assert "files_touched" not in envelope, envelope


def test_partial_carries_the_exec_kill_receipt_only_when_one_exists(
    tmp_path, monkeypatch
):
    """The exec kill receipt rides in ``partial`` -- BOTH directions.

    A pause that interrupted a container exec must be able to say what the kill
    actually proved, and a pause that interrupted nothing must say NOTHING: the
    key is absent, never ``null``/``{}`` (which would read as "a kill was tried
    and here is the result").  The receipt is published by the exec interrupt on
    the worker's own thread (tools run inline) and taken -- read ONCE -- by this
    block, so one kill can never be reported by two envelopes.
    """
    thread = _spawn_worker(tmp_path, monkeypatch)
    receipt = {
        "killed": True,
        "method": "pidfile+tree",
        "pid": 4242,
        "signalled": [4242],
        "final_state": "Z",
        "survivors": [],
        "reaped": False,
    }

    # STORY 1: nothing was interrupted -> the key is ABSENT.
    envelope = _paused_envelope(thread, monkeypatch)
    assert "partial" in envelope, envelope
    assert "kill" not in envelope["partial"], envelope["partial"]
    assert "kill" not in envelope, envelope

    # STORY 2: the exec path published a receipt on this thread -> the helper
    # reports it, and only ONCE (the take removes it).
    cancellation.publish_exec_interrupt(
        receipt, reason="paused", container_id="c1", command="sleep 30"
    )
    evidence = worker_thread_module._partial_evidence(
        SimpleNamespace(ident=threading.get_ident())
    )
    assert evidence.get("kill") == receipt, evidence
    assert "kill" not in worker_thread_module._partial_evidence(
        SimpleNamespace(ident=threading.get_ident())
    ), "a receipt must not be reported twice"

    # ...and the ENVELOPE reads that same slot for the worker's own thread,
    # which is where the pause path publishes it (tools run inline).
    monkeypatch.setitem(
        cancellation._exec_interrupts,
        thread.ident,
        {
            "receipt": receipt,
            "reason": "paused",
            "container_id": "c1",
            "command": "sleep 30",
        },
    )
    envelope = _paused_envelope(thread, monkeypatch)
    assert envelope["partial"].get("kill") == receipt, envelope["partial"]

    # STORY 3: a CANCEL's receipt is not this envelope's evidence.
    monkeypatch.setitem(
        cancellation._exec_interrupts,
        thread.ident,
        {
            "receipt": receipt,
            "reason": "stopped_by_operator",
            "container_id": "c1",
            "command": "sleep 30",
        },
    )
    envelope = _paused_envelope(thread, monkeypatch)
    assert "kill" not in envelope["partial"], envelope["partial"]


def test_partial_survives_a_thread_without_a_journal(tmp_path, monkeypatch):
    """The helper must never raise: a duck-typed thread yields no last_tool."""
    thread = _spawn_worker(tmp_path, monkeypatch)
    thread._tool_call_count = 3

    class _NoJournal:
        _tool_call_count = 5

    envelope = _paused_envelope(thread, monkeypatch)
    assert envelope["partial"]["tool_calls"] == 3

    # Directly: the helper degrades instead of raising for a thread that has no
    # worker directory or fence.
    evidence = worker_thread_module._partial_evidence(_NoJournal())
    assert evidence["tool_calls"] == 5, evidence
    assert evidence["last_tool"] is None, evidence
    assert "files_touched" not in evidence, evidence
