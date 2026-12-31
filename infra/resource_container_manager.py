"""Hidden git resource container manager (defense-in-depth isolation).

``ResourceContainerManager`` owns ONE long-lived, workspace-scoped container
per workspace that runs git operations against the real workspace directory.
It is intentionally INVISIBLE to the agent-facing container tooling.

Security model
--------------
- Hidden from agent tools: the container carries
  ``thoughtmachine.resource=git`` (in addition to the standard
  ``thoughtmachine.workspace_id`` and ``thoughtmachine.container_name``
  labels). ``ContainerManager.list_containers()`` filters by the workspace
  label only, so the resource container WOULD surface — the defense-in-depth
  exclusion diff (see audit report, section A) skips any container whose
  labels contain ``thoughtmachine.resource``. Its name prefix ``tm-res-`` is
  also not matched by the web_ui startup scan (which only matches
  ``agent-exec-``) or by ``docker_executor.verify_container_integrity``.
- Workspace-tied lifecycle (accepted tradeoff): the container carries
  ``thoughtmachine.workspace_id=<ws_id>``, so the module-level
  ``cleanup_workspace()`` WILL stop and remove it when the workspace is
  decommissioned. This is intentional: a git sandbox must never outlive its
  workspace.
- No package volume: unlike ``ContainerManager`` there is no
  ``tm-packages-<ws_id>`` volume and no ``PYTHONUSERBASE`` — the git sandbox
  needs no persistent Python packages, and an extra writable volume would
  widen the attack surface.
- No vault mount: ``~/.thoughtmachine`` (vault, secrets, credentials) is
  NEVER mounted. The hook-isolation test (tests/security/
  test_git_container_sandbox.py) proves a malicious post-commit hook cannot
  read ``/vault/secrets.txt``.
- No docker socket: ``/var/run/docker.sock`` is never mounted, so a
  compromised hook cannot reach the daemon (verified by the sandbox test).
- Network: disabled by default (``network_mode='none'``). The caller may
  resolve a graded mode via ``security_gate.resolve_container_config``;
  anything other than an explicit grant must stay ``'none'``.
- Hardening: identical to ``ContainerManager.start`` /
  ``docker_executor.DockerExecutor._ensure_container`` — ``cap_drop=["ALL"]``,
  ``security_opt=["no-new-privileges:true"]``, read-only rootfs,
  non-root user ``1000:1000``, mem/cpu quotas, tmpfs for ``/tmp`` and
  ``/home/agent``.
- Workspace mount is READ-WRITE: git writes ``.git`` metadata and updates the
  index, so ``read_only=False``. This intentionally DIVERGES from the
  executor's tmpfs-shadowing of ``/workspace/.git``: the resource container's
  purpose is to operate on the REAL git metadata. Blast radius is bounded by
  no network / no socket / no vault / read-only rootfs. One documented extra
  mount: for a git linked worktree (``.git`` is a ``gitdir:`` pointer file)
  the MAIN repository is additionally bind-mounted at its original host path
  so the pointer resolves inside the container (see
  ``_resolve_worktree_main_repo``).

Exec semantics
--------------
``exec()`` runs the command as a raw argv list via ``container.exec_run``
(``cmd=...``, NO ``/bin/sh -c`` wrapper) with a thread+queue timeout guard
mirroring ``ContainerManager.exec``. THREE outcomes:

- success: ``{"exit_code": int, "stdout": str, "stderr": str}``;
- timeout: the in-flight command is terminated, the container is recovered
  IN PLACE (``restart()``, or ``kill()`` + ``start()`` as a fallback) and is
  NEVER removed, and ``TimeoutError`` is raised carrying a
  ``container_payload`` attribute (``timed_out=True``, ``exit_code=-2``,
  ``timeout_seconds``, ``container_id``, ``container_killed``,
  ``container_removed=False``, ``container_restarted``);
- interrupted (the turn was cancelled while the command was in flight): the
  wait returns promptly with a structured payload -- ``status="interrupted"``,
  ``interrupted=True``, ``reason=...``, ``exec="container_exec"``,
  ``container_id``, ``command``, ``elapsed``, plus ``exit_code=None``,
  ``stdout=""``, ``stderr=""`` (the three keys the git tool hard-indexes) and
  ``container_killed=False`` / ``container_removed=False``. The container is
  NOT killed and NOT removed: this is a persistent git sandbox, and the
  command we stopped waiting on may still be running inside it.

``NotFound``/``APIError`` from the
daemon are converted to clear structured results or raised as ``RuntimeError``
with actionable messages (see per-method docstrings).
"""

import hashlib
import logging
import os
import queue
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone

try:
    import docker
    from docker.errors import APIError, ImageNotFound, NotFound
    from docker.types import Mount
    DOCKER_AVAILABLE = True
except ImportError:  # pragma: no cover - environment without docker SDK
    DOCKER_AVAILABLE = False
    docker = None
    APIError = Exception
    ImageNotFound = Exception
    NotFound = Exception
    Mount = None


_LOG = logging.getLogger(__name__)

# Resource image identity. The tm-resource-git resource image is layered on
# top of the workspace runtime image (tm-workspace-runtime:latest) via the
# git resource overlay. Both are auto-built from the VAULT's docker/resource/
# directory — ~/.thoughtmachine/docker/resource/ — which bootstrap seeds from
# the repo's pinned sources (ensure_resource_build_files, MANIFEST.json) and
# which is agent-write-blocked, so the image definitions cannot be tampered
# with from a workspace. The vault is the SINGLE authoritative source: the
# runtime image from default_runtime.Dockerfile + requirements.txt, and the
# overlay from git_overlay.Dockerfile on top of the freshly-ensured runtime
# image. Every auto-built image carries a thoughtmachine.build_hash label
# (sha256 of the exact bytes built) so a stale image — built from older
# sources — is detected and rebuilt on drift.
# Centralized literal defaults (Phase A consolidation). Re-exported here so
# existing importers/tests keep seeing the same names on this module.
from agent.config.defaults import (
    RUNTIME_IMAGE_TAG,
    RESOURCE_IMAGE_TAG,
    RESOURCE_REGISTRY,
    RESOURCE_BUILD_HASH_LABEL,
    CONTAINER_TYPE_LABEL,
    CONTAINER_TYPE_RESOURCE,
    RESOURCE_NAME_LABEL,
    EXEC_TMPFS_OPTIONS,
    host_user,
    _host_ids,
)

# Docker per-container drift predicates (module-level
# ``infra.container_manager._user_drift_axis`` for the user axis, and
# ``_exec_live_isolation`` / ``_exec_network_rank`` for the envelope axis) are
# reused directly here.
# One-way dependency, no import cycle: ``infra.container_manager`` never
# imports this module (it merely references it in comments).
from infra.container_manager import (
    _exec_live_isolation,
    _exec_network_rank,
    _user_drift_axis,
)
from infra.container_destroy_audit import emit_destroy_audit
from thoughtmachine.audit_logger import audit_event

# Global resource images are lifecycle-protected shared infrastructure:
# conservative cleanup/prune NEVER removes them — only an explicit global
# lifecycle operation may remove or rebuild such an image.
GLOBAL_RESOURCE_IMAGES = frozenset({RESOURCE_IMAGE_TAG})


def is_global_resource_image(image_tag):
    """True when ``image_tag`` is a protected global resource image.

    Global resource images (``GLOBAL_RESOURCE_IMAGES``) are shared
    infrastructure: ``cleanup_workspace_resources`` and
    ``prune_unreferenced_resource_images`` remove resource containers only
    and deliberately KEEP these images, because a later workspace would
    otherwise have to rebuild (or run without) the shared resource image.
    Only an explicit global lifecycle operation may remove/rebuild them.
    """
    return image_tag in GLOBAL_RESOURCE_IMAGES

# Build-hash label + build inputs. The repo root is derived from this file's
# location (infra/ -> repo root); the repo-side files below are SEEDS only —
# the vault's docker/resource/ copy is the single authoritative build source
# (tests monkeypatch the module-level VAULT_* constants to a tmp vault).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_REQUIREMENTS = os.path.join(_REPO_ROOT, "requirements.txt")
REPO_RUNTIME_DOCKERFILE = os.path.join(
    _REPO_ROOT, "resources", "default_dockerfile.txt"
)
GIT_OVERLAY_DOCKERFILE = os.path.join(
    _REPO_ROOT, "resources", "git_resource_overlay_dockerfile.txt"
)


def _resolve_vault_root() -> str:
    """Return the vault root: THOUGHTMACHINE_VAULT_ROOT env or ~/.thoughtmachine.

    Mirrors ``thoughtmachine.vault.vault_root()`` without importing that
    module, so this module stays importable in stripped-down environments.
    """
    override = os.environ.get("THOUGHTMACHINE_VAULT_ROOT")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".thoughtmachine")


# VAULT-authoritative build inputs. The vault's docker/resource/ directory is
# the SINGLE source for resource-image builds: bootstrap seeds it
# (ensure_resource_build_files, MANIFEST.json) and the agent cannot write it.
VAULT_RESOURCE_DIR = os.path.join(_resolve_vault_root(), "docker", "resource")
VAULT_REQUIREMENTS = os.path.join(VAULT_RESOURCE_DIR, "requirements.txt")
VAULT_RUNTIME_DOCKERFILE = os.path.join(
    VAULT_RESOURCE_DIR, "default_runtime.Dockerfile"
)
VAULT_OVERLAY_DOCKERFILE = os.path.join(
    VAULT_RESOURCE_DIR, "git_overlay.Dockerfile"
)

# Manual build fallback (two steps): first the runtime base image, then the
# git resource overlay on top of it — both from the VAULT build directory
# (the context must contain requirements.txt for the runtime stage's COPY).
GIT_OVERLAY_BUILD_CMD = (
    f"docker build -t {RUNTIME_IMAGE_TAG} -f {VAULT_RUNTIME_DOCKERFILE} "
    f"{VAULT_RESOURCE_DIR}\n"
    f"docker build -t {RESOURCE_IMAGE_TAG} "
    f"-f {VAULT_OVERLAY_DOCKERFILE} "
    f"--build-arg BASE_IMAGE={RUNTIME_IMAGE_TAG} {VAULT_RESOURCE_DIR}"
)
RESOURCE_IMAGE_BUILD_CMD = GIT_OVERLAY_BUILD_CMD

from infra.container_env import merge_container_identity_env, workspace_git_identity
from infra.container_create import (
    ContainerCreateSpec,
    HardeningRecipe as _HardeningRecipe,
    MountSpec,
    _expected_hardening_recipe,
    _hardening_conformance,
    create_hardened_container,
)
from thoughtmachine.container_record import (
    LIFECYCLE_RESOURCE,
    RESOURCE_NAME_PREFIX,
    STATE_RUNNING,
    docker_restart_policy,
)
from thoughtmachine.container_record import RESOURCE_LABEL as _SHARED_RESOURCE_LABEL
from thoughtmachine.container_record.hook import agent_created_by, record_creation

# Module-level image-readiness cache + single-flight lock. Only SUCCESS is
# cached (_RESOURCE_IMAGE_READY=True); a failed check/build is retried on the
# next call.
_RESOURCE_IMAGE_READY = False
_RESOURCE_IMAGE_LOCK = threading.Lock()

# A Docker-layer failure means the cached image may no longer be usable (the
# image was pruned/replaced underneath us, or its container cannot be created
# from it). Those reasons drop the readiness cache so the next call re-checks
# and, if needed, rebuilds the image instead of trusting a stale True.
# Policy / unknown-resource / timeout failures say nothing about the image, so
# they keep the cache.
_DOCKER_LAYER_FAILURE_REASONS = frozenset(
    {"build_failed", "container_create_failed", "fallback_used", "provisioning_error"}
)


def _invalidate_resource_image_cache(reason):
    """Drop the image-readiness cache after a Docker-layer failure.

    Only logs when the cache actually held a warm ``True`` verdict: a failure
    while the cache is already cold is the expected retry path, not news.
    """
    global _RESOURCE_IMAGE_READY
    was_warm = _RESOURCE_IMAGE_READY
    _RESOURCE_IMAGE_READY = False
    if was_warm:
        _LOG.warning(
            "resource image readiness cache invalidated (reason=%s); the next "
            "ensure_resource call will re-check the image",
            reason,
        )


def _hash_resource_bytes(requirements_bytes, dockerfile_bytes) -> str:
    """Deterministic sha256 (hex) over the exact bytes that get built."""
    digest = hashlib.sha256()
    digest.update(requirements_bytes)
    digest.update(b"\n")
    digest.update(dockerfile_bytes)
    return digest.hexdigest()


def compute_resource_build_hash(requirements_path, dockerfile_path) -> str:
    """sha256 (hex) over ``requirements bytes + b'\\n' + dockerfile bytes``.

    Deterministic and pure (no docker): this is the build hash of the
    WORKSPACE RUNTIME image (``tm-workspace-runtime:latest``), used both to
    tag it with the ``thoughtmachine.build_hash`` label and to detect drift
    between an existing local image and the current vault build sources.

    Args:
        requirements_path: Path to the pinned ``requirements.txt``
            (vault copy).
        dockerfile_path: Path to the runtime Dockerfile source
            (``default_runtime.Dockerfile``).

    Returns:
        str: 64-char hex digest.
    """
    with open(requirements_path, "rb") as fh:
        requirements_bytes = fh.read()
    with open(dockerfile_path, "rb") as fh:
        dockerfile_bytes = fh.read()
    return _hash_resource_bytes(requirements_bytes, dockerfile_bytes)


def _hash_overlay_bytes(
    requirements_bytes,
    runtime_dockerfile_bytes,
    overlay_dockerfile_bytes,
    runtime_image_id_bytes,
) -> str:
    """Deterministic sha256 (hex) over the exact bytes the overlay is built from."""
    digest = hashlib.sha256()
    digest.update(requirements_bytes)
    digest.update(b"\n")
    digest.update(runtime_dockerfile_bytes)
    digest.update(b"\n")
    digest.update(overlay_dockerfile_bytes)
    digest.update(b"\n")
    digest.update(runtime_image_id_bytes)
    return digest.hexdigest()


def compute_git_overlay_build_hash(
    requirements_path, runtime_dockerfile_path, overlay_dockerfile_path, runtime_image_id
) -> str:
    """sha256 (hex) over requirements + runtime dockerfile + overlay dockerfile
    + runtime image id bytes.

    Deterministic and pure (no docker): the build hash of the git resource
    overlay image (``tm-resource-git``). It covers BOTH the runtime base
    (``requirements.txt`` + ``default_runtime.Dockerfile``) AND the
    overlay dockerfile AND the exact id of the runtime image the overlay is
    built on, so any change to the base sources — or a rebuilt runtime image
    — forces the overlay to rebuild.

    Args:
        requirements_path: Path to the pinned ``requirements.txt`` (vault copy).
        runtime_dockerfile_path: Path to the runtime Dockerfile source
            (``default_runtime.Dockerfile``).
        overlay_dockerfile_path: Path to the git overlay Dockerfile source
            (``git_overlay.Dockerfile``).
        runtime_image_id: Full image id (e.g. ``sha256:...``) of the
            freshly-ensured ``tm-workspace-runtime:latest`` image.

    Returns:
        str: 64-char hex digest.
    """
    with open(requirements_path, "rb") as fh:
        requirements_bytes = fh.read()
    with open(runtime_dockerfile_path, "rb") as fh:
        runtime_dockerfile_bytes = fh.read()
    with open(overlay_dockerfile_path, "rb") as fh:
        overlay_dockerfile_bytes = fh.read()
    return _hash_overlay_bytes(
        requirements_bytes,
        runtime_dockerfile_bytes,
        overlay_dockerfile_bytes,
        runtime_image_id.encode("utf-8"),
    )


def _resolve_vault_build_source(path):
    """Resolve a vault build source, or None when it escapes the vault directory.

    Resource-image builds must read ONLY from the vault's
    ``docker/resource`` directory (``VAULT_RESOURCE_DIR``). This helper
    realpaths ``path`` and rejects anything that resolves outside that
    directory (e.g. a tampered module constant or symlink), so a build can
    never ingest files from elsewhere on the host. Missing files are left to
    the caller's ``open()`` (OSError -> logged None), mirroring the legacy
    behavior.

    Returns:
        str: realpath of ``path`` when it is inside ``VAULT_RESOURCE_DIR``,
        else None (already logged).
    """
    resolved = os.path.realpath(str(path))
    base = os.path.realpath(VAULT_RESOURCE_DIR)
    try:
        within = os.path.commonpath([resolved, base]) == base
    except ValueError:  # pragma: no cover - different drives (windows)
        within = False
    if not within:
        _LOG.warning(
            "Refusing to use resource image build source outside the vault "
            "build directory (%s): %s",
            VAULT_RESOURCE_DIR,
            path,
        )
        return None
    return resolved


def _prepare_resource_build_context():
    """Stage the RUNTIME image build sources into a fresh temp directory.

    Copies ``<vault>/docker/resource/requirements.txt`` -> ``<tmp>/requirements.txt``
    and ``<vault>/docker/resource/default_runtime.Dockerfile`` ->
    ``<tmp>/Dockerfile`` so the docker build context contains ONLY the pinned
    sources (never the whole vault or repo). The runtime build hash is
    computed from the same bytes that are copied. (The git overlay is staged
    separately by ``_prepare_git_overlay_build_context``.)

    Returns:
        (context_dir: str, build_hash: str) on success, or None when the
        vault sources are missing/unreadable (already logged).
    """
    requirements_path = _resolve_vault_build_source(VAULT_REQUIREMENTS)
    dockerfile_path = _resolve_vault_build_source(VAULT_RUNTIME_DOCKERFILE)
    if requirements_path is None or dockerfile_path is None:
        _LOG.warning(
            "Cannot stage resource image build sources (%s, %s): a source "
            "resolved outside the vault build directory %s. Seed the vault "
            "by running 'python -m thoughtmachine.bootstrap' "
            "(or ensure_user_defaults()).",
            VAULT_REQUIREMENTS,
            VAULT_RUNTIME_DOCKERFILE,
            VAULT_RESOURCE_DIR,
        )
        return None
    try:
        with open(requirements_path, "rb") as fh:
            requirements_bytes = fh.read()
        with open(dockerfile_path, "rb") as fh:
            dockerfile_bytes = fh.read()
    except OSError as exc:
        _LOG.warning(
            "Cannot read resource image build sources (%s, %s): %s. "
            "Seed the vault by running 'python -m thoughtmachine.bootstrap' "
            "(or ensure_user_defaults()).",
            VAULT_REQUIREMENTS,
            VAULT_RUNTIME_DOCKERFILE,
            exc,
        )
        return None
    build_hash = _hash_resource_bytes(requirements_bytes, dockerfile_bytes)
    context_dir = tempfile.mkdtemp(prefix="tm-resource-build-")
    try:
        with open(os.path.join(context_dir, "requirements.txt"), "wb") as fh:
            fh.write(requirements_bytes)
        with open(os.path.join(context_dir, "Dockerfile"), "wb") as fh:
            fh.write(dockerfile_bytes)
    except OSError as exc:
        shutil.rmtree(context_dir, ignore_errors=True)
        _LOG.warning(
            "Failed to stage resource image build context: %s",
            exc,
        )
        return None
    return context_dir, build_hash


def _prepare_git_overlay_build_context():
    """Stage ONLY the git overlay Dockerfile into a fresh temp directory.

    The overlay build context contains a single ``Dockerfile`` (a copy of
    ``<vault>/docker/resource/git_overlay.Dockerfile``); the runtime base
    image is passed via ``--build-arg BASE_IMAGE=...`` at build time, so no
    other files are needed.

    Returns:
        str: context dir on success, or None when the overlay dockerfile is
        missing/unreadable (already logged).
    """
    overlay_dockerfile_path = _resolve_vault_build_source(VAULT_OVERLAY_DOCKERFILE)
    if overlay_dockerfile_path is None:
        _LOG.warning(
            "Cannot stage git overlay dockerfile %s: it resolved outside the "
            "vault build directory %s. Seed the vault by running "
            "'python -m thoughtmachine.bootstrap' (or ensure_user_defaults()).",
            VAULT_OVERLAY_DOCKERFILE,
            VAULT_RESOURCE_DIR,
        )
        return None
    try:
        with open(overlay_dockerfile_path, "rb") as fh:
            overlay_bytes = fh.read()
    except OSError as exc:
        _LOG.warning(
            "Cannot read git overlay dockerfile %s: %s. "
            "Seed the vault by running 'python -m thoughtmachine.bootstrap' "
            "(or ensure_user_defaults()).",
            VAULT_OVERLAY_DOCKERFILE,
            exc,
        )
        return None
    context_dir = tempfile.mkdtemp(prefix="tm-resource-build-")
    try:
        with open(os.path.join(context_dir, "Dockerfile"), "wb") as fh:
            fh.write(overlay_bytes)
    except OSError as exc:
        shutil.rmtree(context_dir, ignore_errors=True)
        _LOG.warning(
            "Failed to stage git overlay build context: %s",
            exc,
        )
        return None
    return context_dir


def _check_resource_image(client, build_hash, image_tag=RESOURCE_IMAGE_TAG) -> bool:
    """True when the local image ``image_tag`` exists AND its hash label matches.

    A missing image, or an image with a missing/mismatched
    ``thoughtmachine.build_hash`` label (drift), returns False so the caller
    rebuilds. Real daemon errors propagate (callers log and bail).

    Args:
        client: docker client with ``images.get``.
        build_hash: expected hash of the current vault build sources.
        image_tag: image tag to check (runtime base or git resource overlay).

    Returns:
        bool
    """
    try:
        image = client.images.get(image_tag)
    except ImageNotFound:
        return False
    labels = getattr(image, "labels", None) or {}
    return labels.get(RESOURCE_BUILD_HASH_LABEL) == build_hash


def _runtime_and_overlay_ready(client, runtime_hash) -> bool:
    """Read-only fast check that BOTH resource images are present and current.

    The git resource overlay's expected build hash depends on the id of the
    runtime image it is built on, so the runtime image is inspected first and
    the overlay hash is derived from its (full) image id.

    Returns:
        bool: True when both images exist with matching build-hash labels.
            Real daemon errors propagate (callers log and bail).
    """
    if not _check_resource_image(client, runtime_hash, RUNTIME_IMAGE_TAG):
        return False
    runtime_image_id = client.images.get(RUNTIME_IMAGE_TAG).id
    overlay_hash = compute_git_overlay_build_hash(
        VAULT_REQUIREMENTS,
        VAULT_RUNTIME_DOCKERFILE,
        VAULT_OVERLAY_DOCKERFILE,
        runtime_image_id,
    )
    return _check_resource_image(client, overlay_hash, RESOURCE_IMAGE_TAG)


def report_vault_seed_divergence() -> list[str]:
    """Report whether the vault's resource build files differ from the repo seeds.

    The vault (``~/.thoughtmachine/docker/resource/``) is AUTHORITATIVE for
    resource-image builds; the repo ``resources/`` files are only seeds. This
    helper compares the vault copies against the repo seeds and returns a list
    of divergence labels (empty when they match). It only REPORTS — it never
    copies or rebuilds, so a stale vault is left intact and images are built
    from whatever the vault currently contains. Refreshing the vault is the
    operator's job: ``python -m thoughtmachine.bootstrap`` (or
    ``ensure_user_defaults()``) — note the vault files are ``never_overwrite``
    trust anchors, so a refresh requires removing them first.

    Returns:
        list[str]: labels of diverged/missing vault files (e.g.
            ``["requirements.txt"]``), or ``[]`` when the vault matches the
            repo seeds. Missing vault files are reported as ``"<name> (missing)"``.
    """
    pairs = (
        ("requirements.txt", VAULT_REQUIREMENTS, REPO_REQUIREMENTS),
        (
            "default_runtime.Dockerfile",
            VAULT_RUNTIME_DOCKERFILE,
            REPO_RUNTIME_DOCKERFILE,
        ),
        ("git_overlay.Dockerfile", VAULT_OVERLAY_DOCKERFILE, GIT_OVERLAY_DOCKERFILE),
    )
    diverged = []
    for label, vault_path, repo_path in pairs:
        try:
            with open(vault_path, "rb") as fh:
                vault_bytes = fh.read()
        except OSError:
            diverged.append(f"{label} (missing)")
            continue
        try:
            with open(repo_path, "rb") as fh:
                repo_bytes = fh.read()
        except OSError:
            continue
        if vault_bytes != repo_bytes:
            diverged.append(label)
    if diverged:
        _LOG.warning(
            "vault-vs-repo-seed divergence: %s; vault is authoritative — "
            "NOT rebuilding from repo sources; to refresh the vault copy run "
            "'python -m thoughtmachine.bootstrap' (or ensure_user_defaults())",
            ", ".join(diverged),
        )
    return diverged


def _ensure_resource_image() -> bool:
    """Ensure the git resource overlay image exists and matches vault sources.

    Two-stage architecture:
      Stage 1 — ``tm-workspace-runtime:latest``: the dependency-only runtime
        base image, built from the VAULT's pinned sources
        (``~/.thoughtmachine/docker/resource/requirements.txt`` +
        ``default_runtime.Dockerfile``, staged into a temp build context) and
        tagged with a ``thoughtmachine.build_hash`` label (sha256 of the exact
        bytes built).
      Stage 2 — ``tm-resource-git``: the git resource overlay, built from
        ``~/.thoughtmachine/docker/resource/git_overlay.Dockerfile`` on top of
        the freshly-ensured runtime image (``--build-arg BASE_IMAGE=...``).
        Its build-hash label covers requirements + runtime dockerfile + overlay
        dockerfile + the runtime image id, so a rebuilt runtime image forces
        the overlay to rebuild.

    The vault is the SINGLE authoritative source: builds NEVER read the repo
    directly. A vault-vs-repo seed divergence is reported (see
    ``report_vault_seed_divergence``) but never acted upon — a stale vault
    simply means the images are built from the vault's current bytes.

    Drift detection is STRICT: the overlay is ready only when its
    ``thoughtmachine.build_hash`` label equals the freshly-computed overlay
    hash. A legacy unified ``tm-resource-git`` (labeled with only the runtime
    hash) is treated as stale and rebuilt from the overlay.

    Single-flight: concurrent callers serialize on ``_RESOURCE_IMAGE_LOCK``
    (double-checked — both images are re-checked inside the lock before any
    build). Success is cached in ``_RESOURCE_IMAGE_READY``; failures are never
    cached so the next call retries. NEVER raises — failures are logged (with
    the manual ``docker build`` commands) and reported as ``False``.

    Returns:
        bool: True when both images are available and current, False otherwise.
    """
    global _RESOURCE_IMAGE_READY
    if _RESOURCE_IMAGE_READY:
        return True
    if docker is None:
        _LOG.warning(
            "Docker SDK unavailable — cannot ensure resource images %s / %s. "
            "Build them manually:\n%s",
            RUNTIME_IMAGE_TAG,
            RESOURCE_IMAGE_TAG,
            RESOURCE_IMAGE_BUILD_CMD,
        )
        return False
    try:
        client = docker.from_env()
    except Exception as exc:
        _LOG.warning(
            "Cannot reach the Docker daemon to ensure resource images %s / %s: %s. "
            "Build them manually:\n%s",
            RUNTIME_IMAGE_TAG,
            RESOURCE_IMAGE_TAG,
            exc,
            RESOURCE_IMAGE_BUILD_CMD,
        )
        return False
    runtime_prepared = _prepare_resource_build_context()
    if runtime_prepared is None:
        return False
    runtime_context_dir, runtime_hash = runtime_prepared
    try:
        # Fast existence + drift check (no lock): both images ready.
        try:
            if _runtime_and_overlay_ready(client, runtime_hash):
                _RESOURCE_IMAGE_READY = True
                return True
        except Exception as exc:
            _LOG.warning(
                "Failed to check for resource images %s / %s: %s. "
                "Build them manually:\n%s",
                RUNTIME_IMAGE_TAG,
                RESOURCE_IMAGE_TAG,
                exc,
                RESOURCE_IMAGE_BUILD_CMD,
            )
            return False
        # Something missing or stale — build from the vault sources,
        # single-flight. Report (but never act on) any vault-vs-repo seed
        # divergence first: the vault is authoritative.
        report_vault_seed_divergence()
        with _RESOURCE_IMAGE_LOCK:
            if _RESOURCE_IMAGE_READY:
                return True
            try:
                if _runtime_and_overlay_ready(client, runtime_hash):
                    _RESOURCE_IMAGE_READY = True
                    return True
            except Exception as exc:
                _LOG.warning(
                    "Failed to re-check for resource images %s / %s: %s. "
                    "Build them manually:\n%s",
                    RUNTIME_IMAGE_TAG,
                    RESOURCE_IMAGE_TAG,
                    exc,
                    RESOURCE_IMAGE_BUILD_CMD,
                )
                return False
            try:
                # Stage 1 — the workspace runtime base image.
                if not _check_resource_image(client, runtime_hash, RUNTIME_IMAGE_TAG):
                    _LOG.info(
                        "Runtime image %s missing or stale (expected build hash %s) "
                        "— building from vault sources",
                        RUNTIME_IMAGE_TAG,
                        runtime_hash,
                    )
                    _, runtime_build_log = client.images.build(
                        path=runtime_context_dir,
                        dockerfile="Dockerfile",
                        tag=RUNTIME_IMAGE_TAG,
                        rm=True,
                        labels={RESOURCE_BUILD_HASH_LABEL: runtime_hash},
                    )
                    try:
                        for entry in runtime_build_log:
                            _LOG.debug("runtime image build: %s", entry)
                    except Exception:
                        pass  # noisy build-log stream must never fail the build path
                runtime_image_id = client.images.get(RUNTIME_IMAGE_TAG).id
                overlay_hash = compute_git_overlay_build_hash(
                    VAULT_REQUIREMENTS,
                    VAULT_RUNTIME_DOCKERFILE,
                    VAULT_OVERLAY_DOCKERFILE,
                    runtime_image_id,
                )
                overlay_context_dir = _prepare_git_overlay_build_context()
                if overlay_context_dir is None:
                    return False
                try:
                    # Stage 2 — the git resource overlay on top of the runtime.
                    if not _check_resource_image(client, overlay_hash, RESOURCE_IMAGE_TAG):
                        _LOG.info(
                            "Resource image %s missing or stale "
                            "(expected build hash %s) — building overlay on %s",
                            RESOURCE_IMAGE_TAG,
                            overlay_hash,
                            RUNTIME_IMAGE_TAG,
                        )
                        _, overlay_build_log = client.images.build(
                            path=overlay_context_dir,
                            dockerfile="Dockerfile",
                            tag=RESOURCE_IMAGE_TAG,
                            rm=True,
                            buildargs={"BASE_IMAGE": RUNTIME_IMAGE_TAG},
                            labels={RESOURCE_BUILD_HASH_LABEL: overlay_hash},
                        )
                        try:
                            for entry in overlay_build_log:
                                _LOG.debug("resource overlay build: %s", entry)
                        except Exception:
                            pass  # noisy build-log stream must never fail the build path
                    _LOG.info(
                        "Resource image %s ready (overlay of %s, build hash %s)",
                        RESOURCE_IMAGE_TAG,
                        RUNTIME_IMAGE_TAG,
                        overlay_hash,
                    )
                    _RESOURCE_IMAGE_READY = True
                    return True
                finally:
                    shutil.rmtree(overlay_context_dir, ignore_errors=True)
            except Exception as exc:
                _LOG.warning(
                    "Failed to build resource image %s from vault sources: %s. "
                    "Build them manually:\n%s",
                    RESOURCE_IMAGE_TAG,
                    exc,
                    RESOURCE_IMAGE_BUILD_CMD,
                )
                return False
    finally:
        # The staged context is consumed by the build (or unneeded on the
        # fast paths); always clean it up.
        shutil.rmtree(runtime_context_dir, ignore_errors=True)


def is_resource_image_available() -> bool:
    """True when the ``tm-resource-git`` image exists locally.

    Existence-only by design: this is a cheap check for tooling and must not
    trigger a build. Content correctness (build-hash drift vs the current vault
    sources) is ``_ensure_resource_image``'s job — call that when the image
    must actually be used. Shares the cached success state with
    ``_ensure_resource_image``; never raises — returns False when Docker is
    unreachable or the image is missing.
    """
    if _RESOURCE_IMAGE_READY:
        return True
    if docker is None:
        return False
    try:
        docker.from_env().images.get(RESOURCE_IMAGE_TAG)
        return True
    except Exception:
        return False


def _resolve_worktree_main_repo(workspace_path, vault_root=None):
    """Resolve the MAIN repository of a git linked worktree, or None.

    A linked worktree's ``.git`` is a FILE containing a ``gitdir: <path>``
    pointer into the main repository (``<main>/.git/worktrees/<name>``).
    The resource container bind-mounts only the workspace at ``/workspace``,
    so git inside the container cannot resolve the host-only pointer and
    fails with "Not a git repository". This helper validates the pointer
    and returns the main repository root when an extra bind mount is
    warranted, so ``ensure_container()`` can mount it at its original host
    path (making the pointer resolve inside the container).

    Returns None for: regular repositories (``.git`` is a directory),
    missing/malformed ``.git`` files, submodule-style gitdirs (under
    ``.git/modules/...``), missing targets, main repos that are not real
    git directories, filesystem roots, and pointers into the vault or into
    the workspace itself (already covered by the ``/workspace`` bind).

    Args:
        workspace_path: Host path of the workspace (str or os.PathLike).
        vault_root: Vault root that must NEVER be mounted; defaults to
            ``~/.thoughtmachine``.

    Returns:
        str or None: absolute host path of the main repository, or None.
    """
    if vault_root is None:
        vault_root = _resolve_vault_root()

    dot_git = os.path.join(str(workspace_path), ".git")
    if not os.path.isfile(dot_git):
        return None
    try:
        with open(dot_git, "r", encoding="utf-8") as fh:
            content = fh.read()
    except OSError:
        return None

    lines = content.splitlines()
    if not lines:
        return None
    first = lines[0].strip()
    if not first.startswith("gitdir:"):
        return None
    target = first[len("gitdir:"):].strip()
    if not target:
        return None

    target = os.path.expanduser(target)
    if not os.path.isabs(target):
        # git resolves relative gitdir pointers against the .git file's dir.
        target = os.path.join(str(workspace_path), target)
    gitdir = os.path.realpath(target)

    # Linked-worktree gitdir shape: <main>/.git/worktrees/<name>. Anything
    # else (plain repo, submodule modules/<name>, relocated repo) is not a
    # linked worktree and gets no extra mount.
    if os.path.basename(os.path.dirname(gitdir)) != "worktrees":
        return None
    if not os.path.isdir(gitdir):
        return None

    # <main>/.git/worktrees/<name> -- three parents up is the main repo.
    main_root = os.path.dirname(os.path.dirname(os.path.dirname(gitdir)))
    main_dot_git = os.path.join(main_root, ".git")
    if not os.path.isdir(main_dot_git):
        return None
    # Must actually look like a git dir (HEAD / objects / refs present).
    if not any(
        os.path.exists(os.path.join(main_dot_git, part))
        for part in ("HEAD", "objects", "refs")
    ):
        return None

    mr = os.path.realpath(main_root)
    ws = os.path.realpath(str(workspace_path))
    # Already covered by the /workspace bind — never double-mount.
    if mr == ws or _path_is_within(mr, ws):
        return None
    # Filesystem root — never mount that.
    if os.path.dirname(mr) == mr:
        return None
    # The vault (secrets, credentials) is NEVER mounted.
    if _path_is_within(mr, vault_root):
        return None
    return mr


def _path_is_within(path, parent):
    """True when ``path`` equals or is nested inside ``parent`` (abs paths)."""
    p = os.path.realpath(str(path))
    base = os.path.realpath(str(parent))
    if not base:
        return False
    try:
        return os.path.commonpath([p, base]) == base
    except ValueError:  # pragma: no cover - different drives (windows)
        return False


class _ResourceContainerHandle:
    """Minimal container handle for the registry create path.

    The registry facade returns ``{"id": ...}`` dicts; this shim gives them
    the same ``.id`` surface as docker container objects so callers are
    uniform. ``__slots__`` keeps it lightweight.
    """

    __slots__ = ("id",)

    def __init__(self, container_id):
        self.id = container_id


class ResourceContainerManager:
    """Owns the hidden git resource container for ONE workspace.

    Args:
        workspace_id: The workspace id (str) the container is scoped to.
            Carried in the ``thoughtmachine.workspace_id`` label so
            ``cleanup_workspace()`` sweeps it on decommission.
        workspace_path: Host path bind-mounted (rw) at ``/workspace``.
        network_mode: Docker network mode for the container ('none' default).
            The caller should resolve this from
            ``security_gate.resolve_container_config``; anything other
            than an explicit grant must stay 'none'.
        image: Image to run. Default 'tm-resource-git' — the git resource
            overlay image, auto-built in two stages from the VAULT's pinned
            sources (``~/.thoughtmachine/docker/resource/``, seeded by
            bootstrap and agent-write-blocked, so the image definition cannot
            be tampered with from a workspace): first the workspace runtime
            base ``tm-workspace-runtime:latest`` from ``requirements.txt`` +
            ``default_runtime.Dockerfile``, then the overlay from
            ``git_overlay.Dockerfile`` via
            ``--build-arg BASE_IMAGE=tm-workspace-runtime:latest``. Every
            auto-built image carries a ``thoughtmachine.build_hash`` label so
            a stale image is rebuilt on drift. Manual fallback::

                docker build -t tm-workspace-runtime:latest -f ~/.thoughtmachine/docker/resource/default_runtime.Dockerfile ~/.thoughtmachine/docker/resource
                docker build -t tm-resource-git -f ~/.thoughtmachine/docker/resource/git_overlay.Dockerfile --build-arg BASE_IMAGE=tm-workspace-runtime:latest ~/.thoughtmachine/docker/resource
        vault_root: Reserved for future audit/config use; NEVER mounted into
            the container.
        session_config: Optional session config dict.
        session_id: Optional session id the resource container is registered
            under (registry bookkeeping only).
        session_permissions: Optional session/workspace permissions dict.
            When supplied, ``ensure_resource`` consults
            ``security_gate.resolve_container_config`` and reports the
            resource as 'unavailable' when the effective container grant is
            False (hard deny). When None, the caller gates container usage
            itself (mirror of ``network_mode`` gating).
    """

    # Resource marker label: any value of ``thoughtmachine.resource`` marks a
    # container as hidden infrastructure (excluded from agent-facing listing).
    # Single-sourced from :data:`thoughtmachine.container_record.RESOURCE_LABEL`
    # (imported above as the private alias ``_SHARED_RESOURCE_LABEL``).
    RESOURCE_LABEL = _SHARED_RESOURCE_LABEL
    RESOURCE_KIND = "git"
    CONTAINER_NAME_LABEL = "thoughtmachine.container_name"
    WORKSPACE_LABEL = "thoughtmachine.workspace_id"

    def __init__(
        self,
        workspace_id,
        workspace_path,
        network_mode="none",
        image=RESOURCE_IMAGE_TAG,
        vault_root=None,
        session_config=None,
        session_id=None,
        session_permissions=None,
    ):
        if docker is None:
            raise RuntimeError(
                "Docker Python SDK not installed. Install with 'pip install docker'."
            )
        self.workspace_id = str(workspace_id)
        self.workspace_path = os.path.abspath(str(workspace_path)).rstrip("/")
        self.network_mode = network_mode or "none"
        self.image = image
        self.vault_root = vault_root
        self.session_config = session_config
        self.session_id = session_id
        self.session_permissions = session_permissions or {}
        # Fixed quotas (mirror the agent-tool defaults; not constructor params
        # by design — the git sandbox is a fixed-shape resource).
        self.mem_limit = "512m"
        self.cpu_quota = 50000
        self.client = docker.from_env()

    # ------------------------------------------------------------------ names
    @property
    def container_name(self):
        """Deterministic name: ``tm-res-<sha256(workspace_path)[:12]>-git``.

        ``tm-res-`` deliberately avoids the ``agent-exec-`` prefix that the
        web_ui startup scan and ``verify_container_integrity`` match, so the
        resource container is never swept or integrity-checked by the legacy
        executor paths.
        """
        ws_hash = hashlib.sha256(self.workspace_path.encode("utf-8")).hexdigest()[:12]
        return f"{RESOURCE_NAME_PREFIX}{ws_hash}-git"

    def _expected_resource_env_keys(self):
        """The env KEY NAMES the create path stamps on a resource container.

        Derived from the SAME two seam calls ``_create_resource_container`` ->
        ``create_hardened_container`` actually perform: first the identity env
        (session/workspace ids), then the merge that adds the workspace
        git-identity ``GIT_*`` keys.  Using the same calls means a freshly
        created resource container can never be stale on the ENV-KEY axis.
        KEY NAMES ONLY -- values are never read, returned or logged.
        """
        identity_env = merge_container_identity_env(
            None,
            session_id=self.session_id,
            workspace_id=self.workspace_id,
        )
        merged = merge_container_identity_env(
            identity_env,
            session_id=self.session_id,
            workspace_id=self.workspace_id,
            git_identity=workspace_git_identity(self.workspace_id),
        )
        return set(merged)

    def _image_env_keys(self):
        """``(keys, readable)`` for the resource IMAGE's declared env keys.

        A live container's ``Config.Env`` is the IMAGE's ``ENV`` keys PLUS the
        keys the create path passes, so the expected key set for the ENV-KEY
        drift axis must include the image's.  Read from the same image object
        the drift check already resolves (``images.get(self.image or
        RESOURCE_IMAGE_TAG)`` -- ``self.image`` is what the create path passes),
        KEY NAMES ONLY (never values).

        Returns ``(set(), False)`` when the image attrs cannot be read; the
        caller treats that as UNVERIFIABLE and fails closed (stale).
        """
        try:
            image = self.client.images.get(self.image or RESOURCE_IMAGE_TAG)
            attrs = getattr(image, "attrs", None)
            if not isinstance(attrs, dict):
                return set(), False
            config = attrs.get("Config")
            if not isinstance(config, dict):
                return set(), False
            env = config.get("Env")
            if not isinstance(env, (list, tuple)):
                return set(), False
            keys = set()
            for entry in env:
                if not isinstance(entry, str):
                    continue
                key = entry.split("=", 1)[0]
                if key:
                    keys.add(key)
            return keys, True
        except Exception as exc:
            _LOG.warning("Failed to read resource image env keys: %s", exc)
            return set(), False

    def _labels(self, name=None):
        """Labels applied to the container at create time."""
        return {
            self.WORKSPACE_LABEL: self.workspace_id,
            self.RESOURCE_LABEL: self.RESOURCE_KIND,
            self.CONTAINER_NAME_LABEL: name or self.container_name,
            CONTAINER_TYPE_LABEL: CONTAINER_TYPE_RESOURCE,
            RESOURCE_NAME_LABEL: self.RESOURCE_KIND,
        }

    # ------------------------------------------------------------ lifecycle
    def ensure_container(self):
        """Ensure the git resource container exists and is running.

        Reuse: lists containers by the ``thoughtmachine.workspace_id`` label
        and reuses one whose ``thoughtmachine.container_name`` label (or
        docker name) matches ours; a stopped match is (re)started. Otherwise
        creates a fresh container with the full hardening set.

        Raises:
            RuntimeError: if the docker SDK is unavailable, the image is
                missing (with build instructions), or creation fails.

        Returns:
            str: the container id (full id).
        """
        # The image is required even for the reuse path; auto-build it (from
        # the vault's docker/resource sources) when it is missing.
        if not _ensure_resource_image():
            raise RuntimeError(
                f"Resource image '{RESOURCE_IMAGE_TAG}' is not available "
                f"(auto-build failed or Docker unreachable). "
                f"Build it manually: {RESOURCE_IMAGE_BUILD_CMD}"
            )

        name = self.container_name
        container = self._find_resource_container(name)
        if container is not None and (
            (container.labels or {}).get(self.RESOURCE_LABEL)
            == self.RESOURCE_KIND
        ):
            if container.status != "running":
                container.start()
            return container.id

        return self._create_resource_container(name).id

    def _find_resource_container(self, name=None):
        """Find the container matching ``name`` (label or docker name).

        Lists containers by the ``thoughtmachine.workspace_id`` label and
        returns the FIRST one whose ``thoughtmachine.container_name`` label
        (or docker name) equals ``name`` (defaults to ``self.container_name``).
        NO kind filter — callers decide: ``ensure_container`` reuses only
        ``RESOURCE_KIND`` matches; ``ensure_resource`` treats a wrong-kind
        container as stale (removes and recreates it).

        Returns:
            object or None: the container, or None when absent.
        """
        name = name or self.container_name
        try:
            candidates = self.client.containers.list(
                all=True,
                filters={"label": f"{self.WORKSPACE_LABEL}={self.workspace_id}"},
            )
        except Exception:
            return None
        for container in candidates:
            labels = container.labels or {}
            if (
                labels.get(self.CONTAINER_NAME_LABEL) == name
                or container.name == name
            ):
                return container
        return None

    def _create_resource_container(self, name=None):
        """Create a fresh hardened resource container (no reuse logic).

        Builds the workspace bind mount (rw) plus the optional
        linked-worktree main-repo mount, then creates
        the container via ``client.containers.run`` with the full
        hardening set.

        Raises:
            RuntimeError: when creation fails (with the manual build command
                for actionable image-missing diagnostics).

        Returns:
            object: the created container (``.id`` usable).
        """
        # Route through the single host-id source of truth: on Windows
        # _host_ids() returns None (no uid concept), so there is no root host
        # to refuse.
        ids = _host_ids()
        if ids is not None and ids[0] == 0:
            from security.admission_gate import AdmissionDenied
            raise AdmissionDenied(
                "root_host_unsupported",
                "Refusing to create a resource container from the host root "
                "user (uid 0); the container user must match a non-root host "
                "user.",
            )
        name = name or self.container_name
        # Workspace bind mount, READ-WRITE: git writes .git + index on the
        # REAL workspace. Documented divergence from the executor's ro/.git-
        # tmpfs scheme — this container's whole purpose is operating on git
        # metadata; isolation comes from it being the ONLY mount (one
        # documented exception: the linked-worktree main repo).
        mounts = [
            Mount(
                target="/workspace",
                source=self.workspace_path,
                type="bind",
                read_only=False,
            )
        ]
        # Linked-worktree fix: when /workspace/.git is a FILE (a "gitdir: ..."
        # pointer), git inside the container cannot resolve the host-only
        # pointer and reports "Not a git repository". Bind the MAIN repository
        # at its ORIGINAL host path (rw: worktree commits write objects/refs
        # to the main repo's common git dir). This is the only extra mount
        # ever added — _resolve_worktree_main_repo() refuses pointers into
        # the vault, filesystem roots, and the workspace itself.
        main_repo = _resolve_worktree_main_repo(
            self.workspace_path, self.vault_root
        )
        if main_repo:
            mounts.append(
                Mount(
                    target=main_repo,
                    source=main_repo,
                    type="bind",
                    read_only=False,
                )
            )
        # tmpfs (same entries as ContainerManager.start / docker_executor,
        # minus the /workspace/.git shadow — we need the real .git).
        home_tmpfs = "rw,exec,size=256M"
        if ids is not None:
            home_tmpfs += f",uid={ids[0]},gid={ids[1]}"
        tmpfs = {
            "/tmp": EXEC_TMPFS_OPTIONS,
            "/home/agent": home_tmpfs,
        }
        # Admission gate (site 4/4 of the terminal container-create sites):
        # gate the RAW create.  This block deliberately sits BEFORE the
        # try/except below because that handler re-wraps every exception as a
        # RuntimeError -- an AdmissionDenied must propagate unchanged.  Fail
        # closed: a Deny raises AdmissionDenied; a Transform may only narrow,
        # so we adopt the gate's network mode for the run below.
        #
        # Permissions: pass an EMPTY Mapping, not self.session_permissions.
        # The resource container does NOT feed the session permission blob to
        # admission:
        # the per-resource grant was already enforced upstream
        # (ensure_resource -> _resource_policy_denied, and
        # provision_workspace_resource -> resolve_container_config for the
        # network mode).  self.session_permissions here is the *resource*
        # permission mapping (e.g. {"network": "none", "git": True}), whose
        # keys/values are not SessionPermissions fields -- feeding it would
        # make resolve_container_config reject it with bad_permissions.
        # Empty Mapping (not None): resolve_container_config rejects a None
        # permissions value with ContainerConfigError; {} admits.
        network_mode = self.network_mode
        from security.admission_gate import (
            AdmissionDenied,
            AdmissionRequest,
            ClientProbes,
            ContainerSpec,
            Deny,
            Transform,
            admit,
        )

        _admission_wsid = (
            str(self.workspace_id)
            if self.workspace_id is not None
            else "default"
        )
        _admission = admit(
            AdmissionRequest(
                spec=ContainerSpec(
                    container_type="resource",
                    lifecycle_class=LIFECYCLE_RESOURCE,
                    workspace_id=_admission_wsid,
                    session_id=self.session_id,
                    image=self.image,
                    name=name,
                    mem_limit=self.mem_limit,
                    cpu_quota=self.cpu_quota,
                    oom_score_adj=500,
                    network_mode=network_mode,
                    read_only=True,
                ),
                permissions={},
                capabilities=_load_capabilities(_admission_wsid),
                session_config=self.session_config,
            ),
            probes=ClientProbes(self.client),
        )
        if isinstance(_admission, Deny):
            raise AdmissionDenied(_admission.code, _admission.message)
        if isinstance(_admission, Transform):
            network_mode = _admission.spec.network_mode
        try:
            # Phase 2 identity env: session/workspace ids are injected into
            # the resource container at create time so in-container git
            # tooling can attribute its work to the owning session/workspace.
            identity_env = merge_container_identity_env(
                None,
                session_id=self.session_id,
                workspace_id=self.workspace_id,
            )
            ctr_labels = self._labels(name)
            # Site-3 migration: the hardened ``containers.run`` now flows through
            # the shared primitive (``infra.container_create``), matching the
            # registry path (site 4) and ``ContainerManager._run_container``
            # (site 2).  Called with ``admission=None`` (this wrapper applied the
            # gate above) and ``record=False`` (the record is owned by the
            # ``record_creation`` block below, so recording inside the primitive
            # would double-record).  ``user`` is re-resolved from THIS module's
            # ``host_user`` seam so the Windows "0:0" fallback and the POSIX
            # pass-through are preserved unchanged (mirrors site 2).
            _recipe = _expected_hardening_recipe()
            create_spec = ContainerCreateSpec(
                image=self.image,
                command=["tail", "-f", "/dev/null"],
                name=name,
                container_type="resource",
                lifecycle_class=LIFECYCLE_RESOURCE,
                hardening=_HardeningRecipe(
                    cap_drop=_recipe.cap_drop,
                    security_opt=_recipe.security_opt,
                    read_only=_recipe.read_only,
                    user=(host_user() or "0:0"),
                ),
                workspace_id=self.workspace_id,
                session_id=self.session_id,
                labels=ctr_labels,
                environment=identity_env,
                mounts=tuple(
                    MountSpec(
                        source=m["Source"],
                        target=m["Target"],
                        type=m.get("Type") or "bind",
                        read_only=bool(m.get("ReadOnly")),
                    )
                    for m in mounts
                ),
                tmpfs=tmpfs,
                network_mode=network_mode,
                mem_limit=self.mem_limit,
                cpu_quota=self.cpu_quota,
                oom_score_adj=500,  # resource (git) containers get a moderate OOM score
            )
            with record_creation(
                workspace_id=self.workspace_id,
                lifecycle_class=LIFECYCLE_RESOURCE,
                labels=ctr_labels,
                created_by=agent_created_by(
                    self.session_id, caller="resource_container_manager"),
            ) as record:
                container = create_hardened_container(
                    self.client, create_spec, admission=None, record=False
                ).container
                record.attach(container, state=STATE_RUNNING)
        except Exception as e:
            # Wrap image-missing with actionable build instructions.
            raise RuntimeError(
                f"Failed to create git resource container: {e}. "
                f"Build the image first: {RESOURCE_IMAGE_BUILD_CMD}"
            ) from e
        return container

    @staticmethod
    def _container_image_id(container):
        """The image id a container was created from, or None.

        Tries ``container.image.id`` first (docker SDK), then falls back to
        ``container.attrs['Image']`` (the raw daemon field). Never raises.
        """
        try:
            image = getattr(container, "image", None)
            image_id = getattr(image, "id", None)
            if image_id:
                return image_id
        except Exception:
            pass
        try:
            attrs = container.attrs or {}
            return attrs.get("Image") or None
        except Exception:
            return None

    def _current_image_id(self):
        """The id of the local ``tm-resource-git`` image, or None.

        Used for drift detection: a container created from an older image
        build (different image id) is stale and gets recreated. Never raises
        — failures are logged and reported as None (stale check skipped).
        """
        try:
            image = self.client.images.get(RESOURCE_IMAGE_TAG)
            image_id = getattr(image, "id", None)
            return image_id or None
        except Exception as exc:
            _LOG.warning("Failed to resolve current resource image id: %s", exc)
            return None

    def _container_policy_denied(self):
        """Reason string when session/workspace policy denies containers.

        Opt-in: only consulted when ``session_permissions`` was supplied to
        the constructor (the caller gates container usage itself, mirroring
        ``network_mode`` gating). Uses the shared security gate via a LAZY
        import — a module-level import would create a circular import through
        the tool registry.

        Returns:
            str or None: the denial reason, or None when containers are
                allowed or the gate is unavailable.
        """
        return _container_policy_denied(
            self.session_permissions,
            workspace_id=getattr(self, "workspace_id", None),
            session_id=getattr(self, "session_id", None),
        )

    @staticmethod
    def _resource_result(
        mode,
        container_id=None,
        status=None,
        image=None,
        detail="",
        failure_reason=None,
        fallback_used=False,
    ):
        """Structured ``ensure_resource`` result dict.

        ``failure_reason`` classifies WHY the resource could not be
        containerized (one of ``"unknown_resource"``, ``"policy_denied"``,
        ``"build_failed"``, ``"container_create_failed"``, ``"fallback_used"``
        or ``None`` when containerized). ``fallback_used`` is True whenever
        the caller must degrade to a host-side operation.
        """
        return {
            "mode": mode,
            "container_id": container_id,
            "status": status,
            "image": image,
            "detail": detail,
            "failure_reason": failure_reason,
            "fallback_used": fallback_used,
        }

    def _resource_provisioning_timeout_seconds(self):
        """The wall-clock ceiling for ONE provisioning attempt, in seconds.

        Read per call so an operator can set it with
        ``TM_RESOURCE_PROVISIONING_TIMEOUT_SECONDS`` without a restart.  An
        unreadable or non-positive value falls back to the default: the bound
        must never degrade into "wait zero" or "wait forever".
        """
        import os

        default = 300.0
        raw = os.environ.get("TM_RESOURCE_PROVISIONING_TIMEOUT_SECONDS")
        if not raw or not raw.strip():
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return default
        if value <= 0:
            return default
        return value

    def ensure_resource(self, name, timeout_seconds=None):
        """Ensure the named hidden resource is available -- BOUNDED.

        :meth:`_ensure_resource_unbounded` is a chain of Docker round trips
        (image resolve/build, container find/create/start) with no ceiling of
        its own; called inline it can hold a tool call, and therefore the
        turn, indefinitely.  So the state machine is dispatched on a daemon
        worker thread and joined for at most *timeout_seconds* (default:
        :meth:`_resource_provisioning_timeout_seconds`).

        Bounded and still never raising.  On expiry the caller gets the
        fail-closed ``unavailable`` result with
        ``failure_reason='provisioning_timeout'``.  The state machine is
        ABANDONED, not stopped -- Python cannot kill a thread, so the Docker
        work it had in flight may still complete; a caller that retries will
        find whatever it left behind.

        Args:
            name: Resource name from ``RESOURCE_REGISTRY``.
            timeout_seconds: Optional ceiling for this attempt, in seconds.

        Returns:
            dict: the ``_resource_result`` shape.
        """
        import threading

        limit = timeout_seconds
        if limit is None:
            limit = self._resource_provisioning_timeout_seconds()

        box = {}

        def _run():
            try:
                box["result"] = self._ensure_resource_unbounded(name)
            except BaseException as exc:  # re-raised as a failed result below
                box["error"] = exc

        thread = threading.Thread(
            target=_run, name="ensure-resource-%s" % name, daemon=True
        )
        thread.start()
        thread.join(limit)

        if thread.is_alive():
            result = {
                "mode": "unavailable",
                "container_id": None,
                "status": "timeout",
                "image": None,
                "detail": (
                    "provisioning %r exceeded the %gs bound; the state "
                    "machine was abandoned, not stopped, so container state "
                    "may still be pending" % (name, limit)
                ),
                "failure_reason": "provisioning_timeout",
                "fallback_used": False,
            }
        elif "error" in box:
            exc = box["error"]
            result = {
                "mode": "unavailable",
                "container_id": None,
                "status": "error",
                "image": None,
                "detail": "provisioning %r raised %s: %s"
                % (name, type(exc).__name__, exc),
                "failure_reason": "provisioning_error",
                "fallback_used": False,
            }
        else:
            result = box["result"]

        # A Docker-layer failure (image gone, container cannot be created or
        # started) invalidates the cached image-readiness verdict so the next
        # call re-checks instead of trusting a stale True. Policy denials,
        # unknown resources and provisioning timeouts say nothing about the
        # image and keep the cache intact.
        if result.get("failure_reason") in _DOCKER_LAYER_FAILURE_REASONS:
            _invalidate_resource_image_cache(
                "%s: %s" % (name, result.get("failure_reason"))
            )
        return result

    def _ensure_resource_unbounded(self, name):
        """Ensure the named hidden resource is available (state machine).

        Modes returned:
            'containerized': the resource container is running
                (``container_id`` set, ``status`` 'running', ``image``
                ``RESOURCE_IMAGE_TAG``).
            'host_fallback': the container could not be ensured (image
                unavailable, Docker unreachable, or create/start/remove
                failed) — the caller should fall back to a host-side
                operation.
            'unavailable': the resource name is unknown, or container
                resources are denied by session/workspace policy.

        Never raises: every failure is reported as a structured result.

        Returns:
            dict: ``{"mode", "container_id", "status", "image", "detail",
            "failure_reason", "fallback_used"}``. ``failure_reason``
            classifies why containerization failed (``"unknown_resource"``,
            ``"policy_denied"``, ``"build_failed"``,
            ``"container_create_failed"``, ``"fallback_used"``, or ``None``
            when containerized) and ``fallback_used`` is True whenever the
            caller must degrade to a host-side operation. Unknown resources
            and policy denials are fail-closed (no fallback).
        """
        entry = RESOURCE_REGISTRY.get(name)
        if entry is None:
            return self._resource_result(
                "unavailable",
                detail=f"unknown resource '{name}'",
                failure_reason="unknown_resource",
            )

        denied = _resource_policy_denied(self.session_permissions, name)
        if denied:
            if name == "git":
                detail = f"git resources disabled/denied: {denied}"
            else:
                detail = f"resource '{name}' disabled/denied: {denied}"
            return self._resource_result(
                "unavailable",
                detail=detail,
                failure_reason="policy_denied",
            )

        if not _ensure_resource_image():
            return self._resource_result(
                "host_fallback",
                detail=(
                    "resource image unavailable (auto-build failed or Docker "
                    f"unreachable); manual build: {RESOURCE_IMAGE_BUILD_CMD}"
                ),
                failure_reason="build_failed",
                fallback_used=True,
            )

        kind = (entry.get("kind") or self.RESOURCE_KIND).lower()
        container = self._find_resource_container()
        if container is None:
            try:
                created = self._create_resource_container()
            except Exception as exc:
                return self._resource_result(
                    "host_fallback",
                    detail=f"failed to create resource container: {exc}",
                    failure_reason="container_create_failed",
                    fallback_used=True,
                )
            return self._resource_result(
                "containerized",
                container_id=created.id,
                status="running",
                image=RESOURCE_IMAGE_TAG,
            )

        labels = container.labels or {}
        current_image_id = self._current_image_id()
        container_image_id = self._container_image_id(container)
        stale = bool(current_image_id) and bool(container_image_id) and (
            current_image_id != container_image_id
        )
        if (
            labels.get(self.WORKSPACE_LABEL) != self.workspace_id
            or labels.get(self.RESOURCE_LABEL) != kind
        ):
            stale = True

        # Docker per-container user drift is ALSO stale.  The policy user is
        # ``host_user() or "0:0"`` — the SAME seam both create paths stamp — so
        # a ``None`` host_user() (Windows) still pins a concrete policy and the
        # axis can never silently no-op.  An absent/unreadable live
        # ``Config.User`` is not drift (``_user_drift_axis`` returns None).
        if _user_drift_axis(container, host_user() or "0:0") is not None:
            stale = True

        # The ENVELOPE axis (R3: grants narrow, never widen).  The live
        # container was created under whatever network grant was effective
        # THEN; ``self.network_mode`` is the grant resolved NOW (the callers
        # ``provision_workspace_resource`` / ``tools/git_info_tool`` re-resolve
        # it from the current permission profile on every call).  A live
        # container whose network isolation is MORE PERMISSIVE than the grant
        # resolved now survived a narrowing grant, so it is stale: reap it
        # (through the same lifecycle funnel below) and recreate it under the
        # narrowed envelope.
        #
        # The comparison is deliberately ONE-WAY.  A live container NARROWER
        # than the grant is not drift (the admission gate may narrow the create
        # via ``Transform``), so re-running ``ensure_resource`` cannot thrash a
        # container between create and reap.  A structurally absent
        # ``HostConfig.NetworkMode`` is not drift either (``_exec_live_isolation``
        # returns None), mirroring the user axis.
        #
        # UNREADABLE ATTRS ARE FAIL-CLOSED (R3; operator ruling 2026-12-22
        # Q2/Q3: "``attrs_unreadable`` fail-closed").  A container whose attrs
        # cannot be READ AT ALL is UNKNOWN authority -- neither "conforms" nor
        # "drifted" -- and unknown authority is not a birth certificate.  The
        # legacy fail-soft reuse (the ``attrs_unreadable`` sentinel filtered
        # out in ``container_manager._start_drift_decision``) is NOT repeated
        # here: such a container is marked STALE and the lifecycle funnel below
        # reaps it before we recreate under the envelope resolved NOW.
        # ``strict=True`` is what separates this from attrs that are LEGIBLE but
        # structurally missing ``HostConfig`` (no drift, reused).
        _envelope_unreadable = False
        try:
            _live_net, _ = _exec_live_isolation(container, strict=True)
        except Exception as _exc:
            _LOG.warning(
                "resource container %s attrs_unreadable: attrs could not be "
                "read (%r); marking stale (fail-closed: an unreadable "
                "container is unknown authority and is not reused)",
                getattr(container, "id", None),
                _exc,
            )
            _envelope_unreadable = True
            _live_net = None
        _live_rank = _exec_network_rank(_live_net)
        _granted_rank = _exec_network_rank(self.network_mode)
        if _envelope_unreadable:
            stale = True
        elif (
            _live_rank is not None
            and _granted_rank is not None
            and _live_rank > _granted_rank
        ):
            _LOG.warning(
                "resource container %s network envelope drifted wider than the "
                "current grant (live=%s granted=%s); marking stale",
                getattr(container, "id", None),
                _live_net,
                self.network_mode,
            )
            stale = True

        # THREE MORE DRIFT AXES (R3 slice 2): MOUNTS, FS-MODE, ENV-KEY.  Each is
        # ONE-WAY (a live container NARROWER than what we would create is not
        # drift, so re-running ``ensure_resource`` never thrashes) and each SKIPS
        # when the attr is structurally absent (mirroring the user/envelope
        # axes).  A live container carrying an EXTRA bind mount, a writable
        # rootfs we would not create, or an env KEY we never inject is authority
        # we did not grant -> stale, reaped by the lifecycle funnel below.
        try:
            _live_attrs = getattr(container, "attrs", None)
        except Exception:
            _live_attrs = None
        if not isinstance(_live_attrs, dict):
            _live_attrs = None
        if _live_attrs is not None:
            # --- MOUNTS axis: every live BIND mount destination must be one we
            # would create ourselves (/workspace, plus the worktree main repo
            # overlay when this workspace is a worktree).  An unexpected bind
            # mount destination is an extra host path inside the container.
            # Non-bind entries (tmpfs) are not bind mounts and are skipped.
            _live_mounts = _live_attrs.get("Mounts")
            if isinstance(_live_mounts, (list, tuple)):
                # Mirror ``_create_resource_container`` EXACTLY: the /workspace
                # bind (read-write) from the workspace path, plus -- for a
                # worktree -- the main repo overlaid at its own path, plus the
                # two tmpfs mounts.  The MOUNT is compared, not just the
                # Destination string: SAME target with a DIFFERENT host source
                # is drift too.
                _expected_binds = {
                    "/workspace": (os.path.realpath(self.workspace_path), False)
                }
                try:
                    _main_repo = _resolve_worktree_main_repo(
                        self.workspace_path, self.vault_root
                    )
                except Exception:
                    _main_repo = None
                if _main_repo:
                    _expected_binds[str(_main_repo)] = (
                        os.path.realpath(str(_main_repo)),
                        False,
                    )
                _expected_tmpfs = {"/tmp", "/home/agent"}
                _ungranted_mounts = []
                for _mount in _live_mounts:
                    if not isinstance(_mount, dict):
                        continue
                    _dest = _mount.get("Destination")
                    if _dest in _expected_tmpfs:
                        # The expected tmpfs destinations tolerate ONLY a tmpfs
                        # mount: a bind, a volume, or a MISSING Type (cannot
                        # verify) at the same destination is drift.
                        if _mount.get("Type") == "tmpfs":
                            continue
                        _ungranted_mounts.append(str(_dest))
                        continue
                    _expected = _expected_binds.get(_dest)
                    if _expected is None or _mount.get("Type") not in (None, "bind"):
                        # A Destination we never create, whatever its Type
                        # (bind, tmpfs or volume).
                        _ungranted_mounts.append(str(_dest))
                        continue
                    _exp_source, _exp_read_only = _expected
                    _live_source = _mount.get("Source")
                    if not isinstance(_live_source, str) or (
                        os.path.realpath(_live_source) != _exp_source
                    ):
                        # Same target, DIFFERENT host directory -> drift.
                        _ungranted_mounts.append(str(_dest))
                        continue
                    # RW rule, conservatively: a MISSING RW key cannot show the
                    # mount is writable, so it is NOT drift; drift needs a
                    # readable RW key that is truthy while the expected mount is
                    # read-only.  Every expected bind here is read-write, so a
                    # narrower (read-only) live mount is never drift.
                    if _exp_read_only and _mount.get("RW") is True:
                        _ungranted_mounts.append(str(_dest))
                        continue
                if _ungranted_mounts:
                    _LOG.warning(
                        "resource container %s carries ungranted bind mount "
                        "destination(s) %s; marking stale",
                        getattr(container, "id", None),
                        sorted(set(_ungranted_mounts)),
                    )
                    stale = True
            # --- FS-MODE axis: a live read-only rootfs is what we create.  Only
            # a PRESENT-but-not-True value is drift; an ABSENT key is skipped.
            _live_host_config = _live_attrs.get("HostConfig")
            if isinstance(_live_host_config, dict) and (
                "ReadonlyRootfs" in _live_host_config
            ):
                if _live_host_config.get("ReadonlyRootfs") is not True:
                    _LOG.warning(
                        "resource container %s filesystem mode drifted "
                        "(live ReadonlyRootfs=%r); marking stale",
                        getattr(container, "id", None),
                        _live_host_config.get("ReadonlyRootfs"),
                    )
                    stale = True
            # --- ENV-KEY axis: KEY NAMES ONLY, never values.  The expected keys
            # are the identity env we inject; an EXTRA live key is an env var
            # nobody granted -> stale.  Values are never read into the log.
            _live_config = _live_attrs.get("Config")
            if isinstance(_live_config, dict) and (
                isinstance(_live_config.get("Env"), (list, tuple))
            ):
                # A live container's env is the IMAGE's declared keys PLUS the
                # keys the create path passes, so the expected set is the union
                # of both.  Unreadable image attrs = UNVERIFIABLE -> fail closed
                # (stale), never a silent pass.
                _image_env_keys, _image_env_readable = self._image_env_keys()
                if not _image_env_readable:
                    _LOG.warning(
                        "resource container %s image_env_unreadable: the "
                        "resource image's env keys could not be read; marking "
                        "stale (fail-closed: env keys are unverifiable)",
                        getattr(container, "id", None),
                    )
                    stale = True
                else:
                    _expected_env_keys = (
                        self._expected_resource_env_keys() | _image_env_keys
                    )
                    _extra_env_keys = []
                    for _entry in _live_config.get("Env") or ():
                        if not isinstance(_entry, str):
                            continue
                        _key = _entry.split("=", 1)[0]
                        if _key and _key not in _expected_env_keys:
                            _extra_env_keys.append(_key)
                    if _extra_env_keys:
                        _LOG.warning(
                            "resource container %s carries ungranted env KEY(s) "
                            "%s; marking stale",
                            getattr(container, "id", None),
                            sorted(set(_extra_env_keys)),
                        )
                        stale = True

            # --- HARDENING axis (R3 slice 3): the docker hardening axes THIS
            # manager owns.  The canonical predicate (infra.container_create)
            # covers four axes, but only cap_drop/security_opt are judged here:
            # read_only and user have their own axes above, and
            # _create_resource_container RE-STAMPS recipe.user to host_user() or
            # "0:0", so the recipe's user is NOT the value a legitimately
            # created resource container carries.  A live container weaker than
            # the expected recipe on cap_drop or security_opt is authority we
            # did not grant -> stale, reaped by the lifecycle funnel below.
            #
            # ABSENT-key rule (the predicate's own): an ABSENT backing key means
            # the daemon exposes no surface on that axis, so the axis is SKIPPED
            # and never drift; PRESENT-but-wrong is a mismatch.
            #
            # SENTINEL rule: the predicate reports UNREADABLE attrs as the
            # distinct sentinel ["attrs_unreadable"].  That is UNVERIFIABLE, not
            # conformant, so it is FAIL-CLOSED here: mark stale and name the
            # sentinel, never silently reuse an unverifiable container.
            _hardening_failures = _hardening_conformance(
                container, _expected_hardening_recipe()
            )
            if "attrs_unreadable" in _hardening_failures:
                _LOG.warning(
                    "resource container %s attrs_unreadable: hardening "
                    "conformance is UNVERIFIABLE (container attrs could not be "
                    "read); marking stale (fail-closed)",
                    getattr(container, "id", None),
                )
                stale = True
            else:
                _hardening_drifted = sorted(
                    set(_hardening_failures) & {"cap_drop", "security_opt"}
                )
                if _hardening_drifted:
                    _LOG.warning(
                        "resource container %s hardening drifted on axis %s; "
                        "marking stale",
                        getattr(container, "id", None),
                        _hardening_drifted,
                    )
                    stale = True

        if stale:
            # The lifecycle funnel is the single arbiter of whether the
            # container may be destroyed.  An explicit reap intent always wins
            # (ONE CONTAINER_LIFECYCLE event); only on that decision do we
            # remove+recreate.  A (defensive) non-destroy decision leaves the
            # container alive and falls back to the host.
            #
            # REFUSAL, NOT REUSE: once ``stale`` is decided the container below
            # is NEVER handed back.  Every exit from this block is either a
            # FRESH container (the recreate succeeded) or a REFUSAL
            # (``host_fallback``): a refused reap, a failed ``remove`` and a
            # failed ``_create_resource_container`` each return
            # ``host_fallback`` with ``fallback_used=True``, and each failure is
            # caught here (never raised uncaught).  In particular a RECREATION
            # FAILURE can never fall through to the shared reuse path at the
            # bottom of this method, so a stale/unreadable container is never
            # returned as the resource.
            from infra.container_lifecycle import (
                ContainerIntent as _CLIntent,
                ContainerLifecycle as _CLLifecycle,
            )
            _stale_decision = _CLLifecycle.reconcile(
                container,
                self.session_permissions,
                _CLIntent(
                    kind="reap",
                    explicit=True,
                    reason="resource_stale_removal",
                    force=True,
                    workspace_id=self.workspace_id,
                    session_id=self.session_id,
                ),
            )
            if not _stale_decision.destroys:
                _LOG.warning(
                    "stale resource container %s removal refused by lifecycle "
                    "funnel (%s); falling back to host",
                    getattr(container, "id", None),
                    _stale_decision.reason,
                )
                return self._resource_result(
                    "host_fallback",
                    detail="resource stale removal refused by lifecycle funnel "
                           f"({_stale_decision.reason})",
                    failure_reason="fallback_used",
                    fallback_used=True,
                )
            emit_destroy_audit(
                audit_event, "resource_container_manager.ensure_resource",
                container, reason="resource_stale_removal")
            try:
                container.remove(force=True)
            except Exception as exc:
                return self._resource_result(
                    "host_fallback",
                    detail=f"failed to remove stale resource container: {exc}",
                    failure_reason="fallback_used",
                    fallback_used=True,
                )
            try:
                created = self._create_resource_container()
            except Exception as exc:
                return self._resource_result(
                    "host_fallback",
                    detail=f"failed to recreate resource container: {exc}",
                    failure_reason="fallback_used",
                    fallback_used=True,
                )
            return self._resource_result(
                "containerized",
                container_id=created.id,
                status="running",
                image=RESOURCE_IMAGE_TAG,
            )

        if container.status != "running":
            try:
                container.start()
            except Exception as exc:
                return self._resource_result(
                    "host_fallback",
                    detail=f"failed to start resource container: {exc}",
                    failure_reason="fallback_used",
                    fallback_used=True,
                )
        return self._resource_result(
            "containerized",
            container_id=container.id,
            status="running",
            image=RESOURCE_IMAGE_TAG,
        )

    def _container_id(self):
        """Find the current container id by labels; None when absent.

        Raises nothing — callers decide how to report a missing container.
        """
        try:
            candidates = self.client.containers.list(
                all=True,
                filters={"label": f"{self.WORKSPACE_LABEL}={self.workspace_id}"},
            )
        except Exception:
            return None
        name = self.container_name
        for container in candidates:
            labels = container.labels or {}
            if (
                labels.get(self.CONTAINER_NAME_LABEL) == name
                and labels.get(self.RESOURCE_LABEL) == self.RESOURCE_KIND
            ):
                return container.id
        return None

    def exec(self, cmd, workdir="/workspace", environment=None, timeout=30):
        """Run ``cmd`` (raw argv list) in the resource container.

        NO ``/bin/sh -c`` wrapper — the list is passed to
        ``container.exec_run(cmd=list(...))`` directly, so a hook/command
        cannot smuggle shell metacharacters through an extra shell layer.

        Timeout guard mirrors ``ContainerManager.exec`` (thread + queue).
        On timeout the in-flight command is terminated and the container is
        recovered IN PLACE -- ``container.restart()`` when the handle exposes
        it, otherwise the ``kill()`` + ``start()`` fallback -- and it is NEVER
        removed.  The recovery is best-effort (failures are logged and
        swallowed); ``TimeoutError`` is then raised carrying a
        ``container_payload`` attribute describing exactly what happened
        (``timed_out``, ``exit_code=-2``, ``timeout_seconds``,
        ``container_id``, ``container_killed``, ``container_removed=False``,
        ``container_restarted``).

        The wait is INTERRUPTIBLE: it is sliced and the current turn's
        cancellation token is polled between the slices, so a cancelled turn
        stops waiting promptly instead of blocking for the whole ``timeout``.
        The interrupt path never kills and never removes the container (it is
        a persistent git sandbox); it only stops WAITING and returns the
        structured ``status="interrupted"`` payload documented at module
        level.

        Raises:
            RuntimeError: if the container does not exist (call
                ``ensure_container()`` first) or the exec thread died without
                a result.
            TimeoutError: if the command exceeds ``timeout`` seconds.
            NotFound/APIError: propagated from the daemon for other failures.

        Returns:
            dict: ``{"exit_code": int, "stdout": str, "stderr": str}`` on
            completion, or the interrupted payload documented at module level
            when the turn is cancelled before the command finishes.
        """
        container_id = self._container_id()
        if container_id is None:
            raise RuntimeError(
                "Git resource container not found; call ensure_container() first."
            )
        container = self.client.containers.get(container_id)

        exec_kwargs = {
            "cmd": list(cmd),
            "demux": True,
            "workdir": workdir,
        }
        merged_env = merge_container_identity_env(
            environment,
            session_id=self.session_id,
            workspace_id=self.workspace_id,
            git_identity=workspace_git_identity(self.workspace_id),
        )
        if merged_env:
            exec_kwargs["environment"] = merged_env

        result_queue = queue.Queue()

        def _run():
            try:
                exit_code, output = container.exec_run(**exec_kwargs)
                result_queue.put((exit_code, output, None))
            except Exception as e:
                result_queue.put((None, None, e))

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

        # ── Interruptible wait ────────────────────────────────────────────
        # The exec itself runs on the daemon thread above; what used to block
        # here was a SINGLE full-timeout ``join``, so a cancelled turn could
        # not be honoured until the timeout expired.  Wait in short slices
        # instead and poll the CURRENT TURN's cancellation token between them
        # (0.5 s: quick enough that a cancel feels immediate, coarse enough
        # that we are not spinning a core through a long git command).
        #
        # Interrupting the WAIT is all that happens here.  This container is a
        # long-lived, workspace-scoped PERSISTENT git sandbox, so the interrupt
        # path touches it NOT AT ALL: no kill, no restart, no remove.  (The
        # TIMEOUT path below is the only path that touches it: it terminates
        # the in-flight command, recovers the container in place --
        # ``restart()``, or ``kill()`` + ``start()`` as a fallback -- never
        # removes it, and raises ``TimeoutError`` carrying a
        # ``container_payload`` attribute.)  ``exec_run`` also hands us no
        # killable handle, so the payload reports that we stopped WAITING on a
        # command that may still be running inside an untouched container.
        _WAIT_SLICE_SECONDS = 0.5
        try:  # per-thread turn token / pause reference; no-ops when nothing is bound
            from tools.cancellation import cancel_reason as _cancel_reason
            from tools.cancellation import is_interrupted as _is_interrupted
            from tools.cancellation import pause_requested as _pause_requested
        except Exception:  # pragma: no cover - tools package is a hard dep
            def _is_interrupted():
                return False

            def _cancel_reason():
                return None

            def _pause_requested():
                return False

        def _interrupt_reason():
            """Why this turn was interrupted: a bound STOP first, then the reason.

            STOP is checked FIRST in the LABEL only, the same precedence as
            ``signal_bus.wait``, ``WorkerThread._wait_interrupt_reason`` and
            ``ContainerBuildTool._build_interrupt_reason``: at turn start the
            worker binds its OWN ``_turn_cancel`` as BOTH the turn cancel and
            the stop (``_bind_stop_event(self._turn_cancel)``), so a Stop
            arrives on the ``_is_interrupted()`` branch of the poll loop below
            and used to be reported as ``turn_cancelled`` (the bridge writes the
            reason on the Event, never into ``_tls.reason``).  The ACTION is
            unchanged -- this path never kills or touches the persistent
            sandbox for ANY reason (see ``_interrupted_payload``), so this only
            names the signal truthfully.
            """
            try:
                from tools.cancellation import active_stop_event
                stop_token = active_stop_event()
                if stop_token is not None and stop_token.is_set():
                    return "stop"
            except Exception:  # pragma: no cover - defensive
                pass
            reason = _cancel_reason()
            if reason:
                return reason
            try:
                from tools.cancellation import _active_event
                return getattr(_active_event(), "reason", None) or "turn_cancelled"
            except Exception:  # pragma: no cover - defensive
                return "turn_cancelled"

        def _interrupted_payload(reason, why):
            """The ONE interrupted return shape: cancel and pause agree on it."""
            return {
                "status": "interrupted",
                "interrupted": True,
                "reason": reason,
                "exec": "container_exec",
                "container_id": container_id,
                "command": " ".join(cmd),
                "elapsed": round(time.monotonic() - _wait_started, 3),
                "exit_code": None,
                "stdout": "",
                "stderr": "",
                "container_killed": False,
                "container_removed": False,
                "note": (
                    f"Stopped WAITING for the {self.RESOURCE_KIND} command {why}. "
                    "The container was NOT killed and NOT removed; the command "
                    "may still be running inside it."
                ),
            }

        _wait_started = time.monotonic()
        _deadline = _wait_started + timeout
        while thread.is_alive():
            thread.join(max(0.0, min(_WAIT_SLICE_SECONDS, _deadline - time.monotonic())))
            if not thread.is_alive():
                break
            if _is_interrupted():
                return _interrupted_payload(
                    _interrupt_reason(), "because the turn was cancelled"
                )
            if _pause_requested():
                # A pause is NOT a cancel: the worker's pause is cooperative and
                # its turn is supposed to conclude.  But a tool blocked here
                # would sit out the WHOLE timeout first, so the conclusion never
                # starts.  Abandon the WAIT for the same payload the cancel path
                # returns, with its own reason so callers/tests can tell the two
                # apart.  This container is a persistent sandbox: it stays
                # untouched, exactly as the cancel path leaves it.
                return _interrupted_payload("paused", "because the worker was paused")
            if time.monotonic() >= _deadline:
                break

        if thread.is_alive():
            # ── Timeout recovery ladder (never remove) ────────────────────
            # The exec timeout terminates the in-flight command, then recovers
            # the container IN PLACE: ``restart()`` when the handle exposes it,
            # else ``kill()`` + ``start()``.  The container is NEVER removed --
            # it is the workspace's persistent git sandbox.  The whole ladder
            # is best-effort and SWALLOWED: a failing restart/kill/start must
            # never mask or replace the ``TimeoutError`` raised below.
            container_killed = False
            container_restarted = False
            try:
                restart = getattr(container, "restart", None)
                if callable(restart):
                    try:
                        restart()
                        container_restarted = True
                    except Exception as exc:
                        _LOG.warning(
                            "Git resource container %s restart() failed after "
                            "exec timeout (%s); falling back to kill()+start()",
                            container_id,
                            exc,
                        )
                if not container_restarted:
                    # Fallback (also used when the handle has no restart()):
                    # the flags track only the steps that ACTUALLY ran.
                    try:
                        container.kill()
                        container_killed = True
                    except Exception as exc:
                        _LOG.warning(
                            "Git resource container %s kill() failed after "
                            "exec timeout (%s)",
                            container_id,
                            exc,
                        )
                    try:
                        container.start()
                        container_restarted = True
                    except Exception as exc:
                        _LOG.warning(
                            "Git resource container %s start() failed after "
                            "exec timeout (%s); the container was NOT removed",
                            container_id,
                            exc,
                        )
            except Exception as exc:  # pragma: no cover - defensive net
                _LOG.warning(
                    "Git resource container %s recovery ladder failed after "
                    "exec timeout (%s); the container was NOT removed",
                    container_id,
                    exc,
                )
            timeout_error = TimeoutError(
                f"Git resource command timed out after {timeout} seconds"
            )
            timeout_error.container_payload = {
                "timed_out": True,
                "exit_code": -2,
                "timeout_seconds": timeout,
                "container_id": container_id,
                "container_killed": container_killed,
                "container_removed": False,
                "container_restarted": container_restarted,
            }
            raise timeout_error

        try:
            exit_code, output, error = result_queue.get_nowait()
        except queue.Empty:
            raise RuntimeError("Execution thread finished but no result")
        if error is not None:
            raise error

        stdout = output[0].decode(errors="replace") if output and output[0] else ""
        stderr = output[1].decode(errors="replace") if output and output[1] else ""
        return {"exit_code": exit_code, "stdout": stdout, "stderr": stderr}

    def stop(self):
        """Stop the container (idempotent). Never raises.

        The stop decision routes through the lifecycle funnel with an explicit
        ``reap`` intent (the funnel has no standalone stop verb; an explicit
        stop is expressed as an explicit reap intent, mirroring
        ``ContainerManager.stop``): an explicit intent always wins, so reconcile
        returns ``action="reap"`` and emits ONE ``CONTAINER_LIFECYCLE`` decision
        event, and the stop proceeds.  A (defensive) non-destroy decision is
        HONOURED -- the container is left running.

        Returns:
            dict: ``{"status": "stopped"|"missing"|"error", "container_id": ...,
            "error": ...}`` — "missing" when no resource container exists.
        """
        container_id = self._container_id()
        if container_id is None:
            return {"status": "missing", "container_id": None,
                    "error": "resource container not found"}
        try:
            container = self.client.containers.get(container_id)
        except NotFound:
            return {"status": "missing", "container_id": container_id}
        except Exception as e:
            return {"status": "error", "container_id": container_id, "error": str(e)}
        from infra.container_lifecycle import (
            ContainerIntent as _CLIntent,
            ContainerLifecycle as _CLLifecycle,
        )
        _stop_decision = _CLLifecycle.reconcile(
            container,
            self.session_permissions,
            _CLIntent(
                kind="reap",
                explicit=True,
                reason="resource_stop",
                force=True,
                workspace_id=self.workspace_id,
                session_id=self.session_id,
            ),
        )
        if not _stop_decision.destroys:
            _LOG.warning(
                "resource container %s stop refused by lifecycle funnel (%s); "
                "leaving container running",
                container_id,
                _stop_decision.reason,
            )
            return {
                "status": "error",
                "container_id": container_id,
                "error": "resource stop refused by container lifecycle funnel "
                         f"({_stop_decision.reason})",
            }
        emit_destroy_audit(
            audit_event, "resource_container_manager.stop", container,
            reason="resource_stop")
        try:
            container.stop(timeout=5)
            return {"status": "stopped", "container_id": container_id}
        except NotFound:
            return {"status": "missing", "container_id": container_id}
        except Exception as e:
            return {"status": "error", "container_id": container_id, "error": str(e)}

    def remove(self):
        """Stop (timeout=5) then remove (force=True). Idempotent; never raises.

        Returns:
            dict: ``{"status": "removed"|"missing"|"error", "container_id": ...,
            "error": ...}`` — "missing" (treated as already removed) when the
            container no longer exists.
        """
        container_id = self._container_id()
        if container_id is None:
            return {"status": "removed", "container_id": None,
                    "error": "resource container not found (already removed)"}
        try:
            container = self.client.containers.get(container_id)
        except NotFound:
            return {"status": "removed", "container_id": container_id}
        except Exception as e:
            return {"status": "error", "container_id": container_id, "error": str(e)}
        # The lifecycle funnel is the single arbiter of whether the container
        # may be destroyed.  An explicit reap intent ALWAYS wins, so the
        # decision emits exactly one CONTAINER_LIFECYCLE event and returns
        # ``destroys=True``; only on that decision do we stop/remove the
        # container.  A (defensive) non-destroy decision leaves it untouched.
        from infra.container_lifecycle import ContainerIntent, ContainerLifecycle
        decision = ContainerLifecycle.reconcile(
            container,
            self.session_permissions,
            ContainerIntent(
                kind="reap",
                explicit=True,
                reason="resource_removed",
                force=True,
                workspace_id=self.workspace_id,
                session_id=self.session_id,
            ),
        )
        if not decision.destroys:
            _LOG.warning(
                "resource container %s removal refused by lifecycle funnel "
                "(%s); leaving container alive",
                container_id,
                decision.reason,
            )
            return {
                "status": "error",
                "container_id": container_id,
                "error": "resource removal refused by container lifecycle "
                         f"funnel ({decision.reason})",
            }
        try:
            container.stop(timeout=5)
        except Exception:
            pass  # already stopped / already gone — removal below is authoritative
        try:
            container.remove(force=True)
            try:
                from infra.container_manager import (
                    _reap_bound_record as _cm_reap_bound_record,
                    _emit_container_removed as _cm_emit_container_removed,
                )
                _cm_reap_bound_record(self.workspace_id, container)
                _cm_emit_container_removed(
                    self.workspace_id, self.session_id, container, reason="removed")
            except Exception:
                pass
            return {"status": "removed", "container_id": container_id}
        except NotFound:
            return {"status": "removed", "container_id": container_id}
        except Exception as e:
            return {"status": "error", "container_id": container_id, "error": str(e)}


# ══════════════════════════════════════════════════════════════════════════
#  Module-level orchestration: workspace resource lifecycle
# ══════════════════════════════════════════════════════════════════════════
#
# Read-only status probe + workspace teardown / startup sweep for web_ui
# orchestration (server lifespan + unregister paths). These operate on the
# docker client directly (no ResourceContainerManager instance) and NEVER
# build or create containers — building/creating stays exclusive to
# ``_ensure_resource_image`` / ``ResourceContainerManager``.


def _load_capabilities(workspace_id):
    """Best-effort load of a workspace's capabilities for admission.

    Runtime import so a test that monkeypatches
    ``security.security_gate.get_workspace_capabilities`` is honoured.  Any
    failure returns ``None``; admission then fails closed on the
    ``capabilities_required`` code (mirrors the fail-closed network resolver).
    """
    try:
        from security.security_gate import get_workspace_capabilities

        return get_workspace_capabilities(workspace_id)
    except Exception:  # noqa: BLE001 - admission fails closed on None
        return None


#: The one wording for a policy-denied container.  Owned here, imported by
#: ``agent.core.tool_signal_classes.container_denial_refusal`` so the refusal
#: the agent reads and the refusal this layer raises cannot drift apart.
CONTAINER_POLICY_DENIED_DETAIL = (
    "session/workspace policy denies container usage "
    "(effective container=False)"
)

#: Provisioning ceiling for the GIT resource, in seconds, when the bounded-sync
#: deadline cannot be resolved.  Kept EQUAL to
#: ``agent.core.tool_signal_classes.DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS`` (a
#: parity test pins the two): a git call the executor is allowed to wait for
#: must not spend longer provisioning its resource than the whole call's
#: deadline.  Deliberately NOT ``_resource_provisioning_timeout_seconds``
#: (300.0s, cited by Contract 12) -- that default is unchanged.
GIT_RESOURCE_PROVISIONING_TIMEOUT_FALLBACK_SECONDS = 120.0


def git_resource_provisioning_timeout_seconds():
    """The bounded deadline a git resource provisioning call may consume.

    Read PER CALL through a LAZY import of
    ``agent.core.tool_signal_classes.bounded_sync_deadline_seconds`` so an
    operator's ``TM_BOUNDED_SYNC_DEADLINE_SECONDS`` applies without a restart,
    and so this module never imports the agent layer at module scope.

    Fail-safe: an unreadable / non-positive / non-float value falls back to
    ``GIT_RESOURCE_PROVISIONING_TIMEOUT_FALLBACK_SECONDS`` -- never raises,
    never degrades to "wait forever" or "wait zero".
    """
    try:
        from agent.core.tool_signal_classes import bounded_sync_deadline_seconds

        value = float(bounded_sync_deadline_seconds())
    except Exception:
        return GIT_RESOURCE_PROVISIONING_TIMEOUT_FALLBACK_SECONDS
    if value <= 0:
        return GIT_RESOURCE_PROVISIONING_TIMEOUT_FALLBACK_SECONDS
    return value


def _container_policy_denied(
    session_permissions=None, workspace_id=None, session_id=None
):
    """Reason string when session/workspace policy denies containers.

    Module-level twin of ``ResourceContainerManager._container_policy_denied``
    (the instance method delegates here) so orchestration helpers like
    ``resource_status`` can consult the same policy without a manager
    instance.

    Opt-in: only consulted when ``session_permissions`` is supplied (the
    caller gates container usage itself, mirroring ``network_mode`` gating).
    Uses the shared security gate via a LAZY import — a module-level import
    would create a circular import through the tool registry.

    Fail-closed: no ``workspace_id`` is available at this call site, so the
    workspace capabilities cannot be loaded — the resolver is called with
    ``capabilities=None`` and returns ``ContainerConfigError(
    "capabilities_required")``.  That error (or any non-``ContainerConfig``
    result / bad session input) maps to an explicit DENY reason string, NOT
    the ``None`` "no policy opinion / allowed" skip path.

    Returns:
        str or None: the denial reason.  ``None`` is returned only when the
            gate is genuinely unavailable (import failure) or when the
            resolved session grant explicitly permits containers.
    """
    if not session_permissions:
        return None
    try:
        from security.security_gate import (
            ContainerConfig,
            resolve_container_config,
        )
    except Exception as exc:
        _LOG.warning(
            "Security gate unavailable; skipping container policy check: %s",
            exc,
        )
        return None
    try:
        # No ``workspace_id`` is available at this call site, so capabilities
        # cannot be loaded: pass ``capabilities=None``.  The resolver then
        # returns ``ContainerConfigError("capabilities_required")``, which the
        # fail-closed mapping below turns into an explicit DENY.
        cfg = resolve_container_config(
            session_permissions,
            None,
            LIFECYCLE_RESOURCE,
            session_id=session_id,
            workspace_id=workspace_id,
            use_disk=True,
        )
    except Exception as exc:
        _LOG.warning("Security gate container policy check failed: %s", exc)
        return None
    if isinstance(cfg, ContainerConfig):
        if cfg.effective.get("container") is False:
            return CONTAINER_POLICY_DENIED_DETAIL
        return None
    # ContainerConfigError (e.g. ``capabilities_required``) or any other
    # non-ContainerConfig result: capabilities are unavailable -> deny
    # (fail closed).  NEVER fall through to ``return None``.
    _error_code = getattr(cfg, "code", "capabilities_required")
    return (
        "container policy check unavailable "
        f"({_error_code}); denying container usage (fail closed)"
    )


def _resource_policy_denied(session_permissions=None, resource_name=None):
    """Reason string when session/workspace policy denies a hidden resource.

    Per-resource twin of ``_container_policy_denied``: instead of gating on
    the shared ``container`` permission, each registered resource declares
    its own permission key in ``RESOURCE_REGISTRY`` (e.g. ``git`` ->
    ``"permission": "git"``), so container access can be granted while a
    specific resource stays denied (and vice versa).

    Fail-closed: when ``session_permissions`` is supplied and the gate
    cannot be consulted (import or call failure), the resource is DENIED
    with a reason string. When ``session_permissions`` is falsy the check
    is opt-in and returns None (mirrors ``_container_policy_denied``).

    Args:
        session_permissions: Optional session/workspace permissions dict.
        resource_name: Resource name from ``RESOURCE_REGISTRY``.

    Returns:
        str or None: the denial reason, or None when the resource is
            allowed (or no session permissions were supplied).
    """
    entry = RESOURCE_REGISTRY.get(resource_name)
    if entry is None:
        return f"unknown resource permission '{resource_name}'"
    permission = entry.get("permission")
    if not permission:
        return f"resource '{resource_name}' policy missing permission key"
    if not session_permissions:
        return None
    try:
        from security.security_gate import check_atomic_operation
    except Exception as exc:
        _LOG.warning(
            "Security gate unavailable; denying resource '%s' access: %s",
            resource_name,
            exc,
        )
        return f"security gate unavailable: {exc}"
    try:
        allowed = check_atomic_operation(
            f"{permission}:read",
            session_permissions,
            "ResourceContainerManager",
            f"resource '{resource_name}' ({permission}:read)",
        )
    except Exception as exc:
        _LOG.warning(
            "Security gate resource policy check failed for '%s': %s",
            resource_name,
            exc,
        )
        return f"security gate check failed: {exc}"
    if not allowed:
        return (
            f"session/workspace policy denies resource '{resource_name}' "
            f"(effective {permission}=denied)"
        )
    return None


def _join_detail(detail, part):
    """Join a detail string with a new part ('; ' separated), or the part alone."""
    return f"{detail}; {part}" if detail else part


def resource_status(name, workspace_id=None, session_permissions=None):
    """Read-only status of a named hidden resource for a workspace.

    Purely a state probe: NEVER builds the image, NEVER creates, starts or
    removes containers. Returns the same result shape as
    ``ResourceContainerManager.ensure_resource`` so callers can branch on
    ``mode`` uniformly — 'containerized' here means "will be containerized on
    the next ensure_resource call" (possibly after an auto-build /
    auto-provision / restart), 'host_fallback' means Docker itself is
    unavailable, 'unavailable' means the name is unknown or policy-denied.

    Args:
        name: Resource name from ``RESOURCE_REGISTRY`` (e.g. 'git').
        workspace_id: Workspace id whose resource container to inspect.
            Required for the container-state part of the probe; when omitted
            the container state is reported as unknown (no lookup attempted).
        session_permissions: Optional session/workspace permissions dict.
            When supplied, a hard container deny reports 'unavailable'
            (mirrors ``ResourceContainerManager.ensure_resource``).

    Returns:
        dict: ``{"mode", "container_id", "status", "image", "detail"}``.
            Never raises.
    """
    try:
        entry = RESOURCE_REGISTRY.get(name)
        if entry is None:
            return ResourceContainerManager._resource_result(
                "unavailable", detail=f"unknown resource '{name}'"
            )
        denied = _resource_policy_denied(session_permissions, name)
        if denied:
            if name == "git":
                detail = f"git resources disabled/denied: {denied}"
            else:
                detail = f"resource '{name}' disabled/denied: {denied}"
            return ResourceContainerManager._resource_result(
                "unavailable",
                detail=detail,
                failure_reason="policy_denied",
            )
        if docker is None:
            return ResourceContainerManager._resource_result(
                "host_fallback",
                detail="docker unavailable: docker SDK not installed",
            )
        try:
            client = docker.from_env()
        except Exception as exc:
            return ResourceContainerManager._resource_result(
                "host_fallback", detail=f"docker unavailable: {exc}"
            )
        if client is None:
            return ResourceContainerManager._resource_result(
                "host_fallback",
                detail="docker unavailable: from_env() returned None",
            )
        runtime_hash = compute_resource_build_hash(
            VAULT_REQUIREMENTS, VAULT_RUNTIME_DOCKERFILE
        )
        # Probe 1 — the workspace runtime base image.
        try:
            runtime_image = client.images.get(RUNTIME_IMAGE_TAG)
        except ImageNotFound:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="runtime image missing/stale — will auto-build on first use",
            )
        except Exception as exc:
            return ResourceContainerManager._resource_result(
                "host_fallback", detail=f"docker unavailable: {exc}"
            )
        runtime_labels = getattr(runtime_image, "labels", None) or {}
        if runtime_labels.get(RESOURCE_BUILD_HASH_LABEL) != runtime_hash:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="runtime image missing/stale — will auto-build on first use",
            )
        # Probe 2 — the git resource overlay built on the runtime image.
        # STRICT: ready only when the overlay's label equals the freshly
        # computed overlay hash (a legacy unified tm-resource-git labeled with
        # only the runtime hash is treated as stale).
        try:
            overlay_hash = compute_git_overlay_build_hash(
                VAULT_REQUIREMENTS,
                VAULT_RUNTIME_DOCKERFILE,
                VAULT_OVERLAY_DOCKERFILE,
                getattr(runtime_image, "id", ""),
            )
        except OSError as exc:
            _LOG.warning("Cannot read git overlay build sources: %s", exc)
            return ResourceContainerManager._resource_result(
                "host_fallback", detail=f"resource status check failed: {exc}"
            )
        try:
            image = client.images.get(RESOURCE_IMAGE_TAG)
        except ImageNotFound:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="image missing/stale — will auto-build on first use",
            )
        except Exception as exc:
            return ResourceContainerManager._resource_result(
                "host_fallback", detail=f"docker unavailable: {exc}"
            )
        labels = getattr(image, "labels", None) or {}
        if labels.get(RESOURCE_BUILD_HASH_LABEL) != overlay_hash:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="image missing/stale — will auto-build on first use",
            )
        if not workspace_id:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="container state unknown (no workspace_id)",
            )
        kind = (entry.get("kind") or ResourceContainerManager.RESOURCE_KIND).lower()
        try:
            candidates = client.containers.list(
                all=True,
                filters={
                    "label": [
                        f"{ResourceContainerManager.WORKSPACE_LABEL}={workspace_id}",
                        ResourceContainerManager.RESOURCE_LABEL,
                    ]
                },
            )
        except Exception as exc:
            return ResourceContainerManager._resource_result(
                "host_fallback", detail=f"docker unavailable: {exc}"
            )
        container = None
        for candidate in candidates:
            candidate_kind = (candidate.labels or {}).get(
                ResourceContainerManager.RESOURCE_LABEL
            )
            if (candidate_kind or "").lower() == kind:
                container = candidate
                break
        if container is None:
            return ResourceContainerManager._resource_result(
                "containerized",
                image=RESOURCE_IMAGE_TAG,
                detail="container missing — will auto-provision on first use",
            )
        if container.status != "running":
            return ResourceContainerManager._resource_result(
                "containerized",
                container_id=container.id,
                status=container.status,
                image=RESOURCE_IMAGE_TAG,
                detail="container stopped — will restart on first use",
            )
        return ResourceContainerManager._resource_result(
            "containerized",
            container_id=container.id,
            status="running",
            image=RESOURCE_IMAGE_TAG,
        )
    except Exception as exc:
        return ResourceContainerManager._resource_result(
            "host_fallback", detail=f"resource status check failed: {exc}"
        )


def cleanup_workspace_resources(workspace_id):
    """Remove ALL hidden resource containers of a workspace; keep the image.

    Workspace teardown: force-removes every container carrying both the
    ``thoughtmachine.resource`` marker and the workspace's
    ``thoughtmachine.workspace_id`` label. The shared ``tm-resource-git``
    image is NEVER removed here: it is a protected global resource image
    (``GLOBAL_RESOURCE_IMAGES``), so cleanup removes containers only — only
    an explicit global lifecycle operation may remove or rebuild it. The
    module-level image-readiness cache is invalidated so the next
    ``ensure_resource`` re-checks.

    Never raises — per-container failures are collected into ``detail`` and
    the counts returned.

    Returns:
        dict: ``{"removed_containers": int, "removed_image": bool,
        "detail": str}``.
    """
    global _RESOURCE_IMAGE_READY
    # Containers were removed below; the shared image is kept (protected),
    # but never trust the cached readiness after a teardown pass.
    _RESOURCE_IMAGE_READY = False
    workspace_id = str(workspace_id)
    removed_containers = 0
    removed_image = False
    detail = ""
    if docker is None:
        return {
            "removed_containers": 0,
            "removed_image": False,
            "detail": "docker SDK not installed",
        }
    try:
        client = docker.from_env()
    except Exception as exc:
        return {
            "removed_containers": 0,
            "removed_image": False,
            "detail": f"docker unavailable: {exc}",
        }
    try:
        containers = client.containers.list(
            all=True,
            filters={
                "label": [
                    ResourceContainerManager.RESOURCE_LABEL,
                    f"{ResourceContainerManager.WORKSPACE_LABEL}={workspace_id}",
                ]
            },
        )
        for container in containers:
            try:
                # The lifecycle funnel is the single arbiter of whether the
                # container may be destroyed.  An explicit reap intent ALWAYS
                # wins (exactly one CONTAINER_LIFECYCLE event per decision); a
                # (defensive) non-destroy decision leaves the container alive.
                from infra.container_lifecycle import (
                    ContainerIntent as _CLIntent,
                    ContainerLifecycle as _CLLifecycle,
                )
                decision = _CLLifecycle.reconcile(
                    container,
                    None,
                    _CLIntent(
                        kind="reap",
                        explicit=True,
                        reason="workspace_cleanup",
                        force=True,
                        workspace_id=workspace_id,
                    ),
                )
                if not decision.destroys:
                    _LOG.warning(
                        "resource container %s cleanup refused by lifecycle "
                        "funnel (%s); leaving container alive",
                        getattr(container, "id", "?"),
                        decision.reason,
                    )
                    continue
                container.remove(force=True)
                try:
                    from infra.container_manager import (
                        _reap_bound_record as _cm_reap_bound_record,
                        _emit_container_removed as _cm_emit_container_removed,
                    )
                    _cm_reap_bound_record(workspace_id, container)
                    _cm_emit_container_removed(
                        workspace_id, None, container, reason="workspace_cleanup")
                except Exception:
                    pass
                removed_containers += 1
            except Exception as exc:
                detail = _join_detail(
                    detail,
                    f"failed to remove container "
                    f"{getattr(container, 'id', '?')}: {exc}",
                )
        try:
            image = client.images.get(RESOURCE_IMAGE_TAG)
        except ImageNotFound:
            image = None
        except Exception as exc:
            image = None
            detail = _join_detail(detail, f"failed to inspect resource image: {exc}")
        if image is not None:
            try:
                remaining = client.containers.list(
                    all=True,
                    filters={"label": ResourceContainerManager.RESOURCE_LABEL},
                )
            except Exception as exc:
                remaining = []
                detail = _join_detail(
                    detail, f"failed to list remaining resource containers: {exc}"
                )
            referenced = False
            for container in remaining:
                if ResourceContainerManager._container_image_id(container) == image.id:
                    referenced = True
                    break
            if not referenced:
                if is_global_resource_image(RESOURCE_IMAGE_TAG):
                    detail = _join_detail(
                        detail,
                        f"global resource image {RESOURCE_IMAGE_TAG} is "
                        "protected — kept",
                    )
                else:
                    try:
                        client.images.remove(RESOURCE_IMAGE_TAG, force=True)
                        removed_image = True
                    except Exception as exc:
                        detail = _join_detail(
                            detail, f"failed to remove resource image: {exc}"
                        )
    except Exception as exc:
        detail = _join_detail(detail, f"cleanup failed: {exc}")
    return {
        "removed_containers": removed_containers,
        "removed_image": removed_image,
        "detail": detail,
    }


def _resource_container_created_at(container):
    """Best-effort creation timestamp for a resource container.

    Reads ``attrs["Created"]`` (docker inspect) or a ``.created`` attribute
    and parses it to an aware UTC ``datetime``. Returns ``None`` when the
    value is missing or unparseable \u2014 callers treat ``None`` as "no age
    information" and never age-gate such a container.
    """
    created = (getattr(container, "attrs", None) or {}).get("Created")
    if not created:
        created = getattr(container, "created", None)
    if not created:
        return None
    try:
        parsed = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def sweep_stale_resource_containers(registered_workspace_ids, max_age_s=86400):
    """Sweep resource containers whose workspace is no longer registered.

    Startup/orphan sweep: force-removes every ``thoughtmachine.resource``
    container whose ``thoughtmachine.workspace_id`` label is missing or not
    in ``registered_workspace_ids`` (i.e. the workspace was unregistered or
    the label is corrupt). Containers of registered workspaces are NEVER
    touched — even stopped ones (their workspace may just be idle).

    Fail-closed on an empty registry: an empty (or ``None``) id set returns a
    no-op, so a bad/racing registry read can never orphan-storm the daemon
    (matches the sibling sweeps' ``[]`` ⇒ no-op behaviour).

    This sweep is **teardown authority for orphans**, so the kill is
    intentionally NOT class-gated (no ``_gc_should_skip``/own_lifecycle gate,
    which would exempt resource containers forever and leak orphans). The only
    thing that may spare an orphan is the age gate below.

    Age gate: an orphan container whose creation time is known and younger than
    ``max_age_s`` is kept (its workspace may still be mid-registration). A
    missing/unparseable/future creation time is treated as eligible so the
    orphan kill is never gated away by clock skew or absent metadata.

    Never raises — per-container failures are collected into ``detail``.

    Args:
        registered_workspace_ids: iterable of workspace ids considered
            in-use (their resource containers must be kept).
        max_age_s: minimum orphan age (seconds) before removal.

    Returns:
        dict: ``{"removed": int, "skipped_in_use": int, "detail": str}``.
    """
    registered = {str(ws) for ws in (registered_workspace_ids or [])}
    if not registered:
        # Fail-closed: an empty (or None) registry is indistinguishable from a
        # bad/racing read, so never orphan-storm the daemon (matches the sibling
        # sweeps' ``[]`` \u21d2 no-op behaviour).
        return {
            "removed": 0,
            "skipped_in_use": 0,
            "detail": "registry empty; sweep skipped",
        }
    removed = 0
    skipped = 0
    detail = ""
    if docker is None:
        return {"removed": 0, "skipped_in_use": 0, "detail": "docker SDK not installed"}
    try:
        client = docker.from_env()
    except Exception as exc:
        return {
            "removed": 0,
            "skipped_in_use": 0,
            "detail": f"docker unavailable: {exc}",
        }
    try:
        containers = client.containers.list(
            all=True,
            filters={"label": ResourceContainerManager.RESOURCE_LABEL},
        )
    except Exception as exc:
        return {
            "removed": 0,
            "skipped_in_use": 0,
            "detail": f"failed to list resource containers: {exc}",
        }
    now = datetime.now(timezone.utc)
    for container in containers:
        ws_id = (container.labels or {}).get(
            ResourceContainerManager.WORKSPACE_LABEL
        )
        if ws_id is None or str(ws_id) not in registered:
            # Age gate: keep an orphan whose creation time is known and young
            # (its workspace may still be mid-registration). No/unparseable
            # timestamp => eligible, so the orphan kill is never gated away.
            created = _resource_container_created_at(container)
            if (
                created is not None
                and 0 <= (now - created).total_seconds() < max_age_s
            ):
                skipped += 1
                continue
            # Route the orphan destroy through the lifecycle funnel: an explicit
            # reap intent always wins (ONE CONTAINER_LIFECYCLE event).  A
            # (defensive) non-destroy decision is HONOURED -- the orphan is left.
            from infra.container_lifecycle import (
                ContainerIntent as _CLIntent,
                ContainerLifecycle as _CLLifecycle,
            )
            _orphan_decision = _CLLifecycle.reconcile(
                container,
                None,
                _CLIntent(
                    kind="reap",
                    explicit=True,
                    reason="resource_orphan_sweep",
                    force=True,
                    workspace_id=(str(ws_id) if ws_id is not None else None),
                ),
            )
            if not _orphan_decision.destroys:
                detail = _join_detail(
                    detail,
                    f"skipped {getattr(container, 'id', '?')}: "
                    f"lifecycle {_orphan_decision.action}",
                )
                continue
            emit_destroy_audit(
                audit_event,
                "resource_container_manager.sweep_stale_resource_containers",
                container, reason="resource_orphan_sweep")
            try:
                container.remove(force=True)
                removed += 1
            except Exception as exc:
                detail = _join_detail(
                    detail,
                    f"failed to remove {getattr(container, 'id', '?')}: {exc}",
                )
        else:
            skipped += 1
    return {"removed": removed, "skipped_in_use": skipped, "detail": detail}


def provision_workspace_resource(workspace_id, workspace_path, session_permissions=None):
    """Provision the hidden git resource container for a workspace (best-effort).

    Thin lifecycle wrapper used by registration call-sites (the resolve-path
    endpoint, setup_workspace, ...): resolves the graded network mode via
    ``security_gate.resolve_container_config`` (anything other than an
    explicit ``bridge`` grant stays ``'none'``), builds a
    :class:`ResourceContainerManager` for the workspace and calls
    ``ensure_resource('git')``.

    NEVER raises: any failure (docker SDK absent, daemon unreachable, policy
    deny, ...) is logged via ``_LOG`` and reported as a structured
    ``{"mode": "unavailable", "detail": ...}`` result so callers can keep
    serving without the resource.

    Args:
        workspace_id: The workspace id the resource container is scoped to.
        workspace_path: Host path of the workspace root.
        session_permissions: Optional session/workspace permissions dict used
            to resolve the network mode; ``None`` yields ``'none'``.

    Returns:
        dict: ``ensure_resource('git')`` result (normally with ``mode``
        ``'containerized'``), or ``{"mode": "unavailable", "detail": str}``
        on any failure.
    """
    network_mode = "none"
    try:
        from security.security_gate import (
            ContainerConfig,
            get_workspace_capabilities,
            resolve_container_config,
        )

        capabilities = get_workspace_capabilities(workspace_id)
        config = resolve_container_config(
            session_permissions or {},
            capabilities,
            LIFECYCLE_RESOURCE,
            session_id=None,
            workspace_id=workspace_id,
            use_disk=True,
        )
        if isinstance(config, ContainerConfig):
            resolved = config.network_mode
            if resolved in ("bridge", "none"):
                network_mode = resolved
    except Exception as exc:
        _LOG.warning(
            "provision_workspace_resource: could not resolve network mode for "
            "workspace %s (defaulting to 'none'): %s",
            workspace_id,
            exc,
        )
    try:
        manager = ResourceContainerManager(
            workspace_id,
            workspace_path,
            network_mode=network_mode,
            image=RESOURCE_IMAGE_TAG,
            vault_root=os.path.join(os.path.expanduser("~"), ".thoughtmachine"),
            session_config={},
            session_id=None,
            session_permissions=session_permissions,
        )
        return manager.ensure_resource("git")
    except Exception as exc:
        _LOG.warning(
            "provision_workspace_resource: failed to provision git resource "
            "for workspace %s: %s",
            workspace_id,
            exc,
        )
        return {"mode": "unavailable", "detail": str(exc)}


def prune_unreferenced_resource_images():
    """Prune the shared resource image once no resource container remains.

    Lists every container carrying the ``thoughtmachine.resource`` label.  When
    NONE remain anywhere (i.e. every workspace was decommissioned or swept),
    the shared ``RESOURCE_IMAGE_TAG`` image is KEPT: it is a protected global
    resource image (``GLOBAL_RESOURCE_IMAGES``), so this conservative prune
    NEVER removes it — only an explicit global lifecycle operation may remove
    or rebuild it.  (A non-protected image would be removed if present and the
    ``_RESOURCE_IMAGE_READY`` cache reset so it is re-built on demand.)  When
    resource containers still exist the image is deliberately KEPT (it is
    shared, not per-workspace).

    NEVER raises — failures are collected into ``detail``.

    Returns:
        dict: ``{"removed_images": list, "remaining_containers": int,
        "detail": str}``.  When the docker SDK is unavailable or the daemon
        cannot be reached, ``{"removed_images": [], "remaining_containers": 0,
        "detail": "docker unavailable"}``.
    """
    global _RESOURCE_IMAGE_READY
    removed_images = []
    detail = ""
    if docker is None:
        return {
            "removed_images": [],
            "remaining_containers": 0,
            "detail": "docker unavailable",
        }
    try:
        client = docker.from_env()
    except Exception as exc:
        return {
            "removed_images": [],
            "remaining_containers": 0,
            "detail": "docker unavailable",
        }
    try:
        containers = client.containers.list(
            all=True,
            filters={"label": ResourceContainerManager.RESOURCE_LABEL},
        )
    except Exception as exc:
        return {
            "removed_images": [],
            "remaining_containers": 0,
            "detail": f"failed to list resource containers: {exc}",
        }
    remaining = len(containers)
    if remaining == 0:
        if is_global_resource_image(RESOURCE_IMAGE_TAG):
            detail = _join_detail(
                detail,
                f"global resource image {RESOURCE_IMAGE_TAG} is protected — kept",
            )
        else:
            try:
                client.images.get(RESOURCE_IMAGE_TAG)
                try:
                    client.images.remove(RESOURCE_IMAGE_TAG, force=True)
                    removed_images.append(RESOURCE_IMAGE_TAG)
                    _RESOURCE_IMAGE_READY = False
                except Exception as exc:
                    detail = _join_detail(
                        detail, f"failed to remove resource image: {exc}"
                    )
            except Exception as exc:
                # Image missing (or probe failed) — nothing to remove.
                detail = _join_detail(detail, f"resource image not present: {exc}")
    else:
        detail = _join_detail(
            detail, f"{remaining} resource container(s) still in use — image kept"
        )
    return {
        "removed_images": removed_images,
        "remaining_containers": remaining,
        "detail": detail,
    }
