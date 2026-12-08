"""D14: the pause notice is single-sourced and reaches the worker panel.

Operator evidence (worker query ``9a93d4a938e244038c73fff6d54c2fe7``): the
worker panel showed only the generic ``⏸ Worker paused`` pill, while the main
agent's transcript showed the full pause notice.  The notice text lived inline
in ``agent/core/agent.py`` and was never carried on the worker's
``worker_paused`` event, so the panel had no body to render.

These tests pin both halves of the fix:

* the notice BODY is one constant (``agent/core/message.py::PAUSE_NOTICE_TEXT``)
  consumed by the agent's ``pause_nudge`` system notice -- so the two surfaces
  cannot drift; and
* every ``worker_paused`` publication in ``tools/workspace/worker_thread.py``
  carries that constant in its ``notice`` field (the field the bridge forwards
  and ``adaptWorkerEvent`` renders).
"""

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent.core.agent as agent_module
import tools.workspace.worker_thread as worker_thread_module
from agent.core.message import PAUSE_NOTICE_TEXT, SYSTEM_NOTICE_PREFIX, make_system_notice

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_PY = REPO_ROOT / "agent" / "core" / "agent.py"
WORKER_THREAD_PY = REPO_ROOT / "tools" / "workspace" / "worker_thread.py"

# First words of the notice body: if the text is restated inline anywhere
# instead of imported, this substring shows up outside agent/core/message.py.
BODY_SENTINEL = "You were paused by the user"


def _worker_paused_publish_sites():
    """Every ``self._publish_event('worker_paused', {...})`` call in worker_thread.py.

    Parsed, not grepped: the payload dict is what the bridge forwards, so the
    assertion has to be about the dict literal that is actually published.
    """
    tree = ast.parse(WORKER_THREAD_PY.read_text(encoding="utf-8"))
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "_publish_event"):
            continue
        if len(node.args) < 2:
            continue
        event_arg = node.args[0]
        if not (isinstance(event_arg, ast.Constant) and event_arg.value == "worker_paused"):
            continue
        sites.append(node.args[1])
    return sites


def test_pause_notice_body_is_the_constant():
    """The agent's notice is exactly the envelope around the shared body."""
    notice = make_system_notice(PAUSE_NOTICE_TEXT, kind="pause_nudge")
    assert notice["content"] == f"{SYSTEM_NOTICE_PREFIX} {PAUSE_NOTICE_TEXT}]"
    assert notice["is_system_notification"] is True
    assert notice["metadata"]["kind"] == "pause_nudge"


def test_agent_and_worker_import_the_same_constant():
    """Neither module may shadow it with a copy of its own."""
    assert agent_module.PAUSE_NOTICE_TEXT is PAUSE_NOTICE_TEXT
    assert worker_thread_module.PAUSE_NOTICE_TEXT is PAUSE_NOTICE_TEXT


def test_agent_pause_nudge_reads_the_constant():
    """The pause checkpoint looks the body up; it does not inline it."""
    code = agent_module.Agent._apply_pause_reading_mode.__code__
    assert "PAUSE_NOTICE_TEXT" in code.co_names, code.co_names
    assert BODY_SENTINEL not in AGENT_PY.read_text(encoding="utf-8"), (
        "the pause notice body is restated inline in agent/core/agent.py; it "
        "must come from agent/core/message.PAUSE_NOTICE_TEXT"
    )


def test_every_worker_paused_publication_carries_the_notice():
    sites = _worker_paused_publish_sites()
    assert sites, "no worker_paused publication found in worker_thread.py"
    for payload in sites:
        assert isinstance(payload, ast.Dict), ast.dump(payload)
        keys = [k.value for k in payload.keys if isinstance(k, ast.Constant)]
        assert "notice" in keys, (
            f"worker_paused payload without a notice field (line {payload.lineno}); "
            "the worker panel then renders only the generic pill (D14)"
        )
        value = payload.values[keys.index("notice")]
        assert isinstance(value, ast.Name) and value.id == "PAUSE_NOTICE_TEXT", (
            f"worker_paused notice must be the shared constant, got {ast.dump(value)}"
        )
