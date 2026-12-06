"""Guard for the size ratchet in scripts/kb_audit.py.

The ratchet exists because the KB's most useful file grew until nobody could
afford to read it, and a threshold would fail on day one. So the baseline is a
set of FROZEN CEILINGS: today's size, forbidden to grow. Every rule here was
chosen because the naive alternative is worse in a specific way:

* growth past a ceiling is a finding, because that is the whole point;
* shrinking is not a finding, only an advisory that the ceiling is now slack -
  a ratchet that punished tidying would be abandoned;
* a baselined file that is gone is not a finding either: a successful split
  deletes the monolith, and the post-split state must not be a red build;
* an unbaselined ``.md`` is free up to the free limit and a finding above it,
  so a new file cannot be born huge without anyone looking;
* non-``.md`` files are never measured: context cost is text, not a screenshot.

Dependency-free beyond pytest itself: no docker, no network, no vault, no git.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "kb_audit.py"


def _load_script():
    """Import scripts/kb_audit.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("kb_audit_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RATCHET = _load_script()


# --- helpers --------------------------------------------------------------


def _write(kb_root: Path, rel: str, text: str) -> Path:
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _baseline(files: dict, free_bytes: int = 1024) -> dict:
    return {"version": 1, "note": "frozen ceilings", "free_bytes": free_bytes, "files": files}


def _body(size: int) -> str:
    return "x" * size


# --- the rules ------------------------------------------------------------


def test_growth_past_the_ceiling_is_a_finding_naming_delta(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(160))
    result = RATCHET.report_size_ratchet(kb_root, _baseline({"personal/lessons.md": {"bytes": 100, "lines": 1}}))

    assert result["count"] == 1
    finding = result["files"][0]
    assert finding["path"] == "personal/lessons.md"
    assert finding["bytes"] == 160
    assert finding["ceiling"] == 100
    assert finding["delta"] == 60
    # The message, not just the record, has to name the file and the delta:
    # it is the only thing a reader of the text report sees.
    assert "personal/lessons.md" in finding["message"]
    assert "60 bytes" in finding["message"]


def test_shrink_is_an_advisory_not_a_finding(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(60))
    result = RATCHET.report_size_ratchet(kb_root, _baseline({"personal/lessons.md": {"bytes": 100, "lines": 1}}))

    assert result["count"] == 0
    assert result["advisory_count"] == 1
    advisory = result["advisories"][0]
    assert advisory["path"] == "personal/lessons.md"
    assert advisory["kind"] == "slack"
    assert "lowered by 40 bytes" in advisory["message"]


def test_baselined_file_that_is_absent_does_not_fail(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/kept.md", _body(10))
    result = RATCHET.report_size_ratchet(
        kb_root,
        _baseline({"personal/split-away.md": {"bytes": 999, "lines": 9}, "personal/kept.md": {"bytes": 10, "lines": 1}}),
    )

    assert result["count"] == 0
    kinds = {a["path"]: a["kind"] for a in result["advisories"]}
    assert kinds["personal/split-away.md"] == "obsolete"


def test_unbaselined_markdown_is_free_until_the_free_limit(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/new.md", _body(500))
    baseline = _baseline({}, free_bytes=1000)
    assert RATCHET.report_size_ratchet(kb_root, baseline)["count"] == 0

    tight = RATCHET.report_size_ratchet(kb_root, baseline, free_bytes=100)
    assert tight["count"] == 1
    assert tight["files"][0]["unbaselined"] is True
    assert "not in the baseline" in tight["files"][0]["message"]


def test_non_markdown_files_are_never_measured(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/huge.txt", _body(50_000))
    _write(kb_root, "personal/shot.PNG", _body(50_000))
    result = RATCHET.report_size_ratchet(kb_root, _baseline({}, free_bytes=10))

    assert result["count"] == 0
    assert result["advisories"] == []


def test_update_baseline_is_deterministic_and_leaves_no_temp_file(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/b.md", "beta\n")
    _write(kb_root, "personal/a.md", "alpha\n")
    baseline_path = tmp_path / "kb_size_baseline.json"

    assert RATCHET.main(["--kb-root", str(kb_root), "--baseline", str(baseline_path),
                         "--update-baseline", "--free-bytes", "4096"]) == 0
    first = baseline_path.read_bytes()
    assert RATCHET.main(["--kb-root", str(kb_root), "--baseline", str(baseline_path),
                         "--update-baseline", "--free-bytes", "4096"]) == 0
    assert baseline_path.read_bytes() == first

    payload = json.loads(first.decode("utf-8"))
    assert list(payload["files"]) == ["personal/a.md", "project/b.md"]
    assert list(payload["files"]) == sorted(payload["files"])
    assert first.endswith(b"\n")
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_findings_are_zero_without_strict_and_one_with_it(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(400))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(json.dumps(_baseline({"personal/lessons.md": {"bytes": 10, "lines": 1}})),
                             encoding="utf-8")

    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path)]
    assert RATCHET.main(argv) == 0
    assert RATCHET.main(argv + ["--strict"]) == 1
