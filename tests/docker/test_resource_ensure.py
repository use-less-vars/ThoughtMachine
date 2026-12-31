"""Pure-unit tests for ``ResourceContainerManager.ensure_resource``.

No Docker daemon required: the ``docker`` module attribute is replaced with
fakes that mirror the SDK surface the manager actually touches (``from_env``,
``client.containers.list/run``, ``client.images.get/build``).

These tests deliberately use their OWN fakes (no imports from
``test_resource_image_ensure``) so the suites stay independent.
"""

import logging
import os
import shutil
from pathlib import Path

import pytest

import infra.resource_container_manager as rcm


_REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from docker.errors import ImageNotFound
except Exception:  # pragma: no cover - docker SDK absent
    ImageNotFound = Exception


# ------------------------------------------------------------------ fakes


class _FakeImageRef:
    """``container.image`` fake — only ``.id`` is used."""

    def __init__(self, image_id):
        self.id = image_id


class _FakeImage:
    """Image fake with ``.id``, ``.labels`` and ``.attrs``.

    ``attrs`` defaults to an EMPTY but READABLE ``Config.Env`` list; pass your
    own dict (e.g. ``{}``) to model an image whose attrs cannot be read.
    """

    def __init__(self, image_id="sha256:img-current", labels=None, attrs=None):
        self.id = image_id
        self.labels = labels or {}
        if attrs is None:
            attrs = {"Config": {"Env": []}}
        self.attrs = attrs


class _FakeImages:
    """``client.images`` fake with ``get(tag)`` and ``build(**kwargs)``.

    Tag-aware for the two-stage resource image build:
    ``tm-workspace-runtime:latest`` is modelled by ``runtime_labels`` and
    ``tm-resource-git`` by ``labels`` (both share ``image_id``; this suite
    never distinguishes their ids).
    """

    def __init__(
        self,
        present=True,
        image_id="sha256:img-current",
        labels=None,
        runtime_labels=None,
        build_error=None,
        get_error=None,
        image_attrs=None,
    ):
        self.present = present
        self.image_id = image_id
        self.labels = labels
        self.runtime_labels = runtime_labels
        self.build_error = build_error
        self.get_error = get_error
        self.image_attrs = image_attrs
        self.build_calls = []
        self.build_context_listings = []

    def get(self, tag):
        if self.get_error is not None:
            raise self.get_error
        if not self.present:
            raise ImageNotFound(tag)
        if tag == rcm.RUNTIME_IMAGE_TAG:
            return _FakeImage(
                self.image_id, self.runtime_labels, attrs=self.image_attrs
            )
        return _FakeImage(self.image_id, self.labels, attrs=self.image_attrs)

    def build(self, **kwargs):
        self.build_calls.append(kwargs)
        if "path" in kwargs:
            self.build_context_listings.append(
                sorted(os.listdir(kwargs["path"]))
            )
        if self.build_error is not None:
            raise self.build_error
        # simulate docker: the built image exists after a successful build,
        # labelled with the labels that were passed to build().
        self.present = True
        if kwargs.get("tag") == rcm.RUNTIME_IMAGE_TAG:
            self.runtime_labels = kwargs.get("labels") or {}
        else:
            self.labels = kwargs.get("labels") or {}
        return _FakeImage(self.image_id, kwargs.get("labels") or {}), []


class _FakeContainer:
    """Container fake with start()/remove() recording + error injection."""

    def __init__(
        self,
        container_id,
        name=None,
        image_id="sha256:img-current",
        status="running",
        labels=None,
        attrs=None,
        start_error=None,
        remove_error=None,
    ):
        self.id = container_id
        self.name = name
        self.image = _FakeImageRef(image_id)
        self.status = status
        self.labels = labels or {}
        self.attrs = attrs or {}
        self.start_error = start_error
        self.remove_error = remove_error
        self.start_calls = 0
        self.remove_calls = 0

    def start(self):
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error
        self.status = "running"

    def remove(self, force=False):
        self.remove_calls += 1
        if self.remove_error is not None:
            raise self.remove_error


class _FakeContainers:
    """``client.containers`` fake with ``list`` and ``run``."""

    def __init__(self, containers=None, run_error=None):
        self.containers = list(containers or [])
        self.run_error = run_error
        self.run_calls = []
        self._next_id = 1

    def list(self, all=True, filters=None):
        return list(self.containers)

    def run(self, *args, **kwargs):
        # The shared create primitive (``infra.container_create``) calls
        # ``containers.run(image, command, ...)`` with those two positionally;
        # fold them back into the recorded kwargs so the call still exposes
        # ``image``/``command`` under their historical kwarg names.
        if args:
            kwargs.setdefault("image", args[0])
        if len(args) > 1:
            kwargs.setdefault("command", args[1])
        self.run_calls.append(kwargs)
        if self.run_error is not None:
            raise self.run_error
        container = _FakeContainer(
            container_id=f"new-{self._next_id}",
            name=kwargs.get("name"),
            image_id=kwargs.get("image", rcm.RESOURCE_IMAGE_TAG),
            status="running",
            labels=kwargs.get("labels") or {},
        )
        self._next_id += 1
        self.containers.append(container)
        return container


class _FakeClient:
    def __init__(self, images=None, containers=None):
        self.images = images
        self.containers = containers if containers is not None else _FakeContainers()

    def ping(self):
        return True


class _FakeDockerModule:
    """Stands in for the ``docker`` module: ``from_env()`` -> client."""

    def __init__(
        self,
        images=None,
        containers=None,
        from_env_error=None,
        from_env_returns_none=False,
    ):
        self.images = images
        self.containers = containers
        self.from_env_error = from_env_error
        self.from_env_returns_none = from_env_returns_none
        self.from_env_calls = 0

    def from_env(self):
        self.from_env_calls += 1
        if self.from_env_error is not None:
            raise self.from_env_error
        if self.from_env_returns_none:
            return None
        return _FakeClient(self.images, self.containers)


# --------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _reset_image_ready():
    """Isolate the module-level image-readiness cache per test."""
    rcm._RESOURCE_IMAGE_READY = False
    yield
    rcm._RESOURCE_IMAGE_READY = False


@pytest.fixture(autouse=True)
def _vault_resource_files(tmp_path, monkeypatch):
    """Point rcm's VAULT_* build inputs at a tmp vault seeded from the repo
    seeds (resources/ + requirements.txt). Production reads VAULT_* only —
    the repo files are seeds. Identical bytes -> identical build hashes."""
    vault_dir = tmp_path / "docker" / "resource"
    vault_dir.mkdir(parents=True)
    shutil.copy2(_REPO_ROOT / "resources" / "default_dockerfile.txt", vault_dir / "default_runtime.Dockerfile")
    shutil.copy2(_REPO_ROOT / "resources" / "git_resource_overlay_dockerfile.txt", vault_dir / "git_overlay.Dockerfile")
    shutil.copy2(_REPO_ROOT / "requirements.txt", vault_dir / "requirements.txt")
    monkeypatch.setattr(rcm, "VAULT_RESOURCE_DIR", str(vault_dir))
    monkeypatch.setattr(rcm, "VAULT_REQUIREMENTS", str(vault_dir / "requirements.txt"))
    monkeypatch.setattr(rcm, "VAULT_RUNTIME_DOCKERFILE", str(vault_dir / "default_runtime.Dockerfile"))
    monkeypatch.setattr(rcm, "VAULT_OVERLAY_DOCKERFILE", str(vault_dir / "git_overlay.Dockerfile"))
    yield vault_dir


def _repo_build_hash():
    return rcm.compute_resource_build_hash(
        rcm.VAULT_REQUIREMENTS, rcm.VAULT_RUNTIME_DOCKERFILE
    )


def _overlay_build_hash(image_id="sha256:img-current"):
    return rcm.compute_git_overlay_build_hash(
        rcm.VAULT_REQUIREMENTS,
        rcm.VAULT_RUNTIME_DOCKERFILE,
        rcm.VAULT_OVERLAY_DOCKERFILE,
        image_id,
    )


def _labels_for(mgr, kind="git"):
    return {
        mgr.WORKSPACE_LABEL: mgr.workspace_id,
        mgr.RESOURCE_LABEL: kind,
        mgr.CONTAINER_NAME_LABEL: mgr.container_name,
    }


def _make_manager(monkeypatch, images=None, containers=None, docker_mod=None,
                  session_permissions=None, network_mode="none"):
    if docker_mod is None:
        docker_mod = _FakeDockerModule(images=images, containers=containers)
    monkeypatch.setattr(rcm, "docker", docker_mod)
    return rcm.ResourceContainerManager(
        workspace_id="ws-1",
        workspace_path="/tmp/tm-ensure-ws",
        network_mode=network_mode,
        session_permissions=session_permissions,
    )


def _images_present(image_id="sha256:img-current", get_error=None,
                    image_attrs=None):
    # Both resource images are present and current: the runtime base carries
    # the runtime build hash, the overlay the overlay build hash (which also
    # covers the runtime image id).
    return _FakeImages(
        present=True,
        image_id=image_id,
        labels={rcm.RESOURCE_BUILD_HASH_LABEL: _overlay_build_hash(image_id)},
        runtime_labels={rcm.RESOURCE_BUILD_HASH_LABEL: _repo_build_hash()},
        get_error=get_error,
        image_attrs=image_attrs,
    )


# ------------------------------------------------------------------ tests


def test_unknown_resource_unavailable(monkeypatch):
    mgr = _make_manager(monkeypatch, images=_images_present())
    result = mgr.ensure_resource("nope")
    assert result == {
        "mode": "unavailable",
        "container_id": None,
        "status": None,
        "image": None,
        "detail": "unknown resource 'nope'",
        "failure_reason": "unknown_resource",
        "fallback_used": False,
    }


def test_docker_none_host_fallback(monkeypatch):
    mgr = _make_manager(monkeypatch, images=_images_present())
    monkeypatch.setattr(rcm, "docker", None)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "host_fallback"
    assert "docker build -t tm-resource-git" in result["detail"]


def test_from_env_raises_host_fallback(monkeypatch):
    docker_mod = _FakeDockerModule(images=_images_present())
    mgr = _make_manager(monkeypatch, docker_mod=docker_mod)
    docker_mod.from_env_error = RuntimeError("no daemon")
    result = mgr.ensure_resource("git")
    assert result["mode"] == "host_fallback"
    assert "docker build -t tm-resource-git" in result["detail"]
    assert docker_mod.from_env_calls >= 1


def test_image_missing_builds_and_creates(monkeypatch):
    images = _FakeImages(present=False)
    containers = _FakeContainers()
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    # Two-stage build: the runtime base first, then the git overlay on top.
    assert len(images.build_calls) == 2
    runtime_call, overlay_call = images.build_calls
    assert runtime_call["tag"] == rcm.RUNTIME_IMAGE_TAG
    assert runtime_call["dockerfile"] == "Dockerfile"
    assert runtime_call["labels"] == {
        rcm.RESOURCE_BUILD_HASH_LABEL: _repo_build_hash()
    }
    assert overlay_call["tag"] == rcm.RESOURCE_IMAGE_TAG
    assert overlay_call["dockerfile"] == "Dockerfile"
    assert overlay_call["buildargs"] == {"BASE_IMAGE": rcm.RUNTIME_IMAGE_TAG}
    assert overlay_call["labels"] == {
        rcm.RESOURCE_BUILD_HASH_LABEL: _overlay_build_hash("sha256:img-current")
    }
    assert len(containers.run_calls) == 1
    assert result == {
        "mode": "containerized",
        "container_id": "new-1",
        "status": "running",
        "image": rcm.RESOURCE_IMAGE_TAG,
        "detail": "",
        "failure_reason": None,
        "fallback_used": False,
    }


def test_image_build_fails_host_fallback(monkeypatch):
    images = _FakeImages(present=False, build_error=RuntimeError("build boom"))
    containers = _FakeContainers()
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "host_fallback"
    assert "docker build -t tm-resource-git" in result["detail"]
    assert len(images.build_calls) == 1
    assert len(containers.run_calls) == 0


def test_container_missing_creates(monkeypatch):
    images = _images_present()
    containers = _FakeContainers()
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert result["container_id"] == "new-1"
    assert len(containers.run_calls) == 1


def test_container_stopped_is_started(monkeypatch):
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _FakeContainer(
        container_id="c-stop",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="exited",
        labels=_labels_for(mgr),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-stop"
    assert container.start_calls == 1
    assert len(containers.run_calls) == 0


def test_stale_image_recreated(monkeypatch):
    images = _images_present(image_id="sha256:img-current")
    mgr = _make_manager(monkeypatch, images=images)
    container = _FakeContainer(
        container_id="c-old",
        name=mgr.container_name,
        image_id="sha256:img-old",
        status="running",
        labels=_labels_for(mgr),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)
    result = mgr.ensure_resource("git")
    assert container.remove_calls == 1
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] == "new-1"


def test_wrong_kind_container_recreated(monkeypatch):
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _FakeContainer(
        container_id="c-py",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=_labels_for(mgr, kind="python"),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)
    result = mgr.ensure_resource("git")
    assert container.remove_calls == 1
    assert len(containers.run_calls) == 1
    assert result["container_id"] == "new-1"


def test_container_create_fails_host_fallback(monkeypatch):
    images = _images_present()
    containers = _FakeContainers(run_error=RuntimeError("run boom"))
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "host_fallback"
    assert "failed to create resource container" in result["detail"]
    assert "run boom" in result["detail"]


def test_correct_container_reused(monkeypatch):
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _FakeContainer(
        container_id="c-ok",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=_labels_for(mgr),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-ok"
    assert container.start_calls == 0
    assert len(containers.run_calls) == 0


def test_policy_denied_unavailable(monkeypatch):
    images = _images_present()
    mgr = _make_manager(
        monkeypatch,
        images=images,
        session_permissions={"git": "banned"},
    )
    result = mgr.ensure_resource("git")
    assert result["mode"] == "unavailable"
    assert "disabled/denied" in result["detail"]
    assert "git" in result["detail"].lower()


def test_policy_allows_container(monkeypatch):
    images = _images_present()
    containers = _FakeContainers()
    mgr = _make_manager(
        monkeypatch,
        images=images,
        containers=containers,
        session_permissions={"container": True, "network": "none", "git": True},
    )
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert len(containers.run_calls) == 1


def test_images_get_error_guarded(monkeypatch):
    images = _images_present(get_error=RuntimeError("images.get boom"))
    mgr = _make_manager(monkeypatch, images=images)
    container = _FakeContainer(
        container_id="c-ok",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=_labels_for(mgr),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)
    # Warm the image cache so ensure_resource skips _ensure_resource_image's
    # images.get; the failure then surfaces only in the stale-image check,
    # which must be guarded (never raises, never blocks reuse).
    rcm._RESOURCE_IMAGE_READY = True
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-ok"
    assert len(containers.run_calls) == 0


def test_vault_authoritative_build_context_only(monkeypatch):
    """Both build stages stage their context from the VAULT_* source files —
    a fresh temp dir (never the vault dir itself, never the repo seeds)."""
    images = _FakeImages(present=False)
    containers = _FakeContainers()
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert len(images.build_calls) == 2
    runtime_kwargs, overlay_kwargs = images.build_calls
    repo_resources_dir = os.path.dirname(rcm.REPO_RUNTIME_DOCKERFILE)
    for kwargs in (runtime_kwargs, overlay_kwargs):
        assert kwargs["path"] != rcm.VAULT_RESOURCE_DIR
        assert kwargs["path"] != rcm._REPO_ROOT
        assert repo_resources_dir not in kwargs["path"]
    # stage 1 context: requirements.txt + Dockerfile (runtime base)
    assert images.build_context_listings[0] == ["Dockerfile", "requirements.txt"]
    # stage 2 context: Dockerfile only (git tooling overlay)
    assert images.build_context_listings[1] == ["Dockerfile"]


def test_vault_missing_fail_closed_no_build(monkeypatch, tmp_path):
    """Missing vault sources fail CLOSED: _ensure_resource_image returns False
    and NOTHING is built — there is no fallback to the repo seeds."""
    missing = tmp_path / "empty-vault"
    monkeypatch.setattr(rcm, "VAULT_REQUIREMENTS", str(missing / "requirements.txt"))
    monkeypatch.setattr(rcm, "VAULT_RUNTIME_DOCKERFILE", str(missing / "default_runtime.Dockerfile"))
    monkeypatch.setattr(rcm, "VAULT_OVERLAY_DOCKERFILE", str(missing / "git_overlay.Dockerfile"))
    images = _FakeImages(present=False)
    containers = _FakeContainers()
    monkeypatch.setattr(rcm, "docker", _FakeDockerModule(images=images, containers=containers))
    assert rcm._ensure_resource_image() is False
    assert images.build_calls == []
    assert containers.run_calls == []


def test_vault_seed_divergence_reported_never_raises(monkeypatch, tmp_path):
    """Divergence is REPORT-only: report_vault_seed_divergence() lists the
    drifted vault file (never raises) and the vault copy stays authoritative
    for builds."""
    (Path(rcm.VAULT_REQUIREMENTS).parent / "requirements.txt").write_bytes(
        b"# drifted seed\n"
    )
    diverged = rcm.report_vault_seed_divergence()
    assert "requirements.txt" in diverged  # byte mismatch -> plain label
    assert "default_runtime.Dockerfile" not in diverged
    assert "git_overlay.Dockerfile" not in diverged
    # divergence never blocks or redirects the build — the vault copy is used
    images = _FakeImages(present=False)
    containers = _FakeContainers()
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    result = mgr.ensure_resource("git")
    assert result["mode"] == "containerized"
    assert len(images.build_calls) == 2


def test_vault_seed_divergence_empty_when_matching(monkeypatch):
    """With the vault seeded byte-identical to the repo seeds (the autouse
    fixture's baseline), divergence reporting returns []."""
    assert rcm.report_vault_seed_divergence() == []


# ------------------------------------------------------- permission fingerprint


def test_revoked_network_grant_is_not_reused(monkeypatch):
    """R3 (grants narrow, never widen): a resource container created while the
    workspace had a network grant must NOT be reused after the grant is
    revoked.

    The manager re-derives the effective envelope on every call (its
    ``network_mode`` is 'none' here, exactly as ``provision_workspace_resource``
    / ``tools/git_info_tool`` resolve it from a network-denied permission
    profile), while the live container was created with ``bridge``.  Reuse
    must therefore be refused: the drifted container is removed and a fresh
    container is created with the NARROWED network mode.
    """
    images = _images_present()
    mgr = _make_manager(
        monkeypatch,
        images=images,
        session_permissions={"container": True, "network": "none", "git": True},
    )
    assert mgr.network_mode == "none"
    container = _FakeContainer(
        container_id="c-bridge",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=mgr._labels(),
        attrs={"HostConfig": {"NetworkMode": "bridge"}},
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, (
        "network-drifted resource container was reused instead of removed: "
        f"result={result!r}"
    )
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-bridge"
    assert containers.run_calls[0].get("network_mode") == "none"


def test_narrower_live_envelope_is_reused(monkeypatch):
    """The envelope comparison is ONE-WAY: a live container NARROWER than the
    current grant is not drift.

    The admission gate may narrow a create via ``Transform``, so a container
    can legitimately end up on ``none`` while the resolved grant is
    ``bridge``.  Treating that as stale would reap+recreate the container on
    every call (an endless create/reap thrash within one grant).
    """
    images = _images_present()
    mgr = _make_manager(
        monkeypatch,
        images=images,
        session_permissions={"container": True, "network": "bridge", "git": True},
        network_mode="bridge",
    )
    assert mgr.network_mode == "bridge"
    container = _FakeContainer(
        container_id="c-narrow",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=mgr._labels(),
        attrs={"HostConfig": {"NetworkMode": "none"}},
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-narrow"


class _UnreadableAttrsContainer(_FakeContainer):
    """A container whose ``attrs`` cannot be READ at all.

    Mirrors the docker SDK's ``attrs`` property, which re-inspects the
    container via the daemon and raises when that inspect fails.  The legacy
    read paths (``_hardening_conformance`` / ``_exec_live_isolation``) each
    catch this and report the distinct ``attrs_unreadable`` /
    ``(None, None)`` "cannot tell" verdicts.
    """

    @property
    def attrs(self):
        raise RuntimeError("daemon refused container inspect")

    @attrs.setter
    def attrs(self, _value):
        pass


def test_unreadable_attrs_container_is_not_reused(monkeypatch, caplog):
    """R3: ``attrs_unreadable`` is FAIL-CLOSED for resource placement.

    An unreadable container is UNKNOWN authority -- neither conformant nor
    drifted -- and unknown authority is not a birth certificate.  So a
    container we cannot inspect must NOT be handed back for reuse: it is
    marked stale, reaped through the lifecycle funnel and recreated under the
    envelope resolved now.  (Legacy fail-soft reuse filtered the
    ``attrs_unreadable`` sentinel out and reused it; that soft spot is
    exactly what the 2026-12-22 ruling closed.)
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _UnreadableAttrsContainer(
        container_id="c-unreadable",
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=mgr._labels(),
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.WARNING):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, (
        "unreadable-attrs resource container was reused instead of removed: "
        f"result={result!r}"
    )
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-unreadable"
    # The recreate happens under the grant resolved NOW (never a widened one).
    assert containers.run_calls[0]["network_mode"] == mgr.network_mode == "none"
    # The audit/log line must NAME the fail-closed verdict token at WARNING.
    assert any(
        rec.levelno == logging.WARNING and "attrs_unreadable" in rec.getMessage()
        for rec in caplog.records
    ), f"no attrs_unreadable WARNING logged: {[r.getMessage() for r in caplog.records]!r}"


def _live_container(mgr, attrs, container_id="c-live"):
    """A matching container carrying the given live attrs."""
    return _FakeContainer(
        container_id=container_id,
        name=mgr.container_name,
        image_id="sha256:img-current",
        status="running",
        labels=mgr._labels(),
        attrs=attrs,
    )


def test_extra_live_bind_mount_is_not_reused(monkeypatch):
    """MOUNTS axis: an extra live bind mount is drift -> reap + recreate."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "Mounts": [
                {"Type": "bind", "Destination": "/workspace", "RW": True},
                {"Type": "bind", "Destination": "/host-secrets", "RW": True},
            ]
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-live"


def test_bind_mount_at_expected_tmpfs_destination_is_not_reused(monkeypatch):
    """MOUNTS axis: the expected tmpfs destinations tolerate ONLY tmpfs.

    A bind mount at ``/tmp`` (Source = the workspace path) is drift, even
    though ``/tmp`` is an expected destination.
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": mgr.workspace_path,
                    "Destination": "/workspace",
                    "RW": True,
                },
                {
                    "Type": "bind",
                    "Source": mgr.workspace_path,
                    "Destination": "/tmp",
                    "RW": True,
                },
            ]
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-live"


def test_exact_workspace_mount_only_is_reused(monkeypatch):
    """MOUNTS axis: the /workspace mount we create ourselves is not drift."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": mgr.workspace_path,
                    "Destination": "/workspace",
                    "RW": True,
                }
            ]
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


def test_workspace_mount_from_another_host_source_is_not_reused(monkeypatch):
    """MOUNTS axis compares the MOUNT, not the target string.

    Destination is the expected ``/workspace`` but the SOURCE is another host
    directory -> drift (the hole when only the Destination was compared).
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/some/other/host/dir",
                    "Destination": "/workspace",
                    "RW": True,
                }
            ]
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["container_id"] != "c-live"


def test_image_env_keys_plus_create_path_keys_is_reused(monkeypatch):
    """ENV-KEY axis: image-declared keys + create-path keys are NOT drift.

    A real container's ``Config.Env`` is the IMAGE's ``ENV`` keys PLUS the keys
    the create path passes; comparing against the create-path keys alone would
    mark a freshly created container stale on every ensure.
    """
    images = _images_present(
        image_attrs={"Config": {"Env": ["HOME=/home/agent", "PATH=/usr/local/bin"]}}
    )
    mgr = _make_manager(monkeypatch, images=images)
    expected_keys = sorted(
        mgr._expected_resource_env_keys() | {"HOME", "PATH"}
    )
    container = _live_container(
        mgr,
        {"Config": {"Env": [f"{key}=value-for-{key}" for key in expected_keys]}},
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


def test_unreadable_image_env_keys_is_not_reused(monkeypatch, caplog):
    """ENV-KEY axis is FAIL-CLOSED when the image's env keys are unreadable."""
    images = _images_present(image_attrs={})
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr, {"Config": {"Env": ["THOUGHTMACHINE_WORKSPACE_ID=ws-1"]}}
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.WARNING):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["container_id"] != "c-live"
    assert any(
        rec.levelno == logging.WARNING and "image_env_unreadable" in rec.getMessage()
        for rec in caplog.records
    ), f"no image_env_unreadable WARNING: {[r.getMessage() for r in caplog.records]!r}"


def test_writable_rootfs_is_not_reused(monkeypatch):
    """FS-MODE axis: ReadonlyRootfs present but not True is drift."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr, {"HostConfig": {"ReadonlyRootfs": False, "NetworkMode": "none"}}
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["container_id"] != "c-live"


def test_extra_env_key_is_not_reused_and_value_never_logged(monkeypatch, caplog):
    """ENV-KEY axis: an extra live KEY is drift; the VALUE never reaches a log."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "Config": {
                "Env": [
                    "THOUGHTMACHINE_WORKSPACE_ID=ws-1",
                    "SOME_SECRET=do-not-leak-1234",
                ]
            }
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.DEBUG):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["container_id"] != "c-live"
    messages = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "SOME_SECRET" in messages
    assert "do-not-leak-1234" not in messages


def test_identity_env_only_is_reused(monkeypatch):
    """ENV-KEY axis: exactly what the create path stamps is NOT drift.

    The expected key NAMES are derived from the manager's own helper (the same
    seam the create path uses), never a hardcoded guess, so a freshly created
    container can never be marked stale on this axis.
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    expected_keys = sorted(mgr._expected_resource_env_keys())
    assert expected_keys, "expected at least one stamped identity env key"
    container = _live_container(
        mgr,
        {"Config": {"Env": [f"{key}=value-for-{key}" for key in expected_keys]}},
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


# ------------------------------------------------------------ HARDENING axis


def test_cap_drop_without_all_is_not_reused(monkeypatch, caplog):
    """HARDENING axis: ``HostConfig.CapDrop`` present but lacking ``"ALL"``.

    A container that did not drop ALL capabilities is strictly weaker than a
    fresh create would be, so it is stale: reaped through the lifecycle funnel
    and recreated -- never reused.
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr, {"HostConfig": {"CapDrop": ["NET_RAW"], "NetworkMode": "none"}}
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.WARNING):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, (
        "cap_drop-drifted resource container was reused instead of removed: "
        f"result={result!r}"
    )
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-live"
    # The WARNING names the failed AXIS and the container id.
    assert any(
        rec.levelno == logging.WARNING
        and "cap_drop" in rec.getMessage()
        and "c-live" in rec.getMessage()
        for rec in caplog.records
    ), f"no cap_drop WARNING: {[r.getMessage() for r in caplog.records]!r}"


def test_security_opt_without_no_new_privileges_is_not_reused(monkeypatch, caplog):
    """HARDENING axis: ``HostConfig.SecurityOpt`` present but empty is drift."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr, {"HostConfig": {"SecurityOpt": [], "NetworkMode": "none"}}
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.WARNING):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, f"result={result!r}"
    assert len(containers.run_calls) == 1
    assert result["container_id"] != "c-live"
    assert any(
        rec.levelno == logging.WARNING
        and "security_opt" in rec.getMessage()
        and "c-live" in rec.getMessage()
        for rec in caplog.records
    ), f"no security_opt WARNING: {[r.getMessage() for r in caplog.records]!r}"


def test_conformant_hardening_is_reused(monkeypatch):
    """HARDENING axis: the recipe's own values are NOT drift (no over-reap)."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "HostConfig": {
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "NetworkMode": "none",
            }
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


def test_cap_drop_superset_is_reused(monkeypatch):
    """HARDENING axis: a SUPERSET of the dropped caps is not drift."""
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    container = _live_container(
        mgr,
        {
            "HostConfig": {
                "CapDrop": ["ALL", "NET_RAW"],
                "SecurityOpt": ["no-new-privileges:true"],
                "NetworkMode": "none",
            }
        },
    )
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


def test_absent_hardening_keys_are_skipped_and_reused(monkeypatch):
    """HARDENING axis: ABSENT ``CapDrop`` / ``SecurityOpt`` => axis SKIPPED.

    This is ``_hardening_conformance``'s own absent-vs-present rule, asserted
    directly so the skip is MEASURED (not assumed) before the reuse assertion.
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    attrs = {"HostConfig": {"NetworkMode": "none"}}
    container = _live_container(mgr, attrs)
    # The canonical predicate skips BOTH absent axes -> nothing failed.
    assert rcm._hardening_conformance(
        container, rcm._expected_hardening_recipe()
    ) == []
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    result = mgr.ensure_resource("git")

    assert container.remove_calls == 0
    assert len(containers.run_calls) == 0
    assert result["mode"] == "containerized"
    assert result["container_id"] == "c-live"


def test_hardening_sentinel_attrs_unreadable_is_not_reused(monkeypatch, caplog):
    """HARDENING axis is FAIL-CLOSED on the ``attrs_unreadable`` sentinel.

    The predicate reports UNREADABLE attrs as the DISTINCT sentinel
    ``["attrs_unreadable"]``.  An unverifiable container is UNKNOWN authority
    and is not reused: the axis marks it stale and the WARNING NAMES the
    sentinel.
    """
    images = _images_present()
    mgr = _make_manager(monkeypatch, images=images)
    monkeypatch.setattr(
        rcm, "_hardening_conformance", lambda ctr, recipe: ["attrs_unreadable"]
    )
    container = _live_container(mgr, {"HostConfig": {"NetworkMode": "none"}})
    containers = _FakeContainers([container])
    monkeypatch.setattr(mgr.client, "containers", containers)

    with caplog.at_level(logging.WARNING):
        result = mgr.ensure_resource("git")

    assert container.remove_calls == 1, (
        "unverifiable-hardening resource container was reused: "
        f"result={result!r}"
    )
    assert len(containers.run_calls) == 1
    assert result["mode"] == "containerized"
    assert result["container_id"] != "c-live"
    assert any(
        rec.levelno == logging.WARNING
        and "attrs_unreadable" in rec.getMessage()
        and "c-live" in rec.getMessage()
        for rec in caplog.records
    ), f"no attrs_unreadable WARNING: {[r.getMessage() for r in caplog.records]!r}"


# ------------------------------------------------- stale image-readiness cache
#
# ``_RESOURCE_IMAGE_READY`` is a module-level cache of "the resource image is
# present and current".  It used to be cleared only by the cleanup/prune
# paths, so a Docker layer that DIED after the cache was warmed kept reporting
# "image ready" and then failed at container create with a raw 503.  With the
# git host fallback gone there is no third state left to paper over that: a
# DOCKER-LAYER failure must invalidate the cache so the next ensure re-probes
# and reports the honest "resource image unavailable (auto-build failed or
# Docker unreachable); manual build: ...".


def test_docker_layer_failure_invalidates_the_image_cache(monkeypatch):
    """A warm cache + a container-create failure clears the cache."""
    images = _images_present()
    containers = _FakeContainers(run_error=RuntimeError("run boom"))
    mgr = _make_manager(monkeypatch, images=images, containers=containers)
    rcm._RESOURCE_IMAGE_READY = True

    result = mgr.ensure_resource("git")

    assert result["mode"] == "host_fallback"
    assert result["failure_reason"] == "container_create_failed"
    assert rcm._RESOURCE_IMAGE_READY is False, (
        "a Docker-layer failure left the image-readiness cache warm"
    )


def test_unreachable_docker_daemon_503_invalidates_the_image_cache(monkeypatch):
    """A paused Docker Desktop / daemon-unreachable 503 must NOT be masked by
    the stale ``_RESOURCE_IMAGE_READY`` cache.

    Measured reasons (from the code paths):

    * COLD cache: ``_ensure_resource_image`` cannot reach the daemon
      (``docker.from_env()`` raises) and returns False -> ``build_failed``.
    * WARM (stale True) cache: the cache short-circuits the image check without
      touching the daemon at all, ``_find_resource_container`` swallows the 503
      and returns None, ``_create_resource_container`` raises ->
      ``container_create_failed`` (and ``fallback_used`` / ``provisioning_error``
      on the neighbouring exits).

    All of those are Docker-layer failures and drop the cache.
    """
    down = RuntimeError("Error 503: Service Unavailable (daemon unreachable)")

    # COLD cache: the image check itself hits the unreachable daemon.  The
    # manager is built against a HEALTHY daemon first (the constructor calls
    # ``docker.from_env()`` eagerly) and the daemon goes away afterwards --
    # which is the paused-Docker-Desktop shape.
    mgr = _make_manager(monkeypatch, images=_images_present())
    monkeypatch.setattr(
        rcm,
        "docker",
        _FakeDockerModule(images=_images_present(), from_env_error=down),
    )
    rcm._RESOURCE_IMAGE_READY = False

    cold = mgr.ensure_resource("git")

    assert cold["failure_reason"] == "build_failed"
    assert rcm._RESOURCE_IMAGE_READY is False

    # WARM cache: the stale True masks the image check, so the same 503 lands
    # on the container seams instead.
    class _UnreachableContainers(_FakeContainers):
        def list(self, all=True, filters=None):
            raise down

        def run(self, *args, **kwargs):
            raise down

    warm_mod = _FakeDockerModule(
        images=_images_present(), containers=_UnreachableContainers()
    )
    mgr = _make_manager(monkeypatch, docker_mod=warm_mod)
    rcm._RESOURCE_IMAGE_READY = True

    warm = mgr.ensure_resource("git")

    assert warm["failure_reason"] == "container_create_failed"
    assert rcm._RESOURCE_IMAGE_READY is False, (
        "a daemon-unreachable 503 left the stale image-readiness cache warm"
    )


def test_unknown_resource_keeps_the_image_cache(monkeypatch):
    """An unknown resource name says nothing about the image: cache untouched."""
    mgr = _make_manager(monkeypatch, images=_images_present())
    rcm._RESOURCE_IMAGE_READY = True

    result = mgr.ensure_resource("nope")

    assert result["failure_reason"] == "unknown_resource"
    assert rcm._RESOURCE_IMAGE_READY is True


def test_policy_denied_keeps_the_image_cache(monkeypatch):
    """A policy denial is NOT a Docker-layer failure: cache untouched."""
    mgr = _make_manager(
        monkeypatch, images=_images_present(), session_permissions={"git": "banned"}
    )
    rcm._RESOURCE_IMAGE_READY = True

    result = mgr.ensure_resource("git")

    assert result["failure_reason"] == "policy_denied"
    assert rcm._RESOURCE_IMAGE_READY is True


def test_provisioning_timeout_keeps_the_image_cache(monkeypatch):
    """A bounded-sync timeout says nothing about the image: cache untouched."""
    import time

    mgr = _make_manager(monkeypatch, images=_images_present())
    rcm._RESOURCE_IMAGE_READY = True
    monkeypatch.setattr(
        mgr, "_ensure_resource_unbounded", lambda name: time.sleep(0.5)
    )

    result = mgr.ensure_resource("git", timeout_seconds=0.01)

    assert result["failure_reason"] == "provisioning_timeout"
    assert rcm._RESOURCE_IMAGE_READY is True
