"""Opt-in dump of the exact request body handed to the LLM provider SDK.

Why this module exists
----------------------
The repository never holds the wire bytes of an LLM request: the body is
assembled as a dict (``completion_kwargs`` / ``api_kwargs``) and handed to the
vendor SDK (``openai`` / ``anthropic``), which serializes it internally.  The
only in-repo views of it are lossy by construction -- ``openai_compatible``'s
``[REQUEST LOG]`` block truncates content to 200 chars and replaces image
blocks.  Reproducing a provider bug from a truncated, redacted log is not
possible, so this module records the *post-massage* body (after
``build_wire_messages``, after deepseek/stepfun tool-call normalization, after
``tools``/``tool_choice`` assembly, after the Anthropic ``system`` fold) at the
last point where repo code still owns it.

Contract
--------
* **Disabled by default.**  ``dump()``'s first statement is
  ``if not self.enabled: return`` -- no directory creation, no serialization,
  no ``json.dumps``, no ``stat`` happens for a disabled dump.  The guard lives
  here, in the single place every hook site funnels through, rather than being
  duplicated at each call site.
* **Never breaks the turn.**  A dump failure is swallowed: the request still
  goes out.  Diagnostics must never be able to fail a user's turn.
* **Never silent.**  Because the write is best-effort, a silent skip would
  turn a broken dump into "no payloads, everything fine" (skip != pass).  Any
  exception is therefore logged at ERROR with the greppable marker
  ``PAYLOAD DUMP FAILED`` plus the session id and the reason.
* **Atomic, exclusive, chronological.**  Files are named
  ``<UTC ISO8601 compact>-<turn-or-seq>.json``, so a lexicographic listing is a
  chronological listing.  The final name is claimed with ``O_CREAT|O_EXCL``
  (adding ``-<n>`` on collision) and the content lands via ``.tmp`` +
  ``os.replace``, so two dumps in the same second produce two files, never one
  truncated file.

The dumped body is the object handed to the SDK -- byte-equal to
``json.dumps(body, ensure_ascii=False, default=str)``, *not* to whatever the
SDK eventually writes to the socket (that is inside the vendor library).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Tuple
from urllib.parse import urlparse

__all__ = [
    "DISABLED",
    "FAILURE_MARKER",
    "SCHEMA_VERSION",
    "PayloadDump",
]

#: Envelope schema version.  Bump when a field changes meaning; readers are
#: expected to tolerate unknown extra keys.
SCHEMA_VERSION = 1

#: Greppable marker for every failed dump (see the module docstring).
FAILURE_MARKER = "PAYLOAD DUMP FAILED"

#: Directory, relative to the workspace root, holding the dumps.
DUMP_PARTS = (".thoughtmachine", "payload_dump")

#: Own logger (not the ``log()`` console helper) so a failure is a real
#: ``LogRecord`` that handlers/caplog can see and grep.
logger = logging.getLogger("thoughtmachine.payload_dump")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _host_only(base_url: Optional[str]) -> str:
    """Host part of *base_url* -- never the path, query or userinfo."""
    if not base_url:
        return ""
    try:
        return urlparse(str(base_url)).hostname or ""
    except Exception:
        return ""


def _serialize_body(body: Any) -> Tuple[str, bool]:
    """Serialize *body* once.  Returns ``(text, body_is_json)``.

    The dict handed to the SDK is JSON-serialized here; anything that is not
    JSON-serializable falls back to ``str(body)`` and is flagged in the
    envelope so a reader can see the dump is a rendering, not the payload.
    """
    if isinstance(body, str):
        return body, False
    try:
        return json.dumps(body, ensure_ascii=False, default=str), True
    except Exception:
        return str(body), False


def _message_count(body: Any) -> Optional[int]:
    if isinstance(body, dict):
        messages = body.get("messages")
        if isinstance(messages, (list, tuple)):
            return len(messages)
    return None


@dataclass
class PayloadDump:
    """One agent's payload sink.

    Built once, when the provider is constructed.  ``enabled=False`` is the
    default and makes every ``dump()`` call a single boolean test.
    """

    enabled: bool = False
    workspace_root: Optional[str] = None
    session_id: str = ""
    workspace_id: str = ""

    _seq: int = field(default=0, init=False, repr=False)
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False)

    # -- construction -----------------------------------------------------

    @classmethod
    def for_agent(cls, config: Any, session: Any = None) -> "PayloadDump":
        """Build the sink for *config* / *session*, honouring ``dump_payload``.

        The flag is ``provider_config['dump_payload']`` -- the existing
        provider-specific knob dict (already plumbed session -> agent, already
        RESTART_REQUIRED-classified).  Absent or falsy => a disabled sink, with
        no registry lookup and no filesystem work.
        """
        provider_config = getattr(config, "provider_config", None)
        if not isinstance(provider_config, dict):
            return DISABLED
        if not provider_config.get("dump_payload", False):
            return DISABLED

        session_id = str(getattr(session, "session_id", "") or "")
        workspace_id = str(getattr(session, "workspace_id", "") or "")
        workspace_root = getattr(config, "workspace_path", None) or _registry_root(workspace_id)
        if not workspace_root:
            # Flag on but nowhere to write: say so instead of skipping.
            logger.error(
                "%s session=%s reason=%s",
                FAILURE_MARKER,
                session_id or "?",
                "dump_payload is on but no workspace root could be resolved",
            )
            return DISABLED
        return cls(
            enabled=True,
            workspace_root=str(workspace_root),
            session_id=session_id,
            workspace_id=workspace_id,
        )

    # -- writing ----------------------------------------------------------

    def dump(
        self,
        *,
        provider: str,
        model: str,
        body: Any,
        base_url: Optional[str] = None,
        turn: Optional[int] = None,
    ) -> None:
        """Write one request payload.  No-op unless enabled; never raises."""
        if not self.enabled:
            return
        try:
            self._write(
                provider=provider,
                model=model,
                base_url=base_url,
                body=body,
                turn=turn,
            )
        except Exception as exc:  # never break the turn
            logger.error(
                "%s session=%s reason=%s: %s",
                FAILURE_MARKER,
                self.session_id or "?",
                type(exc).__name__,
                exc,
            )

    def _write(
        self,
        *,
        provider: str,
        model: str,
        base_url: Optional[str],
        body: Any,
        turn: Optional[int],
    ) -> None:
        body_text, body_is_json = _serialize_body(body)
        written_at = _utc_now()
        envelope = {
            "schema": SCHEMA_VERSION,
            "session_id": self.session_id,
            "workspace_id": self.workspace_id,
            "provider": provider,
            "model": model,
            "base_url_host": _host_only(base_url),
            "turn": turn,
            "message_count": _message_count(body),
            "body_sha256": hashlib.sha256(body_text.encode("utf-8")).hexdigest(),
            "body": body_text,
            "body_is_json": body_is_json,
            "written_at": written_at.isoformat(),
        }
        text = json.dumps(envelope, ensure_ascii=False, indent=2, default=str)

        directory = os.path.join(str(self.workspace_root), *DUMP_PARTS, self._dir_component())
        os.makedirs(directory, exist_ok=True)
        final = self._claim(directory, self._stem(written_at, turn))
        tmp = f"{final}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            # The payload carries conversation content: keep it owner-only even
            # though os.replace() adopts tmp's (umask-derived) mode.
            os.chmod(tmp, 0o600)
            os.replace(tmp, final)
        except Exception:
            for path in (tmp, final):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            raise

    def _dir_component(self) -> str:
        """Session directory name -- one component, never a traversal."""
        raw = self.session_id or "no-session"
        return raw.replace(os.sep, "_").replace("/", "_").replace("\\", "_")

    def _stem(self, written_at: datetime, turn: Optional[int]) -> str:
        """``<UTC compact>-<turn-or-sequence>``; zero-padded so sort == time."""
        stamp = written_at.strftime("%Y%m%dT%H%M%SZ")
        if turn is None:
            with self._lock:
                self._seq += 1
                ordinal = self._seq
        else:
            ordinal = int(turn)
        return f"{stamp}-{ordinal:04d}"

    @staticmethod
    def _claim(directory: str, stem: str) -> str:
        """Reserve the final path exclusively; ``-<n>`` on same-second collide."""
        for attempt in range(10000):
            name = f"{stem}.json" if attempt == 0 else f"{stem}-{attempt}.json"
            path = os.path.join(directory, name)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                continue
            os.close(fd)
            return path
        raise OSError(f"no free dump filename for {stem!r} in {directory}")


def _registry_root(workspace_id: str) -> Optional[str]:
    """Best-effort workspace root for *workspace_id* (registry lookup)."""
    if not workspace_id:
        return None
    try:
        from thoughtmachine.workspace_registry import WorkspaceRegistry

        entry = WorkspaceRegistry.get_default().get_workspace(workspace_id)
    except Exception:
        return None
    root = getattr(entry, "root_path", None)
    if isinstance(root, str) and root.strip():
        return root
    return None


#: Shared disabled sink -- what ``ProviderConfig`` carries when the operator
#: has not turned the dump on.
DISABLED = PayloadDump()
