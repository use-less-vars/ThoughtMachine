"""Hermetic tests: ``ContainerStartTool`` refuses RESOURCE-class requests.

A resource container (``tm-resource-git`` image / ``tm-res-`` name prefix)
owns its own lifecycle -- ``lifecycle_policy`` declares its class
``agent_reachable=False`` -- so an agent session or worker must not be able to
START one: it could neither exec into nor remove what it created.

The refusal is decided BEFORE any manager call (``_make_manager``), reported in
the tool JSON as ``success: false`` with the stable code
``resource_class_not_startable``, and identity comes from the shared
``is_resource_like`` probe, never a local copy.
"""

import json
from unittest import mock

import pytest

from tools.container_control import (
    START_BLOCKED_RESOURCE_CLASS,
    ContainerStartTool,
    _resource_start_refusal,
)


def _run(**fields):
    tool = ContainerStartTool(**fields)
    with mock.patch.object(
        ContainerStartTool, "_make_manager", side_effect=AssertionError("manager must not be built")
    ) as build:
        payload = json.loads(tool.execute())
    return payload, build


def test_resource_image_is_refused_before_any_manager_call():
    payload, build = _run(image="tm-resource-git")
    assert payload["success"] is False
    assert payload["code"] == START_BLOCKED_RESOURCE_CLASS
    assert "resource" in payload["error"].lower()
    assert build.call_count == 0


def test_resource_image_with_tag_is_refused():
    payload, _ = _run(image="tm-resource-git:latest")
    assert payload["success"] is False
    assert payload["code"] == START_BLOCKED_RESOURCE_CLASS


def test_resource_name_prefix_is_refused():
    payload, _ = _run(image="agent-executor", name="tm-res-abc123def456-git")
    assert payload["success"] is False
    assert payload["code"] == START_BLOCKED_RESOURCE_CLASS


@pytest.mark.parametrize(
    "image,name",
    [
        ("agent-executor", None),
        ("agent-executor", "my-container"),
        ("agent-executor:dev", "tm-resources-lookalike"),
    ],
)
def test_ordinary_requests_are_not_refused(image, name):
    assert _resource_start_refusal(image, name) is None
