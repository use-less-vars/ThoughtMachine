"""The ONE generic user-resource invoker: ``resource_call``.

Contract 10 receipt 7 ("call").  One tool class, three parameters
(``resource``, ``verb``, ``arguments``) and ONE authority reader: the gate's
:func:`security.security_gate.resource_verb_grant`, which is the single place
that answers "may this verb be called" -- the offered verb enum
(:func:`tools.resource_call_tool.resource_call_schema`) and the in-tool
re-check both read it, so the offered set and the admitted set cannot drift.

The four cases below are the whole unit:

a. a GRANTED verb reaches ``host_port.host_run`` once, with the grain and the
   ``resource_call`` stamp (``resource`` / ``revision`` / ``verb``) the port
   audits;
b. a DENIED verb is refused BEFORE the port is called and is left out of the
   offered verb enum;
c. an UNREGISTERED resource / an UNDECLARED verb is refused naming the
   ``vocab`` layer, with the port untouched;
d. with NOTHING registered the gate does not offer the tool at all.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from security import resource_catalog
from security import security_gate
from thoughtmachine import host_port
from thoughtmachine.user_resources import definition_revision
from tools import resource_call_tool
from tools import simplified_tool_classes

#: The throwaway grain this module registers (no GitHub in the mechanism unit).
GRAIN = "gh"

#: The grain's VERB vocabulary, as the registration declares it.
VERBS = ("pr_status", "pr_comment")

ARG_REPO = {
    "name": "repo",
    "required": True,
    "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
}
ARG_NUMBER = {"name": "number", "required": True, "pattern": "^[0-9]{1,9}$"}
ARG_BODY = {"name": "body", "required": True, "pattern": "^.{1,200}$"}

#: A throwaway definition body, written to ``<vault>/resources/gh.json``.
DEFINITION = {
    "schema_version": 1,
    "name": GRAIN,
    "title": "GitHub CLI",
    "description": "Read and act on GitHub pull requests via the gh CLI.",
    "placement": "host",
    "runs": {"argv": ["gh"], "cwd": "workspace", "timeout": 30},
    "vocab": {
        "pr_status": {
            "arguments": [ARG_REPO, ARG_NUMBER],
            "argv": [
                "pr", "view", "{number}", "--repo", "{repo}",
                "--json", "state,mergeable",
            ],
        },
        "pr_comment": {
            "arguments": [ARG_REPO, ARG_NUMBER, ARG_BODY],
            "argv": ["pr", "comment", "{number}", "--repo", "{repo}", "--body", "{body}"],
        },
    },
    "needs": {"env": [], "credentials": []},
    "workspace_switch": True,
    "default_policy": {},
}


def _snapshot():
    """Deep-copy every table ``register_user_resource_grain`` writes."""
    return {
        "entry_vocab": copy.deepcopy(resource_catalog.ENTRY_VOCAB),
        "deny_entries": copy.deepcopy(resource_catalog._DENY_ENTRIES),
        "catalog": copy.deepcopy(resource_catalog.RESOURCE_CATALOG),
        "ceiling_vocab": copy.deepcopy(resource_catalog.WORKSPACE_CEILING_VOCAB),
        "registry": copy.deepcopy(resource_catalog.USER_RESOURCE_GRAINS),
        "ws_map": dict(security_gate._WORKSPACE_RESOURCE_MAP),
        "values": dict(host_port.AUTHORIZED_VALUES),
        "entries": dict(host_port.AUTHORIZED_ENTRIES),
    }


def _restore(saved):
    """Put every snapshotted table back IN PLACE (references stay valid)."""
    host_port.unregister_user_resource_grain(GRAIN)
    for name, target in (
        ("entry_vocab", resource_catalog.ENTRY_VOCAB),
        ("deny_entries", resource_catalog._DENY_ENTRIES),
        ("catalog", resource_catalog.RESOURCE_CATALOG),
        ("ceiling_vocab", resource_catalog.WORKSPACE_CEILING_VOCAB),
        ("registry", resource_catalog.USER_RESOURCE_GRAINS),
        ("ws_map", security_gate._WORKSPACE_RESOURCE_MAP),
        ("values", host_port.AUTHORIZED_VALUES),
        ("entries", host_port.AUTHORIZED_ENTRIES),
    ):
        target.clear()
        target.update(saved[name])


@pytest.fixture
def clean_catalog():
    """Snapshot/restore every table a grain registration touches."""
    saved = _snapshot()
    try:
        yield
    finally:
        _restore(saved)


@pytest.fixture
def registered_grain(clean_catalog):
    """The throwaway grain, registered through the port's one entry point."""
    host_port.register_user_resource_grain(GRAIN, VERBS)
    return GRAIN


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """A tmp vault holding exactly one user resource definition."""
    root = tmp_path / "vault"
    (root / "resources").mkdir(parents=True)
    (root / "resources" / f"{GRAIN}.json").write_text(
        json.dumps(DEFINITION), encoding="utf-8"
    )
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


class _PortSpy:
    """Stand-in for ``thoughtmachine.host_port.host_run`` (records calls)."""

    def __init__(self):
        self.calls = []
        self.result = SimpleNamespace(
            ok=True,
            exit_code=0,
            stdout='{"state":"OPEN"}\n',
            stderr="",
            duration_ms=3,
            timed_out=False,
            argv=[],
            grain=GRAIN,
        )

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return self.result


def _install_port_spy(monkeypatch):
    spy = _PortSpy()
    monkeypatch.setattr(resource_call_tool, "host_run", spy)
    return spy


def _make_tool(effective, tmp_path, *, resource=GRAIN, verb="pr_status", arguments=None):
    """A ResourceCallTool wired to tmp_path audit fixtures."""
    if arguments is None:
        arguments = {"repo": "octo/repo", "number": "7"}
    return resource_call_tool.ResourceCallTool(
        resource=resource,
        verb=verb,
        arguments=arguments,
        effective_permissions=effective,
        session_permissions=None,
        agent_config={
            "workspace_id": "ws1",
            "log_dir": str(tmp_path / "audit"),
        },
        session_id="sess1",
        workspace_path=None,
    )


def _allow_all_profile():
    """A profile that grants every declared entry of every resource."""
    return {
        resource: {entry: "allow" for entry in entries}
        for resource, entries in resource_catalog.ENTRY_VOCAB.items()
    }


# ---------------------------------------------------------------------------
# a. a GRANTED verb reaches the port, stamped
# ---------------------------------------------------------------------------


def test_granted_verb_runs_through_the_host_port_stamped(
    tmp_path, monkeypatch, vault, registered_grain
):
    """The granted verb calls ``host_run`` ONCE with grain + resource_call."""
    spy = _install_port_spy(monkeypatch)
    effective = {GRAIN: {"pr_status": "allow", "pr_comment": "deny"}}

    result = json.loads(_make_tool(effective, tmp_path).execute())

    assert result["success"] is True
    assert len(spy.calls) == 1, "the port must be called exactly once"
    command, kwargs = spy.calls[0]
    assert kwargs["grain"] == GRAIN
    assert list(command) == [
        "gh", "pr", "view", "7", "--repo", "octo/repo", "--json", "state,mergeable",
    ]
    stamp = kwargs["resource_call"]
    assert stamp == {
        "resource": GRAIN,
        "revision": definition_revision(DEFINITION),
        "verb": "pr_status",
    }
    assert len(stamp["revision"]) == 16
    assert kwargs.get("shell") in (None, False)
    assert '{"state":"OPEN"}' in result["stdout"]


# ---------------------------------------------------------------------------
# b. a DENIED verb is refused before the port, and is not offered
# ---------------------------------------------------------------------------


def test_denied_verb_is_refused_before_the_port_and_not_offered(
    tmp_path, monkeypatch, vault, registered_grain
):
    """A denied verb is out of the enum AND refused ``(denied by: grant)``."""
    spy = _install_port_spy(monkeypatch)
    effective = {GRAIN: {"pr_status": "allow", "pr_comment": "deny"}}

    schema = resource_call_tool.resource_call_schema(effective)
    assert schema["verbs"][GRAIN] == ["pr_status"], (
        "a denied verb must not be in the enum the model sees"
    )

    result = json.loads(
        _make_tool(
            effective,
            tmp_path,
            verb="pr_comment",
            arguments={"repo": "octo/repo", "number": "7", "body": "hi"},
        ).execute()
    )

    assert result["success"] is False
    assert "(denied by: grant)" in result["error"]
    assert spy.calls == [], "a denied verb must be refused BEFORE the port runs"


# ---------------------------------------------------------------------------
# c. an unregistered resource / an undeclared verb names the vocab layer
# ---------------------------------------------------------------------------


def test_unregistered_resource_and_undeclared_verb_name_the_vocab_layer(
    tmp_path, monkeypatch, vault, registered_grain
):
    """Both refusals come from the gate's vocabulary layer, port untouched."""
    spy = _install_port_spy(monkeypatch)
    effective = {
        GRAIN: {"pr_status": "allow"},
        "nope": {"pr_status": "allow"},
    }

    undeclared = json.loads(
        _make_tool(effective, tmp_path, verb="pr_merge").execute()
    )
    assert undeclared["success"] is False
    assert "(denied by: vocab)" in undeclared["error"]

    unknown = json.loads(
        _make_tool(effective, tmp_path, resource="nope", verb="pr_status").execute()
    )
    assert unknown["success"] is False
    assert "(denied by: vocab)" in unknown["error"]

    assert spy.calls == [], "a vocab refusal must never reach the port"
    assert resource_call_tool.resource_call_schema(effective)["verbs"] == {
        GRAIN: ["pr_status"]
    }


# ---------------------------------------------------------------------------
# d. nothing registered -> the tool is not offered
# ---------------------------------------------------------------------------


def test_nothing_registered_means_the_tool_is_not_offered(clean_catalog):
    """The gate offers ``resource_call`` only once a verb is registered."""
    effective = _allow_all_profile()

    assert resource_call_tool.resource_call_schema(effective)["verbs"] == {}
    assert "resource_call" not in security_gate.allowed_tool_names(
        effective, simplified_tool_classes()
    )

    host_port.register_user_resource_grain(GRAIN, VERBS)

    # ``_allow_all_profile`` reads ``resource_catalog.ENTRY_VOCAB`` at CALL
    # time, so the snapshot above predates the registration and cannot grant
    # the grain registered just now: re-derive it, so the profile really does
    # grant every declared entry of every resource.
    effective = _allow_all_profile()

    assert "resource_call" in security_gate.allowed_tool_names(
        effective, simplified_tool_classes()
    )
