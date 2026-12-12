"""Lifecycle-class policy table (container-record subsystem).

A single, pure description of what each container *lifecycle class* means:
whether the agent may reach the container, whether the container owns its own
lifecycle, how long an unowned workspace container may linger before garbage
collection, and which drift axes apply to it.

This module is intentionally dependency-light and side-effect free: it imports
only the standard library and the peer
:mod:`thoughtmachine.container_record.models` schema constants — never a Docker
client, the infrastructure layer, or ``security.security_gate``.

Consequently the drift-axis names on :attr:`LifecyclePolicy.drift_axes` *mirror*
:mod:`thoughtmachine.container_record.drift` rather than importing it.  ``drift``
pulls in ``security.security_gate``, whose own module body imports
``container_record`` — importing ``drift`` here at import time would close the
cycle ``security_gate -> container_record.__init__ -> lifecycle_policy -> drift
-> security_gate`` and break a ``security_gate``-first import.  The break is
silent, not loud: ``security_gate`` builds the tool registry as an import side
effect, so closing the cycle silently DROPS ``DockerCodeRunner`` from that
registry rather than raising.
:mod:`tests.test_lifecycle_policy` asserts the two axis sets stay in lock-step
(``test_drift_axes_mirror_drift_class_constants``); that mirror check is the
guard for the hand-maintained axis names above.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .models import (
    LIFECYCLE_EPHEMERAL,
    LIFECYCLE_PERSISTENT,
    LIFECYCLE_RESOURCE,
    LIFECYCLE_SERVICE,
    RETENTION_EPHEMERAL_UNTIL_EXIT,
    RETENTION_PINNED,
    RETENTION_RETAINED_UNTIL,
)

# ── Resource-container identity literals ────────────────────────────────────
#
# Single source of truth shared with the migration.  The live probe
# ``ContainerManager._is_resource_container`` and the resource/worker container
# managers use the same three values.

#: Label marking a container as a resource container.
RESOURCE_LABEL = "thoughtmachine.resource"

#: Name prefix of a resource container (``tm-res-<hash>-git``).
RESOURCE_NAME_PREFIX = "tm-res-"

#: Image name of a resource container (may carry a ``:<tag>`` suffix).
RESOURCE_IMAGE = "tm-resource-git"

# ── Drift axes (mirror container_record.drift.CLASS_*) ──────────────────────

_AXIS_IDENTITY = "identity"
_AXIS_POLICY = "policy"
_AXIS_RUNTIME = "runtime"
_AXIS_IMAGE = "image"
_AXIS_HARDENING = "hardening"

_ALL_DRIFT_AXES: frozenset[str] = frozenset(
    {_AXIS_IDENTITY, _AXIS_POLICY, _AXIS_RUNTIME, _AXIS_IMAGE, _AXIS_HARDENING}
)
_IMAGE_AXIS: frozenset[str] = frozenset({_AXIS_IMAGE})


def is_resource_like(labels, name=None, image_tags=None) -> bool:
    """Return whether a container is a *resource* container.

    Mirrors ``ContainerManager._is_resource_container``
    (``infra/container_manager.py``): a container is resource-like when **any**
    of the following holds

    * it carries a non-empty string :data:`RESOURCE_LABEL` label,
    * its ``name`` begins with :data:`RESOURCE_NAME_PREFIX` (a leading ``/`` —
      as produced by a Docker inspect ``Name`` field — is ignored),
    * one of its image references/tags is :data:`RESOURCE_IMAGE` (or
      ``tm-resource-git:<tag>``).

    ``image_tags`` is either a single reference string or an iterable of tags
    (a live ``Image`` object exposes ``.tags``); ``None`` means "no image
    information".  Every argument tolerates ``None`` and malformed values and
    this function never raises.
    """
    if isinstance(labels, Mapping):
        label_val = labels.get(RESOURCE_LABEL)
        if isinstance(label_val, str) and label_val:
            return True

    if isinstance(name, str) and name.lstrip("/").startswith(RESOURCE_NAME_PREFIX):
        return True

    if image_tags is None:
        return False
    if isinstance(image_tags, str):
        tags: Iterable[Any] = (image_tags,)
    elif isinstance(image_tags, (bytes, bytearray)):
        tags = ()
    else:
        try:
            tags = tuple(image_tags)
        except TypeError:
            tags = ()
    return any(
        isinstance(tag, str)
        and (tag == RESOURCE_IMAGE or tag.startswith(RESOURCE_IMAGE + ":"))
        for tag in tags
    )


@dataclass(frozen=True)
class LifecyclePolicy:
    """The policy attached to one lifecycle class.

    Attributes:
        class_name: the lifecycle-class string this policy describes.
        agent_reachable: whether the agent may address the container directly.
        own_lifecycle: whether the container manages its own lifecycle (the
            workspace does not stop/GC it).
        workspace_gc_max_age_s: age, in seconds, after which an unowned
            workspace container may be garbage-collected (``None`` = no
            opinion, fall through to the next tier — never an exemption).
        drift_axes: the drift classes compared for this lifecycle class.
        restart_policy: the Docker restart policy applied when a container of
            this class is created (``None`` = unset, i.e. Docker's default
            ``no``).
        default_retention_mode: the retention charter stamped on a record of
            this class when the caller supplies none (one of
            :data:`thoughtmachine.container_record.models.RETENTION_MODES`).
        default_retention_seconds: the deadline, in seconds, for a class whose
            default mode is ``retained_until`` (``None`` = no class opinion —
            :func:`retention_for_class` falls back to
            :data:`DEFAULT_RETENTION_SECONDS`).
    """

    class_name: str
    agent_reachable: bool
    own_lifecycle: bool
    workspace_gc_max_age_s: int | None
    drift_axes: frozenset[str]
    restart_policy: str | None = None
    default_retention_mode: str = RETENTION_PINNED
    default_retention_seconds: float | None = None


#: The policy table, keyed by lifecycle class.
#:
#: ``workspace_gc_max_age_s`` records the class's OPINION on how old an
#: orphaned container may grow before the workspace GC reaps it. It is an
#: OPINION, not an exemption. ``86400`` mirrors the garbage collector's
#: ``TM_GC_ORPHAN_RESOURCE_CONTAINER_HOURS`` default of 24 h (``vault_gc``);
#: ``None`` means "no opinion — fall through to the next tier".
#:
#: Sweeper age precedence (per record):
#:   1. per-record ``retention_days`` (when a positive int),
#:   2. else the per-class ``policy.workspace_gc_max_age_s`` (when not ``None``),
#:   3. else the global ``default_max_age_s``.
#: ``None`` at any tier falls through to the next — it NEVER means "exempt".
#:
#: Exemption from workspace GC is expressed ONLY by ``own_lifecycle=True``
#: (the class-gate skip): RESOURCE / SERVICE manage their own lifecycle, so
#: the sweeper skips them outright, regardless of their ``workspace_gc_max_age_s``.
POLICY_BY_CLASS: dict[str, LifecyclePolicy] = {
    LIFECYCLE_PERSISTENT: LifecyclePolicy(
        class_name=LIFECYCLE_PERSISTENT,
        agent_reachable=True,
        own_lifecycle=False,
        workspace_gc_max_age_s=86400,
        drift_axes=_ALL_DRIFT_AXES,
        restart_policy="unless-stopped",
        default_retention_mode=RETENTION_RETAINED_UNTIL,
        default_retention_seconds=86400.0,
    ),
    LIFECYCLE_EPHEMERAL: LifecyclePolicy(
        class_name=LIFECYCLE_EPHEMERAL,
        agent_reachable=True,
        own_lifecycle=False,
        workspace_gc_max_age_s=86400,
        drift_axes=_IMAGE_AXIS,
        restart_policy="no",
        default_retention_mode=RETENTION_EPHEMERAL_UNTIL_EXIT,
        default_retention_seconds=None,
    ),
    LIFECYCLE_RESOURCE: LifecyclePolicy(
        class_name=LIFECYCLE_RESOURCE,
        agent_reachable=False,
        own_lifecycle=True,
        workspace_gc_max_age_s=None,
        drift_axes=_IMAGE_AXIS,
        restart_policy="unless-stopped",
        default_retention_mode=RETENTION_EPHEMERAL_UNTIL_EXIT,
        default_retention_seconds=None,
    ),
    LIFECYCLE_SERVICE: LifecyclePolicy(
        class_name=LIFECYCLE_SERVICE,
        agent_reachable=False,
        own_lifecycle=True,
        workspace_gc_max_age_s=None,
        drift_axes=_IMAGE_AXIS,
        restart_policy="unless-stopped",
        default_retention_mode=RETENTION_RETAINED_UNTIL,
        # SERVICE owns its lifecycle, so the class table carries no workspace
        # GC window; the charter still needs a deadline, supplied by
        # ``DEFAULT_RETENTION_SECONDS`` in :func:`retention_for_class`.
        default_retention_seconds=None,
    ),
}


class UnknownLifecycleClass(ValueError):
    """Raised by :func:`policy_for` for a lifecycle class with no policy."""


def policy_for(lifecycle_class: str) -> LifecyclePolicy:
    """Return the :class:`LifecyclePolicy` for *lifecycle_class* (fail-closed).

    An unknown, empty or ``None`` class raises :class:`UnknownLifecycleClass`
    rather than silently defaulting to a permissive policy.
    """
    try:
        return POLICY_BY_CLASS[lifecycle_class]
    except (KeyError, TypeError) as exc:
        raise UnknownLifecycleClass(
            f"unknown lifecycle class: {lifecycle_class!r}"
        ) from exc


#: Lifecycle classes an agent-facing REMOVE path may reap.
#:
#: Deliberately an EXPLICIT allow-list rather than a set comprehension over
#: ``POLICY_BY_CLASS`` filtered on ``agent_reachable``: reachability answers
#: "may an agent drive a container of this class at all?", while removal is a
#: separate decision that merely happens to coincide with it today. Spelling
#: the classes out means a future policy flip on either axis cannot silently
#: widen the removal fence; the coincidence is pinned as an invariant by
#: ``tests/test_lifecycle_policy.py::test_removable_classes_match_agent_reachable``
#: so widening it is a deliberate, reviewed edit to BOTH places.
REMOVABLE_LIFECYCLE_CLASSES: frozenset[str] = frozenset({
    LIFECYCLE_EPHEMERAL,
    LIFECYCLE_PERSISTENT,
})


# ── Retention charter defaults (v6) ────────────────────────────────────────

#: Deadline, in seconds, for a class that asks for the ``retained_until``
#: charter but carries no opinion of its own (``workspace_gc_max_age_s`` and
#: ``default_retention_seconds`` both ``None``).  24 h mirrors the existing
#: ``workspace_gc_max_age_s`` opinion of the workspace-GC'd classes.
DEFAULT_RETENTION_SECONDS: float = 86400.0


def _epoch_seconds(value: Any) -> float | None:
    """Return *value* as epoch seconds, or ``None`` when it is not a time.

    Accepts an epoch number or an ISO-8601 string (as written by
    ``models.iso_now``); never raises.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def retention_for_class(
    lifecycle_class: str, created_at: Any = None
) -> tuple[str, float | None]:
    """Return the ``(retention_mode, retention_until)`` charter for a class.

    The class default is the *starting point* of a record's retention charter:
    a caller may override it explicitly, but a record created without one is
    never charter-less.

    ``retention_until`` is epoch seconds derived from ``created_at`` (an
    ISO-8601 string or epoch number; ``None``/unparseable falls back to "now")
    plus the class deadline, and is ``None`` for every mode that carries no
    deadline.

    Fail-closed: an unknown lifecycle class raises through
    :func:`policy_for` rather than defaulting to a permissive charter.
    """
    policy = policy_for(lifecycle_class)
    mode = policy.default_retention_mode
    if mode != RETENTION_RETAINED_UNTIL:
        return mode, None

    seconds = policy.default_retention_seconds
    if seconds is None:
        seconds = policy.workspace_gc_max_age_s
    if seconds is None:
        seconds = DEFAULT_RETENTION_SECONDS

    anchor = _epoch_seconds(created_at)
    if anchor is None:
        anchor = time.time()
    return mode, anchor + float(seconds)


# ── Restart-policy plumbing ──────────────────────────────────────────────────


def normalise_restart_policy(value: Any) -> str:
    """Return the Docker restart-policy name for *value*.

    Docker reports an unset restart policy as ``""`` (live inspect) or
    ``None`` (a missing ``HostConfig.RestartPolicy``); both mean *do not
    restart* and normalise to ``"no"``.  Any other value is stripped and
    returned verbatim — unknown names are *not* mapped, the caller decides
    how to rank them.  Never raises.
    """
    if value is None:
        return "no"
    text = str(value).strip()
    return text or "no"


def docker_restart_policy(lifecycle_class: str) -> dict | None:
    """Return the docker-py ``HostConfig.restart_policy`` for a class.

    ``containers.run(restart_policy=...)`` takes the *dict* form of Docker's
    ``RestartPolicy`` (``{"Name": ..., "MaximumRetryCount": N}``), not the
    bare name.  Returns ``None`` — so the caller omits the keyword and Docker
    applies its own default (``no``) — when the class has no restart policy or
    cannot be resolved.  Never raises.
    """
    try:
        policy = policy_for(lifecycle_class).restart_policy
    except UnknownLifecycleClass:
        return None
    if policy is None:
        return None
    return {"Name": normalise_restart_policy(policy), "MaximumRetryCount": 0}


# ── Workspace-slot accounting ─────────────────────────────────────────────
#
# A container "consumes a workspace slot" when it occupies one of the
# workspace's finite container-ceiling slots.  This is the single predicate the
# ceiling-enforcement sites (``infra.container_manager`` and
# ``security.admission_gate``) share, so the two never drift apart.

#: Container statuses that mean the container no longer runs (Docker
#: ``State.Status`` vocabulary).  A container in one of these states has been
#: stopped/removed and therefore frees its workspace slot.
TERMINAL_CONTAINER_STATUSES: frozenset[str] = frozenset(
    {"exited", "dead", "removing"}
)


def consumes_workspace_slot(
    *,
    lifecycle_class: str | None,
    status: str | None,
    exists: bool = True,
) -> bool:
    """Return whether a container occupies a workspace container slot.

    A container consumes a slot only when it is *present*, *live* and of a
    class the workspace itself owns and must bound:

    * ``exists=False`` -> ``False`` (the container is gone; frees its slot);
    * a terminal ``status`` (:data:`TERMINAL_CONTAINER_STATUSES`) -> ``False``
      (stopped/exited containers are swept and do not count);
    * :data:`LIFECYCLE_EPHEMERAL` -> ``False`` (ephemeral / free-use containers
      are short-lived and never pinned against the ceiling);
    * otherwise -> ``True``.

    Fail-closed: an unknown or ``None`` ``status`` or ``lifecycle_class`` is
    treated as still consuming a slot (``True``), so a caller never
    *under*-counts the workspace's live containers.  Never raises.
    """
    if not exists:
        return False
    normalised_status = str(status or "").strip().lower()
    if normalised_status in TERMINAL_CONTAINER_STATUSES:
        return False
    if lifecycle_class == LIFECYCLE_EPHEMERAL:
        return False
    return True
