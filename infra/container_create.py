"""Spec-based primitive for creating one hardened docker container.

This module introduces :class:`ContainerCreateSpec` (a frozen, immutable
description of a container) and :func:`create_hardened_container` (the single
call site that turns a spec into a running, hardened container: identity env,
optional admission, mounts, hardened ``containers.run`` kwargs, and container
record bookkeeping).

The docker SDK is **never** imported at module import time: ``docker.types.Mount``
is imported lazily inside :func:`create_hardened_container`, and only when the
spec actually carries mounts.  This keeps the module importable in environments
where the docker SDK is absent.

The hardening recipe (:func:`_expected_hardening_recipe`) and the conformance
predicate (:func:`_hardening_conformance`) are defined here as the canonical
homes.  :mod:`infra.container_manager` imports them (see its module-top
``from infra.container_create import (...)`` block) and no longer keeps a
duplicate copy of either.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from agent.config.defaults import (
    CONTAINER_TYPES,
    DEFAULT_COMMAND,
    DEFAULT_CPU_QUOTA,
    DEFAULT_MEM_LIMIT,
    DEFAULT_PIDS_LIMIT,
    DEFAULT_RESOURCE_OOM_SCORE_ADJ,
    DEFAULT_USER_OOM_SCORE_ADJ,
    host_tmpfs,
    host_user,
)
from infra.container_env import merge_container_identity_env, workspace_git_identity
from security.admission_gate import (
    AdmissionDenied,
    AdmissionRequest,
    ClientProbes,
    ContainerSpec,
    Deny,
    Transform,
    admit,
)
from thoughtmachine.container_record import STATE_RUNNING, docker_restart_policy
from thoughtmachine.container_record.hook import agent_created_by, record_creation

__all__ = [
    "AdmissionContext",
    "ContainerCreateSpec",
    "CreatedContainer",
    "HardeningRecipe",
    "GitShadow",
    "MountSpec",
    "create_hardened_container",
    "git_shadow_for_workspace",
]


@dataclass(frozen=True)
class HardeningRecipe:
    """The hardening envelope a container must be created with.

    Attributes:
        cap_drop: Linux capabilities to drop (``("ALL",)``).
        security_opt: Docker security options (``("no-new-privileges:true",)``).
        read_only: whether the container root filesystem is read-only.
        user: the ``"uid:gid"`` the container runs as.
    """

    cap_drop: tuple[str, ...]
    security_opt: tuple[str, ...]
    read_only: bool
    user: str


@dataclass(frozen=True)
class MountSpec:
    """A single mount to attach to a created container.

    Attributes:
        source: the host path (bind) or volume name.
        target: the in-container mount point.
        type: the docker mount type (``"bind"`` by default).
        read_only: whether the mount is mounted read-only.
    """

    source: str
    target: str
    type: str = "bind"
    read_only: bool = False


# In-container path at which the host ``.git`` is always shielded.
GIT_SHADOW_TARGET = "/workspace/.git"


@dataclass(frozen=True)
class GitShadow:
    """The ``.git`` shadow a workspace container must be created with.

    Attributes:
        tmpfs: tmpfs entries to merge into the create (``DIR`` shape).
        mounts: single-file bind mounts to attach (``FILE``/worktree shape).
    """

    tmpfs: Mapping[str, str] = field(default_factory=dict)
    mounts: tuple[MountSpec, ...] = ()


def git_shadow_for_workspace(workspace_path: str, mask_path: Any = None) -> GitShadow:
    """Return the ``.git`` shadow spec for the workspace at *workspace_path*.

    The host ``.git`` must be shielded at :data:`GIT_SHADOW_TARGET` on EVERY
    layout, so that no create path can silently attach the wrong shape:

    * ``.git`` is a DIRECTORY -> a ``tmpfs`` entry shadows it with a fresh
      empty directory (byte-for-byte today's behaviour);
    * ``.git`` is a FILE (a git worktree / submodule pointer) -> a SINGLE-FILE
      read-only bind of *mask_path* (a zero-byte regular file) at
      :data:`GIT_SHADOW_TARGET`;
    * ``.git`` is ABSENT -> no shadow (there is no host git metadata to shield).

    FAIL-LOUD: when ``.git`` is a FILE, *mask_path* MUST exist as a host file.
    A missing bind SOURCE is SILENTLY materialised by the docker daemon as a
    DIRECTORY, handing the container the WRONG shape (a directory where a file
    must be).  Rather than allow that silently, a :class:`RuntimeError` names
    the mount target, the missing source path, and why the absence is fatal.
    """
    dot_git = os.path.join(str(workspace_path), ".git")
    if os.path.isdir(dot_git):
        return GitShadow(tmpfs={GIT_SHADOW_TARGET: ""})
    if os.path.isfile(dot_git):
        source = str(mask_path) if mask_path is not None else None
        if source is None or not os.path.exists(source):
            raise RuntimeError(
                "refusing to create container: the .git shadow bind mount "
                f"target {GIT_SHADOW_TARGET!r} has no existing host source "
                f"(source={source!r}). The workspace .git is a FILE, so a "
                "read-only single-file bind is required to shield host git "
                "metadata; a missing bind source is SILENTLY materialised by "
                "the docker daemon as a DIRECTORY, producing the wrong shape. "
                "Ensure ensure_workspace_dirs() seeded the mask file."
            )
        return GitShadow(
            mounts=(
                MountSpec(
                    source=source,
                    target=GIT_SHADOW_TARGET,
                    type="bind",
                    read_only=True,
                ),
            )
        )
    return GitShadow()


def _expected_hardening_recipe() -> HardeningRecipe:
    """Return the frozen :class:`HardeningRecipe` every container must carry.

    ``cap_drop`` is ``["ALL"]``, ``security_opt`` is
    ``["no-new-privileges:true"]``, ``read_only`` is ``True``, and ``user`` is
    the host user (``host_user()``) or ``"0:0"`` when the host user cannot be
    determined.  ``user`` is resolved at CALL time, so a process whose uid view
    changes between calls sees the current value.
    """
    return HardeningRecipe(
        cap_drop=("ALL",),
        security_opt=("no-new-privileges:true",),
        read_only=True,
        user=(host_user() or "0:0"),
    )


def _hardening_conformance(container: Any, recipe: HardeningRecipe) -> list:
    """Return the docker HARDENING axes on which *container* is too weak.

    ABSENT vs PRESENT rule (in words):

    * an ABSENT backing key means the daemon exposes no surface on that axis,
      so the axis is SKIPPED (never drift); this keeps fakes/daemons that
      predate an axis from ever drifting on it;
    * a PRESENT-but-WRONG value is a MISMATCH, and the axis name is returned.

    PURE predicate over ``container.attrs`` (no Manager dependency).  The four
    axes, each read from the docker section that owns it:

    * ``HostConfig.CapDrop`` present => ``"ALL"`` must be among the dropped caps
      (a SUPERSET is accepted);
    * ``HostConfig.SecurityOpt`` present => ``"no-new-privileges:true"`` must be
      among the options;
    * ``HostConfig.ReadonlyRootfs`` present => must be exactly ``True``;
    * ``Config.User`` present => must EQUAL ``recipe.user``.

    Returns the list of failing axis names (``[]`` == fully conformant).

    UNREADABLE-ATTRS rule: when ``container.attrs`` cannot be read at all (the
    attribute access raises), the predicate MUST NOT report the container as
    fully conformant -- the safe, honest verdict is that conformance is
    UNVERIFIABLE, not that it passed.  In that case the DISTINCT sentinel value
    ``["attrs_unreadable"]`` is returned.  It never collides with a real failing
    axis name (the axis vocabulary is ``cap_drop``/``security_opt``/
    ``read_only``/``user`` only), so callers can tell "could not tell" apart from
    "nothing wrong" and from "these axes are weak".  Callers are FAIL-CLOSED on
    the sentinel: they treat it as "cannot verify -> do NOT reuse" (deny), NOT
    as the ok/reuse outcome and NOT as drift-triggered recreate.
    DELIBERATE DIVERGENCE from ``_user_drift_axis``: that axis treats a BLANK
    live user as "no user" and NOT drift, whereas here a PRESENT empty-string
    ``Config.User`` is a MISMATCH -- a container that requested no user did not
    request the hardened user we mandate.
    """
    try:
        attrs = getattr(container, "attrs", None)
    except Exception:
        # attrs could not be read at all: conformance is UNVERIFIABLE, which is
        # NOT the same as conformant.  Return the distinct sentinel so callers
        # never mistake "cannot tell" for "fully conformant" (``[]``).
        return ["attrs_unreadable"]
    if not isinstance(attrs, dict):
        return []
    host = attrs.get("HostConfig") or {}
    cfg = attrs.get("Config") or {}
    if not isinstance(host, dict):
        host = {}
    if not isinstance(cfg, dict):
        cfg = {}
    failures = []
    if "CapDrop" in host:
        cap_drop = host.get("CapDrop")
        if not (isinstance(cap_drop, (list, tuple)) and "ALL" in cap_drop):
            failures.append("cap_drop")
    if "SecurityOpt" in host:
        security_opt = host.get("SecurityOpt")
        if not (isinstance(security_opt, (list, tuple))
                and "no-new-privileges:true" in security_opt):
            failures.append("security_opt")
    if "ReadonlyRootfs" in host:
        if host.get("ReadonlyRootfs") is not True:
            failures.append("read_only")
    if "User" in cfg:
        if cfg.get("User") != recipe.user:
            failures.append("user")
    return failures


@dataclass(frozen=True)
class ContainerCreateSpec:
    """An immutable description of one container to create.

    Attributes:
        image: the docker image reference.
        command: the container command (normalised to a tuple in ``__post_init__``).
        name: the container name.
        container_type: one of :data:`agent.config.defaults.CONTAINER_TYPES`.
        lifecycle_class: the container-record lifecycle class.
        hardening: the hardening envelope (defaults to the expected recipe).
        workspace_id: owning workspace, or ``None`` (no record is written).
        session_id: owning session, or ``None``.
        labels: docker labels to apply.
        environment: environment variables merged with the identity env.
        mounts: mounts to attach.
        tmpfs: tmpfs mounts (defaults to :func:`agent.config.defaults.host_tmpfs`).
        network_mode: docker network mode.
        mem_limit: memory limit.
        cpu_quota: CPU quota.
        oom_score_adj: OOM score adjustment; ``None`` selects the per-type default.
        extra_hosts: extra ``/etc/hosts`` entries (``hostname -> IP``).
    """

    image: str
    command: tuple[str, ...]
    name: str
    container_type: str
    lifecycle_class: str
    hardening: HardeningRecipe = field(default_factory=lambda: _expected_hardening_recipe())
    workspace_id: str | None = None
    session_id: str | None = None
    labels: Mapping[str, str] = field(default_factory=dict)
    environment: Mapping[str, str] = field(default_factory=dict)
    mounts: tuple[MountSpec, ...] = ()
    tmpfs: Mapping[str, str] = field(default_factory=host_tmpfs)
    network_mode: str = "none"
    mem_limit: str = DEFAULT_MEM_LIMIT
    cpu_quota: int = DEFAULT_CPU_QUOTA
    pids_limit: int | None = DEFAULT_PIDS_LIMIT
    oom_score_adj: int | None = None
    extra_hosts: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.container_type not in CONTAINER_TYPES:
            raise ValueError(f"unknown container_type: {self.container_type!r}")

        command = self.command
        if command is None:
            command = tuple(DEFAULT_COMMAND)
        elif isinstance(command, (list, tuple)):
            command = tuple(command)
        object.__setattr__(self, "command", command)

        if self.oom_score_adj is None:
            default = (
                DEFAULT_USER_OOM_SCORE_ADJ
                if self.container_type == "user"
                else DEFAULT_RESOURCE_OOM_SCORE_ADJ
            )
            object.__setattr__(self, "oom_score_adj", default)


@dataclass(frozen=True)
class CreatedContainer:
    """The result of :func:`create_hardened_container`.

    Attributes:
        container: the docker container object returned by ``containers.run``.
        name: the container name.
        container_type: the container type the spec requested.
        lifecycle_class: the lifecycle class the spec requested.
        network_mode: the network mode finally used.
        expected_hardening: the hardening envelope the container was created with.
    """

    container: Any
    name: str
    container_type: str
    lifecycle_class: str
    network_mode: str
    expected_hardening: HardeningRecipe


@dataclass(frozen=True)
class AdmissionContext:
    """The caller-owned context needed to run the admission gate.

    Attributes:
        workspace_id: the workspace the admission request is made for.
        session_id: the owning session, or ``None``.
        permissions: the caller's permission set, or ``None``.
        capabilities: the caller's capabilities, or ``None``.
        session_config: the caller's session configuration, or ``None``.
    """

    workspace_id: str
    session_id: str | None = None
    permissions: Any = None
    capabilities: Any = None
    session_config: Any = None


def create_hardened_container(
    client: Any,
    spec: ContainerCreateSpec,
    *,
    admission: AdmissionContext | None = None,
    record: bool = True,
) -> CreatedContainer:
    """Create one hardened container from *spec* and return its handle.

    The container is created with the spec's hardening envelope applied
    (``cap_drop``, ``security_opt``, ``read_only``, ``user``), the merged
    identity environment, the spec's tmpfs mounts and restart policy.

    When *admission* is provided the admission gate is run first: a
    :class:`~security.admission_gate.Deny` decision raises
    :class:`~security.admission_gate.AdmissionDenied`, and a
    :class:`~security.admission_gate.Transform` decision replaces the spec's
    ``network_mode`` before creation.

    When *record* is true and the spec carries a ``workspace_id``, the creation
    is wrapped in :func:`thoughtmachine.container_record.hook.record_creation`
    so the resulting container is attached to a durable record.

    Args:
        client: a docker client exposing ``containers.run``.
        spec: the container description.
        admission: admission context, or ``None`` to skip the gate.
        record: whether to record the creation against a container record.

    Returns:
        The :class:`CreatedContainer` wrapping the new container.
    """
    # The single hardened create path for EVERY container kind (user, worker,
    # resource, executor), so the identity env is injected here — one choke
    # point instead of one per caller.  The git identity is read from the
    # workspace config (falsy/absent/blank -> None -> nothing injected, which
    # leaves git's own resolution untouched).
    env = merge_container_identity_env(
        spec.environment,
        session_id=spec.session_id,
        workspace_id=spec.workspace_id,
        git_identity=workspace_git_identity(spec.workspace_id),
    )

    if admission is not None:
        admission_spec = ContainerSpec(
            container_type=spec.container_type,
            lifecycle_class=spec.lifecycle_class,
            workspace_id=admission.workspace_id,
            session_id=spec.session_id,
            image=spec.image,
            name=spec.name,
            mem_limit=spec.mem_limit,
            cpu_quota=spec.cpu_quota,
            oom_score_adj=spec.oom_score_adj,
            network_mode=spec.network_mode,
            read_only=spec.hardening.read_only,
        )
        request = AdmissionRequest(
            spec=admission_spec,
            permissions=admission.permissions,
            capabilities=admission.capabilities,
            session_config=admission.session_config,
        )
        decision = admit(request, probes=ClientProbes(client))
        if isinstance(decision, Deny):
            raise AdmissionDenied(decision.code, decision.message)
        if isinstance(decision, Transform):
            spec = replace(spec, network_mode=decision.spec.network_mode)

    if spec.mounts:
        from docker.types import Mount

        mounts = [
            Mount(target=m.target, source=m.source, type=m.type, read_only=m.read_only)
            for m in spec.mounts
        ]
    else:
        mounts = []

    run_labels = dict(spec.labels)

    def _run() -> Any:
        return client.containers.run(
            spec.image,
            list(spec.command),
            detach=True,
            tty=True,
            stdin_open=True,
            name=spec.name,
            cap_drop=list(spec.hardening.cap_drop),
            security_opt=list(spec.hardening.security_opt),
            read_only=spec.hardening.read_only,
            user=spec.hardening.user,
            oom_score_adj=spec.oom_score_adj,
            network_mode=spec.network_mode,
            mem_limit=spec.mem_limit,
            memswap_limit=spec.mem_limit,
            cpu_quota=spec.cpu_quota,
            # docker-py 7.x accepts ``pids_limit``; the spec default is the
            # live ``DEFAULT_PIDS_LIMIT``, so every create carries a real
            # ceiling (``None`` would leave ``HostConfig.PidsLimit`` unset).
            pids_limit=spec.pids_limit,
            tmpfs=dict(spec.tmpfs),
            labels=run_labels,
            environment=env,
            extra_hosts=dict(spec.extra_hosts),
            mounts=mounts,
            restart_policy=docker_restart_policy(spec.lifecycle_class),
        )

    if record and spec.workspace_id is not None:
        with record_creation(
            workspace_id=spec.workspace_id,
            lifecycle_class=spec.lifecycle_class,
            labels=run_labels,
            name=spec.name,
            created_by=agent_created_by(spec.session_id, caller="container_create"),
        ) as handle:
            container = _run()
            handle.attach(container, state=STATE_RUNNING)
    else:
        container = _run()

    return CreatedContainer(
        container=container,
        name=spec.name,
        container_type=spec.container_type,
        lifecycle_class=spec.lifecycle_class,
        network_mode=spec.network_mode,
        expected_hardening=spec.hardening,
    )
