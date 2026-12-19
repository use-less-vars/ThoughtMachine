"""A paused agent STOPS READING a Docker build stream (it cannot kill the build).

The build chain (``ContainerBuildTool`` -> ``ContainerManager.build_image`` ->
``_run_image_build`` -> ``for chunk in client.api.build(...)``) used to be
uninterruptible: a paused session kept pulling the daemon's log stream to
completion, so the agent's pause did nothing visible for the whole build.

What is asserted here is the HONEST boundary of what a pause can do for a
build: the client stops reading, the loop returns a partial log tail and a
reason, and the note says out loud that the daemon was never told to stop and
may still be building (there is no kill handle for a build in flight).

Nothing here touches the exec kill path, and no existing expectation is flipped:
``_run_image_build`` still returns a 2-tuple on the normal path, and
``build_image`` is still called by the tool as ``(tag=..., nocache=...)``.
"""

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from infra.container_manager import ContainerManager, ImageNotFound
from infra.containers import executor as executor_mod
from tools import cancellation
from tools.container_control import ContainerBuildTool

# Number of log lines folded BEFORE the interrupt fires in the cadence test.
_K = 2


# ---------------------------------------------------------------------------
# Fake docker client / build stream
# ---------------------------------------------------------------------------


class _FakeStream:
    """Iterator over build chunks that COUNTS pulls and records ``close()``."""

    def __init__(self, chunks, on_pull=None):
        self._chunks = list(chunks)
        self.pulled = 0
        self.closed = False
        self._on_pull = on_pull

    def __iter__(self):
        return self

    def __next__(self):
        if self._on_pull is not None:
            self._on_pull(self.pulled)
        if self.pulled >= len(self._chunks):
            raise StopIteration
        chunk = self._chunks[self.pulled]
        self.pulled += 1
        return chunk

    def close(self):
        self.closed = True


class _FakeApi:
    def __init__(self, stream):
        self._stream = stream
        self.build_kwargs = None

    def build(self, **kwargs):
        self.build_kwargs = kwargs
        return self._stream


class _FakeImages:
    def get(self, tag):
        raise ImageNotFound("absent")


class _FakeClient:
    """Minimal docker client: only what the build path touches."""

    def __init__(self, stream):
        self.api = _FakeApi(stream)
        self.images = _FakeImages()


def _stream_chunks(n_lines):
    """``n_lines`` stream chunks followed by the daemon's image-ID chunk."""
    chunks = [{"stream": f"Step {i}\n"} for i in range(n_lines)]
    chunks.append({"aux": {"ID": "sha256:abc"}})
    return chunks


def _stream_lines(n_lines):
    return [f"Step {i}" for i in range(n_lines)]


# ---------------------------------------------------------------------------
# _run_image_build: interruption cadence / unpacking / tail bound / note
# ---------------------------------------------------------------------------


def test_predicate_is_consulted_once_per_pulled_chunk_before_folding():
    """One check per chunk, BEFORE the chunk is folded -> no torn line."""
    chunks = _stream_chunks(6)
    stream = _FakeStream(chunks)
    client = _FakeClient(stream)
    seen = []

    def _predicate():
        # State AT consultation time: how many chunks the stream has yielded.
        seen.append(stream.pulled)
        return "paused" if stream.pulled >= _K + 1 else None

    outcome = executor_mod._run_image_build(
        client, "/tmp/build", "Dockerfile", "tag", should_interrupt=_predicate
    )

    # Consulted exactly once per pulled chunk, in pull order.
    assert seen == list(range(1, _K + 2))
    # The (K+1)-th chunk was pulled when the interrupt fired...
    assert stream.pulled == _K + 1
    # ...but NOT folded: exactly the first K lines made it into the log.
    assert outcome[1] == _stream_lines(6)[:_K]
    # The loop stopped instead of draining the stream.
    assert stream.pulled < len(chunks)
    assert stream.closed is True
    assert outcome.interrupted_reason == "paused"
    assert outcome[0] is None  # nothing was built


def test_normal_path_is_still_a_plain_two_tuple():
    """No predicate -> byte-for-byte the old behaviour (2-tuple unpack)."""
    stream = _FakeStream(_stream_chunks(4))
    image_id, log_lines = executor_mod._run_image_build(
        _FakeClient(stream), "/tmp/build", "Dockerfile", "tag"
    )

    assert image_id == "sha256:abc"
    assert log_lines == _stream_lines(4)
    assert stream.closed is False


def test_predicate_that_never_fires_is_still_a_plain_two_tuple():
    stream = _FakeStream(_stream_chunks(3))
    outcome = executor_mod._run_image_build(
        _FakeClient(stream), "/tmp/build", "Dockerfile", "tag",
        should_interrupt=lambda: None,
    )

    image_id, log_lines = outcome  # 2-tuple unpack keeps working
    assert image_id == "sha256:abc"
    assert log_lines == _stream_lines(3)
    assert getattr(outcome, "interrupted_reason", None) is None


def test_interrupted_tail_is_bounded_to_the_last_50_lines():
    """The partial log is a bounded TAIL, same 50-line convention as errors."""
    stream = _FakeStream(_stream_chunks(60))
    outcome = executor_mod._run_image_build(
        _FakeClient(stream), "/tmp/build", "Dockerfile", "tag",
        should_interrupt=lambda: "paused" if stream.pulled >= 58 else None,
    )

    tail = outcome[1]
    assert stream.pulled == 58
    assert len(tail) == 50
    assert tail[0] == "Step 7"
    assert tail[-1] == "Step 56"


def test_interrupted_note_admits_the_daemon_was_not_stopped():
    note = executor_mod.BUILD_INTERRUPTED_NOTE
    assert "may still be building" in note
    assert "was NOT told to stop" in note
    assert "no kill handle for a build in flight" in note


# ---------------------------------------------------------------------------
# ContainerManager.build_image: the interrupted payload
# ---------------------------------------------------------------------------


class _Computed(tuple):
    """Minimal stand-in for the resolved config (``(net, ws)`` + ``.effective``)."""

    def __new__(cls, network_mode, workspace_mode, effective=None):
        obj = super().__new__(cls, (network_mode, workspace_mode))
        obj.effective = effective if effective is not None else {"container": True}
        return obj


def _manager(tmp_path, client, workspace_id="ws-1"):
    """A hermetic manager whose vault workspace holds Dockerfile + requirements."""
    vault_root = tmp_path / "vault"
    vault_ws = vault_root / "workspaces" / workspace_id
    vault_ws.mkdir(parents=True)
    (vault_ws / "Dockerfile").write_text("FROM python:3.12-slim\n")
    (vault_ws / "requirements.txt").write_text("vault-pin==1.0\n")

    ws = tmp_path / "ws"
    ws.mkdir()

    manager = ContainerManager.__new__(ContainerManager)  # skip docker.from_env()
    manager.client = client
    manager.workspace_path = str(ws)
    manager.vault_root = str(vault_root)
    manager.workspace_id = workspace_id
    manager.session_id = "sess-1"
    manager.session_permissions = {"container": True}
    manager._compute_config = lambda *a, **k: _Computed("none", "ro")
    return manager


def _real_build_dex():
    """Docker-executor double that runs the REAL build-stream handler."""
    dex = MagicMock()
    dex._compute_image_tag.side_effect = lambda ws: "agent-executor-test"
    dex._resolve_container_config_via_gate.return_value = ("none", "ro")
    dex.compute_executor_build_hash = executor_mod.compute_executor_build_hash
    dex.EXECUTOR_BUILD_HASH_LABEL = executor_mod.EXECUTOR_BUILD_HASH_LABEL
    dex._run_image_build = executor_mod._run_image_build
    return dex


def _interrupted_build(tmp_path):
    stream = _FakeStream(_stream_chunks(6))
    manager = _manager(tmp_path, _FakeClient(stream))
    with patch("infra.container_manager.DOCKER_AVAILABLE", True), \
            patch("infra.container_manager._load_docker_executor",
                  return_value=_real_build_dex()):
        result = manager.build_image(
            should_interrupt=lambda: "paused" if stream.pulled >= _K + 1 else None
        )
    return result, stream


def test_build_image_returns_an_interrupted_payload(tmp_path):
    result, stream = _interrupted_build(tmp_path)

    assert stream.pulled == _K + 1  # stopped reading early
    assert set(result.keys()) == {
        "status", "interrupted", "reason", "build_log", "note",
    }
    assert result["status"] == "interrupted"
    assert result["interrupted"] is True
    assert result["reason"] == "paused"
    assert result["build_log"] == "Step 0\nStep 1"
    assert result["note"] == executor_mod.BUILD_INTERRUPTED_NOTE
    assert "may still be building" in result["note"]
    # No image was built, so no image tag is claimed.
    assert "image_tag" not in result


def test_build_image_stored_predicate_seam_is_used(tmp_path):
    """``set_build_interrupt_predicate`` is how a caller threads a predicate in.

    ``build_image``'s call signature is pinned by existing tests
    (``assert_called_once_with(tag=None, nocache=False)``), so the predicate
    cannot ride in as a kwarg from the tool.
    """
    stream = _FakeStream(_stream_chunks(6))
    manager = _manager(tmp_path, _FakeClient(stream))
    manager.set_build_interrupt_predicate(
        lambda: "paused" if stream.pulled >= 2 else None
    )
    with patch("infra.container_manager.DOCKER_AVAILABLE", True), \
            patch("infra.container_manager._load_docker_executor",
                  return_value=_real_build_dex()):
        result = manager.build_image()

    assert result["status"] == "interrupted"
    assert result["build_log"] == "Step 0"


# ---------------------------------------------------------------------------
# ContainerBuildTool: pause -> status "interrupted" / reason "paused"
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_signal_bindings():
    cancellation.bind_pause_event(None)
    cancellation.bind_stop_event(None)
    yield
    cancellation.bind_pause_event(None)
    cancellation.bind_stop_event(None)


# ---------------------------------------------------------------------------
# ContainerBuildTool._build_interrupt_reason: STOP is the first reason
# ---------------------------------------------------------------------------


def test_build_interrupt_reason_reports_stop_when_stop_event_is_set():
    """A bound-and-set STOP event abandons the build READ with reason ``stop``."""
    stop_event = threading.Event()
    stop_event.set()  # set = stop requested
    cancellation.bind_stop_event(stop_event)

    tool = ContainerBuildTool(
        workspace_path="/tmp/test_ws",
        session_permissions={"container": True},
    )

    assert tool._build_interrupt_reason() == "stop"


def test_build_interrupt_reason_stop_wins_over_pause():
    """STOP outranks pause (as in ``signal_bus.wait``): the reason is ``stop``."""
    pause_event = threading.Event()
    stop_event = threading.Event()
    pause_event.set()
    stop_event.set()
    cancellation.bind_pause_event(pause_event)
    cancellation.bind_stop_event(stop_event)

    tool = ContainerBuildTool(
        workspace_path="/tmp/test_ws",
        session_permissions={"container": True},
    )

    assert tool._build_interrupt_reason() == "stop"


def test_build_interrupt_reason_ignores_bound_but_cleared_stop_event():
    """Polarity guard: a cleared stop event means "running", so no reason."""
    stop_event = threading.Event()  # cleared = running
    cancellation.bind_stop_event(stop_event)

    tool = ContainerBuildTool(
        workspace_path="/tmp/test_ws",
        session_permissions={"container": True},
    )

    assert tool._build_interrupt_reason() is None


def test_build_tool_reports_interrupted_when_the_turn_is_paused(tmp_path):
    pause_event = threading.Event()
    chunks = _stream_chunks(6)

    def _on_pull(pulled):
        if pulled == _K:
            pause_event.set()

    stream = _FakeStream(chunks, on_pull=_on_pull)
    manager = _manager(tmp_path, _FakeClient(stream))

    cancellation.bind_pause_event(pause_event)
    with patch("tools.container_control.ContainerManager", return_value=manager), \
            patch("tools.container_control.DOCKER_AVAILABLE", True), \
            patch("infra.container_manager.DOCKER_AVAILABLE", True), \
            patch("infra.container_manager._load_docker_executor",
                  return_value=_real_build_dex()):
        tool = ContainerBuildTool(
            workspace_path=str(tmp_path / "ws"),
            session_permissions={"container": True},
            session_id="sess-1",
        )
        payload = json.loads(tool.execute())

    assert stream.pulled == _K + 1  # the pause stopped the read
    assert payload["success"] is False
    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["reason"] == "paused"
    assert payload["build_log"] == "Step 0\nStep 1"
    assert "may still be building" in payload["note"]
    assert "image_tag" not in payload


def test_build_tool_threads_the_predicate_through_the_seam_only():
    """The tool sets a predicate; it does NOT change build_image's call args."""
    with patch("tools.container_control.ContainerManager") as mock_cls:
        mock_manager = MagicMock()
        mock_manager.build_image.return_value = {
            "image_tag": "agent-executor-abc",
            "build_log": "Step 1/2",
        }
        mock_cls.return_value = mock_manager

        tool = ContainerBuildTool(
            workspace_path="/tmp/test_ws",
            session_permissions={"container": True},
        )
        result = json.loads(tool.execute())

    assert mock_manager.set_build_interrupt_predicate.call_count == 1
    mock_manager.build_image.assert_called_once_with(tag=None, nocache=False)
    assert result["status"] == "ok"
    assert "note" not in result
