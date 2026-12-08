"""Output-honesty tests for ``scripts/frontend_build_gate.py`` (stamp v3).

Why these exist
---------------
The stamp used to hash the frontend INPUTS only, so any ``vite build`` -- run by
hand, from another worktree, or a restored ``dist/`` -- inherited a matching
stamp and the gate answered ``skip`` for a bundle nobody certified.  The stamp
now carries a second digest over ``dist/`` itself; these tests pin the output
side of that contract, plus the paths that must keep building.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = REPO_ROOT / "scripts" / "frontend_build_gate.py"


def _load_gate():
    """Import ``scripts/frontend_build_gate.py`` by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("frontend_build_gate_under_test", GATE_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {GATE_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load_gate()


def _make_frontend(root: Path) -> Path:
    """A minimal frontend: inputs, ``src/``, and a non-empty ``dist/``."""
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.js").write_text("console.log('v1')\n", encoding="utf-8")
    (root / "index.html").write_text("<div id=root></div>\n", encoding="utf-8")
    (root / "package.json").write_text('{"name": "frontend"}\n', encoding="utf-8")
    (root / "dist" / "assets").mkdir(parents=True)
    (root / "dist" / "index.html").write_text("<html>built</html>\n", encoding="utf-8")
    (root / "dist" / "assets" / "app.js").write_text("bundle-v1\n", encoding="utf-8")
    return root


def _stamp(frontend: Path) -> str:
    code = gate.main(["stamp", "--frontend-dir", str(frontend)])
    assert code == 0, f"stamp failed with exit code {code}"
    return (frontend / gate.STAMP_NAME).read_text(encoding="utf-8")


def _check(frontend: Path, capsys) -> tuple[str, str, str]:
    """Run ``check``; return (decision, reason, stderr)."""
    capsys.readouterr()  # drop anything printed by setup
    code = gate.main(["check", "--frontend-dir", str(frontend)])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.startswith("TM_FRONTEND_DECISION=")]
    assert code == 0, captured.out
    assert len(lines) == 1, f"expected exactly one decision line, got: {captured.out!r}"
    fields = dict(part.split("=", 1) for part in lines[0].split())
    return fields["TM_FRONTEND_DECISION"], fields["reason"], captured.err


def test_identical_inputs_and_untouched_dist_skips(tmp_path, capsys):
    """A stamp written after the build certifies BOTH sides: same inputs, same
    bundle => skip."""
    frontend = _make_frontend(tmp_path / "frontend")

    stamp_text = _stamp(frontend)
    assert len(stamp_text.split()) == 2, stamp_text

    decision, reason, _ = _check(frontend, capsys)
    assert (decision, reason) == ("skip", "stamp-matches")


def test_dist_mutated_after_stamp_builds_with_output_not_from_gate(tmp_path, capsys):
    """Inputs untouched, ``dist/`` changed by something other than this gate
    (a manual build, another worktree, a restored bundle): the stamp no longer
    describes the output on disk, so the gate must build and say why."""
    frontend = _make_frontend(tmp_path / "frontend")
    _stamp(frontend)
    assert _check(frontend, capsys)[:2] == ("skip", "stamp-matches")

    (frontend / "dist" / "assets" / "extra.js").write_text("smuggled\n", encoding="utf-8")

    decision, reason, stderr = _check(frontend, capsys)
    assert (decision, reason) == ("build", "output-not-from-gate")
    assert "produced outside this gate" in stderr, stderr


def test_legacy_one_digest_stamp_builds_with_stamp_schema_old(tmp_path, capsys):
    """A pre-v3 (one-token) stamp certifies only the inputs; it must not be
    upgraded by guessing -- it is invalidated."""
    frontend = _make_frontend(tmp_path / "frontend")
    (frontend / gate.STAMP_NAME).write_text("0123456789ab\n", encoding="utf-8")

    decision, reason, _ = _check(frontend, capsys)
    assert (decision, reason) == ("build", "stamp-schema-old")


def test_input_change_still_builds_with_source_changed(tmp_path, capsys):
    """The input side of the stamp is unchanged by this fix: editing ``src/``
    still answers ``source-changed``."""
    frontend = _make_frontend(tmp_path / "frontend")
    _stamp(frontend)

    (frontend / "src" / "main.js").write_text("console.log('v2')\n", encoding="utf-8")

    decision, reason, _ = _check(frontend, capsys)
    assert (decision, reason) == ("build", "source-changed")


def test_missing_dist_still_builds_with_output_missing(tmp_path, capsys):
    """A stamp whose output does not exist still builds -- the original
    stale-bundle check must not be shadowed by the new digest comparison."""
    frontend = _make_frontend(tmp_path / "frontend")
    _stamp(frontend)

    (frontend / "dist" / "assets" / "app.js").unlink()
    (frontend / "dist" / "index.html").unlink()
    (frontend / "dist" / "assets").rmdir()
    (frontend / "dist").rmdir()

    decision, reason, _ = _check(frontend, capsys)
    assert (decision, reason) == ("build", "output-missing")
