"""Slice A of the fourth-layer deletion: ``permission_footprint`` is deprecated.

The operator ruling this file pins is that the permission architecture has
exactly three layers -- host security boundary, workspace ceiling, session
grant -- and that workers INHERIT THE SESSION GRANT.  A worker definition must
therefore not carry permissions of its own, and ``permission_footprint`` is on
its way out.

Slice A is deliberately narrow and changes no behaviour:

* the field is no longer REQUIRED, so a definition that does not carry it
  validates (nothing can break when the producers stop writing it);
* a definition that does carry it -- under either the Python name
  ``permission_footprint`` or the on-disk alias ``worker_permissions`` -- still
  validates and still exposes the value, so existing ``workers.json`` files and
  templates keep loading unchanged;
* every load whose RAW INPUT supplies the key -- under either spelling, and
  whatever the value, an explicit ``{}`` included -- logs exactly ONE
  deprecation warning naming the field, stating that workers inherit the
  session grant and that the field will be removed.  A load that merely takes
  the default logs NOTHING (see the trap note below).

THE TRAP THIS FILE PINS: the field defaults to an empty dict, so a defaulted
``{}`` and an explicitly supplied ``{}`` are indistinguishable BY VALUE.  The
warning therefore keys off the raw input's presence, not the resolved value --
otherwise every worker in the system would warn forever and the warning would
teach people to ignore it.

THE WRITE PATH MUST NOT REINTRODUCE THE KEY: because the field defaults to
``{}``, ``model_dump()`` writes ``"permission_footprint": {}`` for a definition
that never declared one -- so persisting a plain dump would make the NEXT load
look like it supplied the key and re-log the warning forever.  Every
``workers.json`` writer therefore goes through
``workspace_routes._persisted_worker_definition``, which drops only
a falsy value and keeps a declared one verbatim.

TWO NAME DIVERGENCE (pre-existing, deliberately not "fixed" here): the on-disk
schema key and the Pydantic alias is ``worker_permissions``; the Python field
name is ``permission_footprint``.  Both must keep loading.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agent.models.worker_definition import WorkerDefinition

TEMPLATE_PATH = Path("resources/worker_templates/default.json")

#: Everything ``WorkerDefinition`` requires EXCEPT the deprecated field.
BASE_DEFINITION = {
    "name": "code-reviewer",
    "description": "Reviews pull requests for style and correctness.",
    "system_prompt": "You are a code reviewer. Be concise.\n",
    "tools": ["FileEditor", "GlobTool", "Respond"],
}


def _footprint_warnings(caplog):
    """The deprecation records only (ignores unrelated warnings/log noise)."""
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "permission_footprint" in record.getMessage()
    ]


# ---------------------------------------------------------------------------
# (A) The field is no longer required
# ---------------------------------------------------------------------------

def test_definition_without_the_field_validates():
    """A definition omitting BOTH names validates; the field defaults to ``{}``."""
    wd = WorkerDefinition.model_validate(dict(BASE_DEFINITION))

    assert wd.name == "code-reviewer"
    assert wd.permission_footprint == {}


# ---------------------------------------------------------------------------
# (B) Tolerance: the Python name still loads and the value is still exposed
# ---------------------------------------------------------------------------

def test_python_name_still_validates_and_exposes_the_value():
    """Nothing is dropped on the model: an existing footprint is still readable."""
    wd = WorkerDefinition.model_validate(
        {**BASE_DEFINITION, "permission_footprint": {"git": "read"}}
    )

    assert wd.permission_footprint == {"git": "read"}


# ---------------------------------------------------------------------------
# (C) Tolerance: the on-disk alias still loads onto the same attribute
# ---------------------------------------------------------------------------

def test_on_disk_alias_still_lands_on_the_same_attribute():
    """``worker_permissions`` (the schema name) maps to ``permission_footprint``."""
    wd = WorkerDefinition.model_validate(
        {**BASE_DEFINITION, "worker_permissions": {"git": "read"}}
    )

    assert wd.permission_footprint == {"git": "read"}


# ---------------------------------------------------------------------------
# (D) Deprecation: exactly one warning per load, none without the field
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["permission_footprint", "worker_permissions"])
def test_each_name_emits_exactly_one_deprecation_warning(caplog, key):
    """One load, one warning -- naming the field, the reason, and the removal."""
    with caplog.at_level(logging.WARNING):
        WorkerDefinition.model_validate({**BASE_DEFINITION, key: {"git": "read"}})

    warnings = _footprint_warnings(caplog)
    assert len(warnings) == 1, [r.getMessage() for r in warnings]

    message = warnings[0].getMessage()
    assert "permission_footprint" in message
    assert "inherit" in message
    assert "session grant" in message
    assert "removed" in message


def test_both_names_together_still_emit_one_warning(caplog):
    """The warning fires once per load, not once per key."""
    with caplog.at_level(logging.WARNING):
        WorkerDefinition.model_validate(
            {
                **BASE_DEFINITION,
                "permission_footprint": {"git": "read"},
                "worker_permissions": {"git": "read"},
            }
        )

    assert len(_footprint_warnings(caplog)) == 1


def test_no_warning_without_the_field(caplog):
    """Omitting the key logs nothing and resolves to ``{}`` -- not a declaration."""
    with caplog.at_level(logging.WARNING):
        wd = WorkerDefinition.model_validate(dict(BASE_DEFINITION))

    assert _footprint_warnings(caplog) == []
    assert wd.permission_footprint == {}


@pytest.mark.parametrize("key", ["permission_footprint", "worker_permissions"])
def test_explicitly_empty_footprint_still_counts_as_supplied(caplog, key):
    """An EXPLICIT ``{}`` is a declaration too, so it still warns exactly once.

    Deliberate: "my footprint is empty" is a statement about this worker, while
    the defaulted empty dict is merely the absence of any statement.  The two
    are identical by value, so only the RAW INPUT can tell them apart -- which
    is why the warning is keyed off presence rather than truthiness.
    """
    with caplog.at_level(logging.WARNING):
        wd = WorkerDefinition.model_validate({**BASE_DEFINITION, key: {}})

    assert wd.permission_footprint == {}
    assert len(_footprint_warnings(caplog)) == 1


# ---------------------------------------------------------------------------
# (E) The shipped template still validates, whatever it carries
# ---------------------------------------------------------------------------

def test_shipped_default_template_still_validates():
    """``resources/worker_templates/default.json`` still loads."""
    data = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))

    wd = WorkerDefinition.model_validate(data)

    assert wd.name == "default"
    assert wd.permission_footprint == {}


# ---------------------------------------------------------------------------
# (F) The write path: persisting must not re-supply the dead default
# ---------------------------------------------------------------------------

def test_the_persisted_payload_never_re_supplies_the_default(caplog):
    """A worker with no footprint is persisted WITHOUT the key, so the next
    load stays silent instead of warning on every trip through workers.json."""
    from web_ui.backend.workspace_routes import _persisted_worker_definition

    wd = WorkerDefinition.model_validate(dict(BASE_DEFINITION))
    # The wart the helper exists for: the plain dump carries the dead default.
    assert wd.model_dump()["permission_footprint"] == {}

    payload = _persisted_worker_definition(wd)

    assert "permission_footprint" not in payload
    assert payload["name"] == "code-reviewer"
    with caplog.at_level(logging.WARNING):
        reloaded = WorkerDefinition.model_validate(payload)
    assert _footprint_warnings(caplog) == []
    assert reloaded.permission_footprint == {}


def test_a_declared_footprint_is_still_persisted():
    """Dropping the dead default must not drop a DECLARED footprint: a stored
    value still round-trips through workers.json and is still honoured."""
    from web_ui.backend.workspace_routes import _persisted_worker_definition

    wd = WorkerDefinition.model_validate(
        {**BASE_DEFINITION, "worker_permissions": {"git": "read"}}
    )

    payload = _persisted_worker_definition(wd)

    assert payload["permission_footprint"] == {"git": "read"}
    assert WorkerDefinition.model_validate(payload).permission_footprint == {
        "git": "read"
    }
