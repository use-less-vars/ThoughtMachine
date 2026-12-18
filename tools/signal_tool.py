# tools/signal_tool.py
"""The two signal-bus tools: ``signal_publish`` and ``wait_signal``.

Design: ``docs/signal-wait-design-2026-12-18.md`` sections 4 and 6 (slice 1,
item 3).

Both tools are THIN VIEWS of the in-process bus in ``tools/signal_bus.py``:
they validate the call, ask ``channel_scope_refusal`` which layer the channel
belongs to, and then either publish or wait.  Neither invents a second wait
shape, a second store or a second authority:

* ``signal_publish`` advances one channel the caller may publish on and says
  which ``seq`` it reached.  It carries no message: a signal is a doorbell,
  not a mailbox, so a payload over :data:`PAYLOAD_BOUND_BYTES` is REFUSED and
  the data stays in the record the signal points at.
* ``wait_signal`` blocks until one of the named channels advances, a deadline
  passes or a pause/stop arrives, and returns the bus's five keys unchanged
  plus the cursors it used.  A pause or a stop ENDS the wait and is reported
  as ``interrupted``: the wait is abandoned, never the thing waited on
  (pause never kills, stop kills -- ``tools/cancellation.py``).

Every refusal is an envelope, never a raise: a tool that cannot do what was
asked says which layer refused, and the caller reports it (R6).
"""

from __future__ import annotations

import json
import math
from typing import Any, ClassVar, Dict, List, Literal, Optional

from pydantic import Field

from .base import ToolBase
from .signal_bus import SIGNAL_BUS, channel_scope_refusal

#: Bound on one published payload, in BYTES of its JSON encoding.  A signal is
#: a doorbell, not a mailbox: the record the signal points at carries the
#: data, and a channel that grew into a transport would be a second store to
#: keep honest.
PAYLOAD_BOUND_BYTES = 2048

#: Most channels ONE wait may name at once.
MAX_CHANNELS = 8

#: Hard cap on one wait's deadline, in seconds.  Over-cap requests are
#: REFUSED, never silently clamped: a clamped wait makes the caller believe it
#: waited longer than it actually did.
MAX_SECONDS = 300.0


class SignalPublishTool(ToolBase):
    """Publish one signal on a channel this session may publish on."""

    required_categories: ClassVar[List[str]] = []
    name: ClassVar[str] = "signal_publish"
    tool: Literal["signal_publish"] = "signal_publish"

    channel: str = Field(
        description=(
            "Channel to publish on. Must be this session's own "
            "'session:<sid>:<name>' channel: a controller-owned name "
            "(pause, stop, user) and a job's 'job:<id>:done' channel are both "
            "refused -- they are published by the controller and the job's "
            "watcher, never by a tool."
        )
    )

    payload: Any = Field(
        default=None,
        description=(
            "Small JSON payload stored as the channel's LAST payload. Refused "
            f"over {PAYLOAD_BOUND_BYTES} bytes: a signal is a doorbell, not a "
            "mailbox -- the data stays in the record."
        ),
    )

    def _envelope(
        self,
        ok: bool,
        outcome: str,
        seq: Optional[int] = None,
        error: Optional[str] = None,
    ) -> str:
        payload: Dict[str, Any] = {
            "tool": "signal_publish",
            "success": ok,
            "outcome": outcome,
            "channel": self.channel,
            "seq": seq,
        }
        if error is not None:
            payload["error"] = error
        return self._truncate_output(json.dumps(payload, default=str))

    def execute(self) -> str:
        refusal = channel_scope_refusal(
            self.channel,
            session_id=self.session_id,
            publish=True,
        )
        if refusal is not None:
            return self._envelope(False, "refused", error=refusal)

        try:
            encoded = json.dumps(self.payload, default=str)
        except (TypeError, ValueError) as exc:
            return self._envelope(
                False,
                "refused",
                error=f"payload could not be encoded as JSON: {exc}",
            )
        size = len(encoded.encode("utf-8"))
        if size > PAYLOAD_BOUND_BYTES:
            return self._envelope(
                False,
                "refused",
                error=(
                    f"payload is {size} bytes, over the {PAYLOAD_BOUND_BYTES}"
                    "-byte signal bound; a signal is a doorbell, not a mailbox "
                    "-- the data stays in the record"
                ),
            )

        try:
            seq = SIGNAL_BUS.publish(self.channel, self.payload)
        except ValueError as exc:
            return self._envelope(False, "refused", error=str(exc))
        return self._envelope(True, "published", seq=seq)


class WaitSignalTool(ToolBase):
    """Wait until a named channel advances, the deadline passes, or a pause/stop."""

    required_categories: ClassVar[List[str]] = []
    name: ClassVar[str] = "wait_signal"
    tool: Literal["wait_signal"] = "wait_signal"

    channels: List[str] = Field(
        description=(
            "Channels to wait on, in priority order (1 to "
            f"{MAX_CHANNELS}). The wait wakes on the FIRST channel, in this "
            "order, that advanced strictly past its cursor."
        )
    )

    timeout_seconds: Optional[float] = Field(
        default=None,
        description=(
            "Deadline in seconds. Must be > 0; hard cap "
            f"{int(MAX_SECONDS)}s (over-cap requests are refused, not "
            "clamped). Omit to wait until a channel advances, a pause or a "
            "stop arrives."
        ),
    )

    cursor: Optional[int] = Field(
        default=None,
        description=(
            "The seq to start reading from, for a SINGLE-channel wait only. "
            "Default: the channel's current seq, read BEFORE the wait blocks "
            "so an advance between the read and the block is not lost."
        ),
    )

    def _owns_job(self, job_id: str) -> bool:
        """True when this session holds a registry record for *job_id*.

        The ownership probe ``channel_scope_refusal`` asks before a wait may
        name a ``job:<id>:done`` channel.  A registry that cannot be read, or a
        record in another session, is NOT ownership (fail-closed).
        """
        try:
            from .workspace.job_registry import _get_worker_job_registry

            registry = _get_worker_job_registry()
            return registry.job(job_id, session_id=self.session_id) is not None
        except Exception:
            return False

    def _owns_worker(self, worker_name: str) -> bool:
        """True when this session holds any registry record on *worker_name*.

        The ownership probe ``channel_scope_refusal`` asks before a wait may
        name a ``worker:<name>:done`` channel.  A registry that cannot be read,
        or records that all belong to another session, is NOT ownership
        (fail-closed).
        """
        try:
            from .workspace.job_registry import _get_worker_job_registry

            registry = _get_worker_job_registry()
            return bool(registry.jobs(worker_name=worker_name, session_id=self.session_id))
        except Exception:
            return False

    def _envelope(
        self,
        ok: bool,
        outcome: str,
        cursors: Optional[Dict[str, int]] = None,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> str:
        payload: Dict[str, Any] = {
            "tool": "wait_signal",
            "success": ok,
            "outcome": outcome,
            "channels": list(self.channels or []),
            "cursors": cursors,
        }
        if result is not None:
            payload.update(result)
        if error is not None:
            payload["error"] = error
        return self._truncate_output(json.dumps(payload, default=str))

    def execute(self) -> str:
        channels = list(self.channels or [])
        if not channels:
            return self._envelope(
                False,
                "refused",
                error="channels names no channel; a wait must say what it waits on",
            )
        if len(channels) > MAX_CHANNELS:
            return self._envelope(
                False,
                "refused",
                error=(
                    f"channels names {len(channels)} channels, over the "
                    f"{MAX_CHANNELS}-channel limit for the wait_signal tool"
                ),
            )
        if self.cursor is not None and len(channels) != 1:
            return self._envelope(
                False,
                "refused",
                error=(
                    "cursor is one channel's position; this wait names "
                    f"{len(channels)} channels"
                ),
            )

        timeout: Optional[float] = None
        if self.timeout_seconds is not None:
            if isinstance(self.timeout_seconds, bool):
                return self._envelope(
                    False,
                    "refused",
                    error=(
                        "timeout_seconds must be a number, got bool "
                        f"{self.timeout_seconds!r}"
                    ),
                )
            try:
                timeout = float(self.timeout_seconds)
            except (TypeError, ValueError):
                return self._envelope(
                    False,
                    "refused",
                    error=(
                        "timeout_seconds must be a number, got "
                        f"{self.timeout_seconds!r}"
                    ),
                )
            if not math.isfinite(timeout):
                return self._envelope(
                    False,
                    "refused",
                    error=f"timeout_seconds must be finite, got {self.timeout_seconds!r}",
                )
            if timeout <= 0:
                return self._envelope(
                    False,
                    "refused",
                    error=f"timeout_seconds must be > 0, got {timeout:g}",
                )
            if timeout > MAX_SECONDS:
                return self._envelope(
                    False,
                    "refused",
                    error=(
                        f"timeout_seconds={timeout:g} exceeds the "
                        f"{int(MAX_SECONDS)}s cap for the wait_signal tool; "
                        "issue a shorter wait instead"
                    ),
                )

        # The scope rule, per channel, BEFORE any cursor is read: a channel
        # this session may not await is refused naming its layer.
        for name in channels:
            refusal = channel_scope_refusal(
                name,
                session_id=self.session_id,
                publish=False,
                owns_job=self._owns_job,
                owns_worker=self._owns_worker,
            )
            if refusal is not None:
                return self._envelope(False, "refused", error=refusal)

        if self.cursor is not None:
            cursors: Dict[str, int] = {channels[0]: int(self.cursor)}
        else:
            cursors = {name: SIGNAL_BUS.cursor(name) for name in channels}

        from .cancellation import active_pause_event, active_stop_event

        try:
            result = SIGNAL_BUS.wait(
                channels,
                cursors,
                timeout,
                pause_event=active_pause_event(),
                stop_event=active_stop_event(),
            )
        except ValueError as exc:
            # Defensive: every name was validated above, so the bus raising
            # here means the two checks disagreed.  Report it, never raise.
            return self._envelope(False, "refused", cursors=cursors, error=str(exc))

        if result.get("interrupted"):
            outcome = "interrupted"
        elif result.get("timed_out"):
            outcome = "timed_out"
        else:
            outcome = "advanced"
        return self._envelope(True, outcome, cursors=cursors, result=result)
