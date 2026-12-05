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

import json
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
    return f3.WorkerThread(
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
