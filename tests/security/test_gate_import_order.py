"""
Regression tests for the order-dependent circular import between
``security.security_gate`` and ``tools`` (via ``tools.git_info_tool`` ->
``security.sandboxed_execution``).

Before the fix, ``import security.security_gate`` FIRST (then ``import tools``)
failed: security_gate's transitive imports reach ``tools``, whose
``git_info_tool`` imports ``security.sandboxed_execution``, which imported
``_value_satisfies`` from the *partially initialized* ``security_gate``.
``tools/__init__.py`` swallowed the ImportError and silently dropped
``GitReadTool`` / ``GitWriteTool`` from ``TOOL_CLASSES``.

The flat ``_value_satisfies`` helper was replaced by the PER-GRAIN
``level_satisfies`` comparator in the import-free leaf module
``security.permission_axis`` (whose single project import is
``security.resource_catalog``), so both import orders must work identically.

A second, analogous cycle lived in ``tools/visual_tool.py``: it imported
``security.admission_gate`` (for ``_image_repo_name``), and
``security.admission_gate`` imports ``ContainerConfig`` from
``security.security_gate``.  With that import at module scope, a gate-first
import dropped ``VisualTool`` the same silent way; the import is now lazy, and
``test_import_security_gate_then_tools_registers_visual_tool`` pins it.

Each test runs a FRESH interpreter (``sys.executable -c``) so there is no
in-process ``sys.modules`` pollution between cases.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_script(script: str) -> subprocess.CompletedProcess:
    """Run ``script`` in a clean interpreter with the repo root on sys.path."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_clean(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, (
        f"subprocess failed:\nstdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "ImportError" not in result.stderr, (
        f"ImportError in stderr:\n{result.stderr}"
    )
    assert "Failed to import GitReadTool" not in result.stderr
    assert "Failed to import GitWriteTool" not in result.stderr
    assert "Failed to import VisualTool" not in result.stderr


def test_import_security_gate_then_tools_registers_git_tools():
    """ORDER-A: security_gate first used to drop GitReadTool/GitWriteTool."""
    script = (
        "import security.security_gate\n"
        "import tools\n"
        "names = [getattr(c, 'name', '') for c in tools.TOOL_CLASSES]\n"
        "print('git_read=' + ('present' if 'git_read' in names else 'MISSING'))\n"
        "print('git_write=' + ('present' if 'git_write' in names else 'MISSING'))\n"
    )
    result = _run_script(script)
    _assert_clean(result)
    assert "git_read=present" in result.stdout
    assert "git_write=present" in result.stdout


def test_import_tools_then_security_gate_registers_git_tools():
    """ORDER-B (reverse order) must keep working."""
    script = (
        "import tools\n"
        "import security.security_gate\n"
        "names = [getattr(c, 'name', '') for c in tools.TOOL_CLASSES]\n"
        "print('git_read=' + ('present' if 'git_read' in names else 'MISSING'))\n"
        "print('git_write=' + ('present' if 'git_write' in names else 'MISSING'))\n"
    )
    result = _run_script(script)
    _assert_clean(result)
    assert "git_read=present" in result.stdout
    assert "git_write=present" in result.stdout


def test_import_security_gate_then_tools_registers_visual_tool():
    """ORDER-A: security_gate first used to drop VisualTool too.

    ``tools/visual_tool.py`` imported ``security.admission_gate`` at module
    scope (for ``_image_repo_name``), and ``security.admission_gate`` imports
    ``ContainerConfig`` from ``security.security_gate``.  The resulting chain
    security_gate -> tools -> visual_tool -> admission_gate -> *partially
    initialized* security_gate raised ImportError, ``tools/__init__.py``
    swallowed it, and ``VisualTool`` was missing from ``TOOL_CLASSES`` -- so
    ``get_tool_class('VisualTool')`` returned None, which the executor reads as
    "no such tool".  The import is lazy now (inside
    ``_render_image_refusal``), so both orders must be identical.
    """
    script = (
        "import security.security_gate\n"
        "import tools\n"
        "cls = tools.get_tool_class('VisualTool')\n"
        "print('visual_class=' + ('present' if cls is not None else 'MISSING'))\n"
        "print('visual_name=' + (cls.__name__ if cls is not None else 'MISSING'))\n"
    )
    result = _run_script(script)
    _assert_clean(result)
    assert "visual_class=present" in result.stdout, (
        f"VisualTool missing from TOOL_CLASSES after a gate-first import\n"
        f"stdout={result.stdout}\nstderr={result.stderr}"
    )
    assert "visual_name=VisualTool" in result.stdout


def test_sandboxed_execution_importable_after_security_gate():
    """The exact failing edge: sandboxed_execution imports the level comparator
    at module level; it must now resolve from the leaf module
    security.permission_axis (which never imports security_gate)."""
    script = (
        "import security.security_gate\n"
        "from security.sandboxed_execution import SandboxedExecution\n"
        "print('sandboxed_execution=OK')\n"
    )
    result = _run_script(script)
    _assert_clean(result)
    assert "sandboxed_execution=OK" in result.stdout


def test_level_satisfies_git_grain_truth_table_pinned():
    """Pin the git-grain matrix of ``security.permission_axis.level_satisfies``.

    The comparison is PER GRAIN: it reads the ordered tier ladder of the grain
    it is given (``GRANT_LEVEL_TIERS["git"]``) and BOTH sides must be tiers of
    THAT ladder.  Only git's own tokens appear here -- ``banned`` < ``read`` <
    ``ask`` < {``write``, ``write_on_feature_branch``}: the branch-write level
    sits on the SAME tier as ``write``.  The expected matrix is hand-written
    (not derived from the tables) so a silent reordering of the ladder fails
    here.  Rows are the ``allowed`` side, columns the ``required`` side.
    """
    from security.permission_axis import (
        DISPOSITION_DENY,
        DISPOSITION_PROMPT,
        level_satisfies,
        needs_prompt,
    )

    required_cols = ("banned", "read", "ask", "write",
                     "write_on_feature_branch")
    expected = {
        # allowed -> {required: expected result}
        "banned": {"banned": True, "read": False, "ask": False,
                   "write": False, "write_on_feature_branch": False},
        "read": {"banned": True, "read": True, "ask": False,
                 "write": False, "write_on_feature_branch": False},
        "ask": {"banned": True, "read": True, "ask": True,
                "write": False, "write_on_feature_branch": False},
        "write": {"banned": True, "read": True, "ask": True,
                  "write": True, "write_on_feature_branch": True},
        "write_on_feature_branch": {"banned": True, "read": True,
                                    "ask": True, "write": True,
                                    "write_on_feature_branch": True},
    }

    for allowed, row in expected.items():
        for required in required_cols:
            got = level_satisfies("git", required, allowed)
            assert got == row[required], (
                f"level_satisfies('git', {required!r}, {allowed!r}) == {got!r}, "
                f"expected {row[required]!r}"
            )

    # ``level_satisfies`` is a pure BOOL level comparison -- it carries no
    # ``"ASK"`` sentinel any more.  The prompt question is now the tri-state
    # disposition of ``needs_prompt``: an ``ask`` GRANT prompts for the levels
    # ABOVE it only under an ``ask`` POLICY, and denies them under ``allow``.
    for required in ("write", "write_on_feature_branch"):
        assert needs_prompt(
            f"git:{required}", "ask", "ask"
        ) == DISPOSITION_PROMPT
        assert needs_prompt(
            f"git:{required}", "ask", "allow"
        ) == DISPOSITION_DENY

    # Boolean allowed side: True satisfies everything, False satisfies nothing.
    for required in required_cols:
        assert level_satisfies("git", required, True) is True
        assert level_satisfies("git", required, False) is False


def test_level_satisfies_cross_grain_and_unknown_tokens_deny():
    """Negative controls for the per-grain comparator (fail-CLOSED).

    (a) ``full`` is a workspace-CEILING token, never a git tier: a ``full``
        grant satisfies nothing on the git grain, and a ``write`` grant does
        not satisfy a ``full`` requirement.
    (b) a token of ANOTHER grain grants nothing: both sides must be tiers of
        the named grain's ladder.
    (c) an unknown allowed/required token matches NOTHING -- there is no
        exact-string-match fallback, and an unknown grain denies every pair.
    """
    from security.permission_axis import level_satisfies

    # (a) ceiling-only token, not a git tier.
    assert level_satisfies("git", "write", "full") is False
    assert level_satisfies("git", "full", "full") is False
    assert level_satisfies("git", "full", "write") is False

    # (b) cross-grain tokens never satisfy each other.
    assert level_satisfies("mcp", "connect", "write") is False
    assert level_satisfies("git", "connect", "write") is False
    assert level_satisfies("git", "read", "connect") is False
    assert level_satisfies("filesystem", "view", "write") is False
    assert level_satisfies("visual", "write", "view") is False
    assert level_satisfies("host_bash", "ask", "write") is False
    # ... control: the SAME pairs on the RIGHT grain do grant, so the denials
    # above are about the grain and not about the comparison itself.
    assert level_satisfies("mcp", "connect", "connect") is True
    assert level_satisfies("git", "read", "write") is True
    assert level_satisfies("visual", "view", "view") is True
    assert level_satisfies("filesystem", "read", "write") is True

    # (c) unknown tokens and unknown grains fail closed.
    assert level_satisfies("git", "write", "bogus") is False
    assert level_satisfies("git", "bogus", "write") is False
    assert level_satisfies("git", "bogus", "bogus") is False
    assert level_satisfies("bogus_grain", "read", "read") is False
    assert level_satisfies("container", "write", "write") is False


def test_level_satisfies_same_grain_parity_with_the_flat_shim():
    """Parity oracle against the legacy flat rank comparator.

    The legacy flat table (``GRANT_LEVEL_RANKS``, kept only as a shim) orders
    each grain's own ladder monotonically, so restricting the comparison to one
    grain's tiers changes NO same-grain answer.  This loop proves that: for
    every (grain, required, allowed) triple drawn from that grain's own ladder
    the per-grain comparator returns exactly what the pre-change flat
    comparator returned.

    The ONLY intended divergences are CROSS-GRAIN pairs, which the flat table
    compared -- and could GRANT, because unrelated tokens shared a rank
    (``read``/``connect`` at 1, ``write``/``use`` at 3, ``full``/``allow`` at
    4).  They are asserted EXPLICITLY after the parity loop.
    """
    from security.permission_axis import level_satisfies
    from security.resource_catalog import GRANT_LEVEL_RANKS, GRANT_LEVEL_TIERS

    def legacy(required, allowed):
        """The pre-change flat comparator, rebuilt from the shim ranks."""
        if isinstance(allowed, bool):
            return allowed is True
        if required not in GRANT_LEVEL_RANKS or allowed not in GRANT_LEVEL_RANKS:
            return False
        req_rank = GRANT_LEVEL_RANKS[required]
        allowed_rank = GRANT_LEVEL_RANKS[allowed]
        # The legacy ``"ASK"`` sentinel for an ask grant BELOW the requirement
        # is gone: ``level_satisfies`` answers the level question as a bool,
        # and the prompt disposition lives in ``needs_prompt``'s tri-state.
        return req_rank <= allowed_rank

    pairs_checked = 0
    for grain, tiers in GRANT_LEVEL_TIERS.items():
        tokens = [token for tier in tiers for token in tier]
        for required in tokens:
            for allowed in tokens:
                assert level_satisfies(grain, required, allowed) == legacy(
                    required, allowed
                ), (
                    f"same-grain pair ({grain}, {required!r}, {allowed!r}) "
                    "diverges from the legacy flat comparator"
                )
                pairs_checked += 1
        # the boolean allowed side is unchanged for every grain
        assert level_satisfies(grain, tokens[0], True) is True
        assert level_satisfies(grain, tokens[0], False) is False
    assert pairs_checked >= 90

    # The intended divergences: CROSS-GRAIN pairs the flat table GRANTED and
    # the per-grain comparator DENIES.
    assert legacy("read", "connect") is True       # shared rank 1
    assert level_satisfies("filesystem", "read", "connect") is False
    assert legacy("write", "use") is True          # shared rank 3
    assert level_satisfies("git", "write", "use") is False
    assert legacy("ask", "view") is True           # 2 <= 2.5
    assert level_satisfies("host_bash", "ask", "view") is False
    assert legacy("full", "allow") is True         # shared rank 4
    assert level_satisfies("mcp", "full", "allow") is False
