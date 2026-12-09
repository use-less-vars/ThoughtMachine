"""F2a: generation derivation must never EQUAL the journal record it adopts.

The measured wedge (wild pair): the ``generation`` sidecar held 7 while the
``inflight.json`` record it must adopt carried ``generation: 8``.  Derivation
read the sidecar only, so the successor was handed 8 -- exactly the record's
generation -- and the adoption fence (``record.generation < ours``) refused its
own predecessor's record forever.

The two properties under test:

1. DERIVATION considers BOTH axes -- the handed epoch, the sidecar and the
   journal record's own generation -- and never lands on or below the record.
2. SPAWN STAMPS the sidecar with what it derived, so the 7-vs-8 lag cannot be
   re-created by an incarnation that derives from the handed epoch alone.
"""

_WS = "ws-test"

import json
import os
import sys
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(_TESTS_DIR), str(_TESTS_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_worker_journal_silent_refusal as f3  # noqa: E402  (harness, reused verbatim)

from tools.workspace.inflight_journal import (  # noqa: E402
    journal_path,
    read_inflight_unfenced,
)
from tools.workspace.worker_registry import WorkerRegistry as _WorkerRegistry  # noqa: E402

WILD_SIDECAR = 7
WILD_RECORD_GENERATION = 8

# The record measured on disk, with ONLY the fence axis substituted: the
# session/worker/instance must name the directory under test, or the record is
# foreign and correctly ignored.
WILD_RECORD = {
    "schema": 1,
    "query_id": "11169954a05b47cd9293429e41af60b0",
    "query": "legacy wedged query",
    "status": "inflight",
    "attempts": 0,
    "requested_by": "send_query",
    "last_tool": {"name": "ContainerExecTool", "args_hash": "d1dec877"},
    "reason": None,
    "created_at": "2026-12-05T04:49:45.342831+00:00",
    "updated_at": "2026-12-05T04:49:52.926974+00:00",
    "generation": WILD_RECORD_GENERATION,
    "session_id": "sess-adoption",
    "worker_name": "test-worker-adoption",
    "instance_id": 1,
    "epoch": WILD_SIDECAR,
}


def _worker_dir(tmp_path):
    return _WorkerRegistry.worker_dir(
        Path(tmp_path), "sess-adoption", "test-worker-adoption", 1
    )


def _sidecar(worker_dir):
    return int((Path(worker_dir) / "generation").read_text(encoding="utf-8").strip())


def _plant_wild_pair(thread_dir):
    """Write the measured sidecar/record pair into ``thread_dir``."""
    thread_dir = Path(thread_dir)
    thread_dir.mkdir(parents=True, exist_ok=True)
    (thread_dir / "generation").write_text(f"{WILD_SIDECAR}\n", encoding="utf-8")
    journal_path(thread_dir).write_text(
        json.dumps(WILD_RECORD, indent=2) + "\n", encoding="utf-8"
    )


def _thread_with_epoch(tmp_path, epoch):
    """The ONLY place the f3 harness is not reused verbatim: it hands an epoch."""
    return f3.WorkerThread(workspace_id=_WS, 
        name="test-worker-adoption",
        definition={"name": "test-worker-adoption"},
        agent_config={},
        workspace_dir=Path(tmp_path),
        session_id="sess-adoption",
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
        epoch=epoch,
    )


def test_derivation_considers_the_journal_records_generation(tmp_path):
    """The record's own generation out-ranks a stale sidecar."""
    _plant_wild_pair(_worker_dir(tmp_path))

    thread = f3._unstarted_thread(tmp_path)

    assert thread._generation > WILD_RECORD_GENERATION, (
        f"derived generation {thread._generation} does not out-rank the journal "
        f"record it must adopt ({WILD_RECORD_GENERATION}) -- the adoption fence "
        f"refuses a record whose generation is not strictly lower"
    )


def test_spawn_stamps_the_sidecar_so_equality_cannot_recur(tmp_path):
    """Deriving from the handed epoch alone must not leave the sidecar behind."""
    worker_dir = _worker_dir(tmp_path)
    Path(worker_dir).mkdir(parents=True, exist_ok=True)
    (Path(worker_dir) / "generation").write_text(f"{WILD_SIDECAR}\n", encoding="utf-8")

    thread = _thread_with_epoch(tmp_path, WILD_SIDECAR)

    assert _sidecar(worker_dir) == thread._generation, (
        f"spawn derived generation {thread._generation} but left the sidecar at "
        f"{_sidecar(worker_dir)}; the next incarnation would derive from the "
        f"stale value and the lag re-opens"
    )


def test_the_wedged_directory_can_journal_again(tmp_path):
    """The successor can actually write a journal row -- no silent refusal."""
    _plant_wild_pair(_worker_dir(tmp_path))
    thread = f3._wire(f3._unstarted_thread(tmp_path))

    events = []
    thread._publish_event = lambda etype, data=None: events.append((etype, data))
    thread._current_query_id = "q-successor"
    thread._run_tool_loop(f3.NEW_QUERY)

    record = read_inflight_unfenced(_worker_dir(tmp_path))[0]
    # A turn that completes CLEARS its row, so the successor's own record is
    # legitimately gone by now. What must NOT be there is the PREDECESSOR's row
    # untouched at its own generation -- that is exactly what a refused write
    # leaves behind (the fenced writer declines and the old bytes survive).
    assert record is None or record.generation == thread._generation, (
        f"the journal still carries a row at generation {record.generation} "
        f"while the incarnation owns {thread._generation}: the successor's write "
        f"was refused and the predecessor's row survived; events={events}"
    )
    assert not (record is not None and record.generation == WILD_RECORD_GENERATION), (
        "the wedged predecessor row was never taken over"
    )
    degraded = [
        (etype, data)
        for etype, data in events
        if (isinstance(data, dict) and data.get("journal_degraded"))
        or "journal_degraded" in f"{etype} {data}"
    ]
    assert not degraded, f"journal degraded on a wedged dir that was adopted: {degraded}"


def test_clean_directory_still_derives_sidecar_plus_one(tmp_path):
    """Control: with no record in play, sidecar + 1 is still the answer."""
    worker_dir = _worker_dir(tmp_path)
    Path(worker_dir).mkdir(parents=True, exist_ok=True)
    (Path(worker_dir) / "generation").write_text("5\n", encoding="utf-8")

    thread = f3._unstarted_thread(tmp_path)

    assert thread._generation == 6, (
        f"clean directory derived {thread._generation}, expected sidecar(5) + 1"
    )
    assert _sidecar(worker_dir) == 6


def test_unwritable_sidecar_raises_a_named_refusal(tmp_path, monkeypatch):
    """A stamp that cannot write must REFUSE the spawn and NAME ITS LAYER.

    Fail-closed is only half the doctrine: an operator reading the traceback has
    to be able to attribute the refusal to a layer.  A raw ``OSError`` about a
    ``.generation_*.tmp`` file names plumbing, not the control that refused.
    """
    from tools.workspace import worker_thread as _wt

    worker_dir = _worker_dir(tmp_path)
    Path(worker_dir).mkdir(parents=True, exist_ok=True)
    (Path(worker_dir) / "generation").write_text(f"{WILD_SIDECAR}\n", encoding="utf-8")

    def _unwritable(gen_file, new_gen):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(
        _wt.WorkerThread, "_write_generation_exact", staticmethod(_unwritable)
    )

    with pytest.raises(Exception) as excinfo:
        _thread_with_epoch(tmp_path, WILD_SIDECAR)

    exc = excinfo.value
    refusal = getattr(_wt, "GenerationStampError", None)
    assert refusal is not None, (
        "the stamp refusal has no named type: the spawn fails with "
        f"{type(exc).__name__}: {exc}"
    )
    assert isinstance(exc, refusal), (
        f"the refusal is a bare {type(exc).__name__} ({exc}) -- it does not name "
        "the layer that refused"
    )
    message = str(exc)
    assert "test-worker-adoption" in message, f"message does not name the worker: {message}"
    sidecar = str(Path(worker_dir) / "generation")
    assert sidecar in message, f"message does not name the sidecar path: {message}"
    assert "generation sidecar" in message, f"message does not name the layer: {message}"
    assert "spawn" in message, f"message does not say the spawn refused: {message}"
    assert ".generation_" not in message and "No such file" not in message, (
        f"message describes temp-file plumbing rather than the refusal: {message}"
    )
    assert isinstance(exc.__cause__, OSError), (
        f"the underlying cause was not chained (__cause__={exc.__cause__!r})"
    )


def test_successful_stamp_is_unchanged(tmp_path):
    """CONTROL: naming the refusal must not touch the happy path."""
    worker_dir = _worker_dir(tmp_path)
    Path(worker_dir).mkdir(parents=True, exist_ok=True)
    (Path(worker_dir) / "generation").write_text(f"{WILD_SIDECAR}\n", encoding="utf-8")

    thread = _thread_with_epoch(tmp_path, WILD_SIDECAR)

    assert thread._generation == WILD_SIDECAR + 1
    assert _sidecar(worker_dir) == thread._generation


# ── F2a-c: the named refusal is an OSError, and the allocation path names
#    its own layer too (Engine ruling 69) ─────────────────────────────────────


def _fail_generation_replace(monkeypatch, exc_factory):
    """Make ``os.replace`` fail ONLY for the generation sidecar.

    Copied from ``tests/test_worker_generation_allocation.py`` rather than
    imported: that file is a published contract and must stay byte-identical,
    so nothing here touches it. Every other atomic write (context.json /
    status.json use the same ``os.replace`` in this module) keeps working, so
    the failure below is the intended one.
    """
    from tools.workspace import worker_thread as _wt

    real_replace = os.replace

    def failing_replace(src, dst, *args, **kwargs):
        if os.path.basename(str(dst)) == "generation":
            raise exc_factory()
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(_wt.os, "replace", failing_replace)


def test_stamp_error_is_an_oserror(tmp_path, monkeypatch):
    """The named refusal must still SATISFY the published ``OSError`` contract.

    ``tests/test_worker_generation_allocation.py`` pins ``pytest.raises(OSError)``
    on this path, and that contract PREDATES F2a. Naming the refusal therefore
    has to be a SUBCLASS, not a replacement: a caller written against the old
    contract keeps catching it, and that is exactly how the contract is honoured
    without leaving the allocation path unnamed.
    """
    from tools.workspace import worker_thread as _wt

    assert issubclass(_wt.GenerationStampError, OSError), (
        "GenerationStampError must subclass OSError: the allocation path's "
        "published contract is pytest.raises(OSError), so a RuntimeError base "
        "forces the choice between naming the refusal and keeping the contract"
    )

    worker_dir = _worker_dir(tmp_path)
    Path(worker_dir).mkdir(parents=True, exist_ok=True)
    (Path(worker_dir) / "generation").write_text(f"{WILD_SIDECAR}\n", encoding="utf-8")

    def _unwritable(gen_file, new_gen):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(
        _wt.WorkerThread, "_write_generation_exact", staticmethod(_unwritable)
    )

    with pytest.raises(_wt.GenerationStampError) as excinfo:
        _thread_with_epoch(tmp_path, WILD_SIDECAR)

    assert isinstance(excinfo.value, OSError), (
        f"{type(excinfo.value).__name__} named the layer but broke the OSError "
        "contract the allocation path publishes"
    )
    assert isinstance(excinfo.value.__cause__, OSError), (
        f"the underlying cause was not chained (__cause__={excinfo.value.__cause__!r})"
    )


def test_allocation_path_names_its_layer(tmp_path, monkeypatch):
    """The ``epoch is None`` derivation names ITS layer, not the stamp's.

    This is the test the ruling exists for: because the refusal subclasses
    ``OSError``, the allocation path can be wrapped too, so the asymmetry
    F2a-b shipped -- stamp named, allocation left raw -- is no longer necessary.
    """
    from tools.workspace import worker_thread as _wt

    _fail_generation_replace(
        monkeypatch, lambda: OSError(28, "No space left on device")
    )

    with pytest.raises(_wt.GenerationStampError) as excinfo:
        _thread_with_epoch(tmp_path, None)  # epoch is None -> allocation path

    exc = excinfo.value
    message = str(exc)
    assert isinstance(exc, OSError), (
        f"the allocation refusal is a {type(exc).__name__}, which is not the "
        "OSError the published contract expects"
    )
    assert "test-worker-adoption" in message, (
        f"message does not name the worker: {message}"
    )
    sidecar = str(Path(_worker_dir(tmp_path)) / "generation")
    assert sidecar in message, f"message does not name the sidecar path: {message}"
    assert "generation allocation" in message, (
        f"message does not name the ALLOCATION layer (it names the stamp's): {message}"
    )
    assert "spawn derivation" in message, (
        f"message does not say which derivation refused: {message}"
    )
    assert isinstance(exc.__cause__, OSError), (
        f"the underlying cause was not chained (__cause__={exc.__cause__!r})"
    )


def test_reset_names_its_own_derivation(tmp_path, monkeypatch):
    """CONTROL: a refused ``reset()`` says "reset", not "spawn".

    ``_allocate_generation`` has two callers (``__init__`` and ``reset()``); an
    operator triaging a refused reset must not be told the spawn refused.
    """
    from tools.workspace import worker_thread as _wt

    thread = f3._unstarted_thread(tmp_path)
    persisted = thread._generation
    assert persisted >= 1

    _fail_generation_replace(
        monkeypatch, lambda: OSError(28, "No space left on device")
    )

    with pytest.raises(_wt.GenerationStampError) as excinfo:
        thread.reset()

    message = str(excinfo.value)
    assert "generation allocation" in message, (
        f"message does not name the allocation layer: {message}"
    )
    assert "reset derivation" in message, (
        f"a refused reset reported the spawn derivation: {message}"
    )
    assert "spawn derivation" not in message, (
        f"a refused reset blamed the spawn: {message}"
    )
    assert thread._generation == persisted, (
        "the failed reset still moved the epoch on the thread"
    )



# ── F2a-d: ONE template, THREE layers -- a message must name its OWN layer ────


def test_every_layer_message_is_self_consistent():
    """A layer's message must DESCRIBE that layer, not just label it.

    ``layer`` is a kwarg, but the sentence around it is one template shared by
    all three raise sites (``_stamp_generation``, and ``_allocate_generation``
    from ``__init__`` and from ``reset()``).  A template written from the
    stamp's point of view therefore reads "cannot stamp the generation sidecar
    ... (layer: generation allocation, spawn derivation)": the right layer
    named inside the wrong sentence, which sends the operator to the wrong
    control just as surely as a wrong layer would.

    Constructed DIRECTLY, with no filesystem in play: the template is the thing
    under test, so a case here cannot pass or fail for any other reason.
    """
    from tools.workspace import worker_thread as _wt

    cause = OSError(28, "No space left on device")
    sidecar = Path("/tmp/f2ad-does-not-matter") / "generation"

    # (layer, the words THIS layer owns, words belonging to ANOTHER layer)
    cases = [
        ("generation sidecar, spawn derivation",
         ("generation sidecar", "spawn"), ()),
        ("generation allocation, spawn derivation",
         ("generation allocation", "spawn"), ("sidecar",)),
        ("generation allocation, reset derivation",
         ("generation allocation", "reset"), ("sidecar", "spawn")),
    ]

    failures = []
    for layer, owned, foreign in cases:
        message = str(
            _wt.GenerationStampError(
                "test-worker-adoption", sidecar, cause, layer=layer
            )
        )
        if "test-worker-adoption" not in message:
            failures.append(f"{layer}: message does not name the worker: {message}")
        if str(sidecar) not in message:
            failures.append(f"{layer}: message does not name the path: {message}")
        if f"(layer: {layer})" not in message:
            failures.append(f"{layer}: message does not carry its layer: {message}")
        for word in owned:
            if word not in message:
                failures.append(f"{layer}: message does not say {word!r}: {message}")
        for word in foreign:
            if word in message:
                failures.append(
                    f"{layer}: message says {word!r}, which belongs to another "
                    f"layer -- the template is written from that layer's point "
                    f"of view, not this one: {message}"
                )
    assert not failures, "\n".join(["", *failures])

