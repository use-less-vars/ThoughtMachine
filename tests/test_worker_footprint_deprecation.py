"""Slice B of the fourth-layer deletion: ``permission_footprint`` is GONE.

The operator ruling these tests pin is that the permission architecture has
exactly three layers -- host security boundary, workspace ceiling, session
grant -- and that workers INHERIT THE SESSION GRANT.  A worker definition must
therefore not carry permissions of its own, so the field has been deleted from
both ``WorkerDefinition`` and ``AgentConfig``.

What remains is the MIGRATION contract for data written by older versions:

* a raw payload that still supplies the key -- under either the Python name
  ``permission_footprint`` or the on-disk alias ``worker_permissions`` -- still
  LOADS, on both models;
* the declared value is DISCARDED (it caps nothing) and the key is absent from
  ``model_dump()`` and from the model's fields;
* the load logs exactly ONE warning saying the field is deprecated, IGNORED and
  no longer exists on the model.  A ``null`` -- the serialised form of "never
  declared" -- and an absent key log nothing.

THE ``extra='forbid'`` TRAP THIS FILE PINS: ``AgentConfig`` forbids unknown
keys, so deleting the field without popping the key from the raw input would
turn every legacy config file into a validation error.  The helper removes it
before field validation runs -- while every OTHER unknown key is still an
error.  That is what makes "deleted field" and "old data still loads"
simultaneously true.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agent.config.models import AgentConfig
from agent.models.worker_definition import WorkerDefinition, ignore_permission_footprint

TEMPLATE_DIR = Path("resources/worker_templates")

#: A complete worker definition: nothing here is deprecated.
BASE_DEFINITION = {
    "name": "code-reviewer",
    "description": "Reviews pull requests for style and correctness.",
    "system_prompt": "You are a code reviewer. Be concise.\n",
    "tools": ["FileEditor", "GlobTool", "Respond"],
}

BOTH_NAMES = ["permission_footprint", "worker_permissions"]


def _footprint_warnings(caplog):
    """The deprecation records only (ignores unrelated warnings/log noise)."""
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "permission_footprint" in record.getMessage()
    ]


# ---------------------------------------------------------------------------
# (A) The field no longer exists on either model
# ---------------------------------------------------------------------------

def test_the_field_is_gone_from_both_models():
    assert "permission_footprint" not in WorkerDefinition.model_fields
    assert "permission_footprint" not in AgentConfig.model_fields


def test_a_definition_without_the_field_dumps_without_it():
    wd = WorkerDefinition.model_validate(dict(BASE_DEFINITION))

    assert wd.name == "code-reviewer"
    assert "permission_footprint" not in wd.model_dump()
    assert "worker_permissions" not in wd.model_dump()


# ---------------------------------------------------------------------------
# (B) Migration: legacy payloads still load, under either spelling
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", BOTH_NAMES)
def test_legacy_definition_still_loads_and_discards_the_value(caplog, key):
    """Old ``workers.json`` data loads, the cap is dropped, everything else stays."""
    raw = {**BASE_DEFINITION, key: {"filesystem": "read"}}

    with caplog.at_level(logging.WARNING):
        wd = WorkerDefinition.model_validate(raw)

    assert wd.name == BASE_DEFINITION["name"]
    assert wd.system_prompt == BASE_DEFINITION["system_prompt"]
    assert wd.tools == BASE_DEFINITION["tools"]
    assert "permission_footprint" not in wd.model_dump()
    assert not hasattr(wd, "permission_footprint")
    assert len(_footprint_warnings(caplog)) == 1


def test_the_warning_says_ignored_and_names_the_field(caplog):
    with caplog.at_level(logging.WARNING):
        WorkerDefinition.model_validate(
            {**BASE_DEFINITION, "worker_permissions": {"git": "read"}}
        )

    (record,) = _footprint_warnings(caplog)
    message = record.getMessage()
    assert "permission_footprint" in message
    assert "worker_permissions" in message
    assert "IGNORED" in message
    assert "inherit" in message
    assert "session grant" in message
    assert "DISCARDED" in message
    assert "no longer exists" in message


def test_both_names_together_still_emit_one_warning(caplog):
    """One load, one warning -- never one per key."""
    with caplog.at_level(logging.WARNING):
        WorkerDefinition.model_validate(
            {
                **BASE_DEFINITION,
                "permission_footprint": {"git": "read"},
                "worker_permissions": {"git": "read"},
            }
        )

    assert len(_footprint_warnings(caplog)) == 1


@pytest.mark.parametrize("key", BOTH_NAMES)
def test_explicitly_empty_footprint_is_supplied_but_still_dropped(caplog, key):
    """An explicit ``{}`` is still a declaration, so it still warns -- then goes."""
    with caplog.at_level(logging.WARNING):
        wd = WorkerDefinition.model_validate({**BASE_DEFINITION, key: {}})

    assert "permission_footprint" not in wd.model_dump()
    assert len(_footprint_warnings(caplog)) == 1


def test_a_null_footprint_loads_silently(caplog):
    """``null`` is how "never declared" was serialised, so it is not a declaration."""
    with caplog.at_level(logging.WARNING):
        wd = WorkerDefinition.model_validate(
            {**BASE_DEFINITION, "permission_footprint": None}
        )

    assert wd.name == BASE_DEFINITION["name"]
    assert _footprint_warnings(caplog) == []


def test_no_warning_without_the_field(caplog):
    with caplog.at_level(logging.WARNING):
        WorkerDefinition.model_validate(dict(BASE_DEFINITION))

    assert _footprint_warnings(caplog) == []


def test_the_callers_mapping_is_never_mutated():
    raw = {**BASE_DEFINITION, "worker_permissions": {"git": "read"}}

    ignore_permission_footprint(
        raw, "permission_footprint", "worker_permissions"
    )

    assert raw["worker_permissions"] == {"git": "read"}


# ---------------------------------------------------------------------------
# (C) The same migration contract on AgentConfig (extra='forbid' model)
# ---------------------------------------------------------------------------

def test_legacy_agent_config_still_loads_and_drops_the_key(caplog):
    """A stored config that carries the dead key must not become a 422."""
    stored = AgentConfig().model_dump(mode="json")
    stored["permission_footprint"] = {"filesystem": "read"}

    with caplog.at_level(logging.WARNING):
        cfg = AgentConfig.model_validate(stored)

    assert "permission_footprint" not in cfg.model_dump()
    assert len(_footprint_warnings(caplog)) == 1


def test_agent_config_still_forbids_every_other_unknown_key():
    """Dropping the dead key must not have opened the door for anything else."""
    with pytest.raises(Exception) as excinfo:
        AgentConfig.model_validate({"name": "w", "totally_unknown_key": 1})

    assert "totally_unknown_key" in str(excinfo.value)


# ---------------------------------------------------------------------------
# (D) Data sources the project ships still load
# ---------------------------------------------------------------------------

def test_every_shipped_worker_template_still_validates():
    paths = sorted(TEMPLATE_DIR.glob("*.json"))
    assert paths, "no worker templates found"

    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        wd = WorkerDefinition.model_validate(data)
        assert wd.name, path


def test_a_dumped_definition_round_trips_without_re_supplying_the_key(caplog):
    """Persisting a dump cannot resurrect the key, so reloads stay silent."""
    wd = WorkerDefinition.model_validate(dict(BASE_DEFINITION))
    payload = wd.model_dump()

    assert "permission_footprint" not in payload

    with caplog.at_level(logging.WARNING):
        reloaded = WorkerDefinition.model_validate(payload)

    assert _footprint_warnings(caplog) == []
    assert reloaded.name == wd.name
