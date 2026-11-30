"""Receipt tests: a control-plane decision must reach the console log.

Two directions, so the fix cannot pass by lowering the global threshold:

  T1  with TM_LOG_TAGS unset, a control-plane tagged INFO line IS printed to
      the console sink while a plain untagged INFO line is NOT;
  T2  the allowlist does not change WARNING/ERROR behaviour for untagged
      lines -- both still reach the sink at their own level.

Scope: the console gate ``agent/logging/unified.py::_should_log_to_console``
is what dropped these lines.  It is the ONLY gate for them: the durable
``logs/backend_startup*.log`` sink is a ``tee`` of the backend process's
stderr (``start_thoughtmachine.sh:428``), i.e. the very stream this gate
prints to, so one predicate covers both sinks.  The JSONL AgentLogger sink
filters on level only (``file_log_level`` defaults to DEBUG) and never
consulted the tag list.

Hermetic: the module's global filter state is forced to the shipped default
(no tags, level INFO) for the duration of each test and restored afterwards,
and the env overrides that could make an ordinary INFO line visible
(THOUGHTMACHINE_DEBUG, DEBUG_<component>) are removed, so the result does not
depend on the environment the suite runs in.
"""

import pytest

from agent.logging import unified


@pytest.fixture
def default_filter(monkeypatch):
    """Force the shipped console filter: no TM_LOG_TAGS, level INFO."""
    monkeypatch.delenv("THOUGHTMACHINE_DEBUG", raising=False)
    monkeypatch.delenv("DEBUG_SESSION", raising=False)
    monkeypatch.delenv("DEBUG_CORE_SESSION", raising=False)
    monkeypatch.delenv("DEBUG_CORE", raising=False)
    prev_tags = unified.set_log_tags([])
    prev_level = unified.set_log_level("INFO")
    try:
        yield
    finally:
        unified.set_log_tags(prev_tags)
        unified.set_log_level(prev_level)


def test_control_plane_info_visible_plain_info_not(capsys, default_filter):
    """T1: control-plane INFO is visible; an ordinary INFO line is not."""
    unified.log(
        "INFO",
        "[CONTROL_PLANE_STATE]",
        "event=restriction-set reason=test state_id=0 restrictions_active=True",
    )
    unified.log("INFO", "core.session", "ordinary untagged info line")

    err = capsys.readouterr().err

    assert "[CONTROL_PLANE_STATE]" in err, (
        "control-plane diagnostic was dropped from the console sink; "
        f"got {err!r}"
    )
    assert "event=restriction-set reason=test" in err
    assert "INFO" in err, "the line must keep its own level, not be raised"

    assert "ordinary untagged info line" not in err, (
        "ordinary INFO lines now reach the console -- the level threshold "
        f"was lowered globally; got {err!r}"
    )


def test_untagged_warning_and_error_unchanged(capsys, default_filter):
    """T2: the allowlist only ADDS; untagged WARNING/ERROR behave as before."""
    unified.log("WARNING", "core.session", "untagged warning line")
    unified.log("ERROR", "tools.file_editor", "untagged error line")

    err = capsys.readouterr().err

    assert "untagged warning line" in err, f"WARNING regressed; got {err!r}"
    assert "WARNING" in err
    assert "untagged error line" in err, f"ERROR regressed; got {err!r}"
    assert "ERROR" in err
