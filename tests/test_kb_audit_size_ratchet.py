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

import pytest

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


def _report_result(kb_root: Path, ratchet: dict) -> dict:
    """A whole result with only the size-ratchet section real.

    ``render_text`` reads every section; a guard about one section supplies the rest
    empty-but-well-shaped rather than inventing numbers for them.
    """
    return {
        "kb_root": kb_root.as_posix(),
        "stale": {"status": "ok", "count": 0, "files": [], "unverified": [], "reason": ""},
        "expired": {"count": 0, "files": []},
        "orphans": {"count": 0, "files": [], "truncated": False},
        "duplicates": {"count": 0, "files": []},
        "old_scratch": {"count": 0, "files": [], "max_age_days": 14},
        "size_ratchet": ratchet,
        "untiered": {"count": 0, "files": [], "truncated": False},
    }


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
    # Both files are NEW, so the record has to route them, and this suite has no git.
    # The list says both are tracked: the committed baseline owns them, which is what
    # this test asserts. The SECOND record adopts nothing, so it reads no list at all.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("personal/a.md\nproject/b.md\n", encoding="utf-8")
    record = ["--kb-root", str(kb_root), "--baseline", str(baseline_path),
              "--update-baseline", "--free-bytes", "4096",
              "--assume-tracked-paths", str(tracked)]

    assert RATCHET.main(record) == 0
    first = baseline_path.read_bytes()
    assert RATCHET.main(record) == 0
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


# --- the advisory cap is not silent ---------------------------------------


def test_advisory_total_is_stated_and_truncation_marked(tmp_path, capsys):
    """More advisories than LIST_LIMIT must not read as the whole list.

    The real corpus hit this silently: 95 'baselined but not on disk' advisories, 40
    printed, no marker and no total - a reader could not tell 55 were hidden. The
    findings marker is NOT enough: it describes a different list with its own cap.

    That class now prints as ONE collapsed line (see the absent-class tests below), so
    this pins the cap on the class that still prints one line per advisory: slack ceilings.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", "kept\n")
    slack = {f"personal/slack-{i:02d}.md": {"bytes": 60, "lines": 1}
             for i in range(RATCHET.LIST_LIMIT + 5)}
    for rel in slack:
        _write(kb_root, rel, "x")  # 1 byte against a 60-byte ceiling: an advisory, not a finding
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(json.dumps(_baseline({"project/kept.md": {"bytes": 5, "lines": 1}, **slack})),
                             encoding="utf-8")
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path)]

    RATCHET.main(argv + ["--json"])
    ratchet = json.loads(capsys.readouterr().out)["size_ratchet"]
    assert ratchet["advisory_count"] == len(slack)
    assert len(ratchet["advisories"]) == RATCHET.LIST_LIMIT
    assert ratchet["advisories_truncated"] is True
    # Findings keep their own flag: nothing here exceeds a ceiling.
    assert ratchet["truncated"] is False

    # The TEXT is rendered from the whole report shape with only this section real: the
    # fixture's 45 files-on-disk are also 45 orphans and 45 untiered docs, and THEIR
    # truncation markers are not what this guard is about.
    text = RATCHET.render_text(_report_result(kb_root, ratchet), REPO_ROOT)
    assert f"  advisories: {len(slack)}" in text
    assert f"  ... first {RATCHET.LIST_LIMIT} advisories shown" in text
    assert text.count("  (advisory) ") == RATCHET.LIST_LIMIT
    # The findings marker must not stand in for the advisories' one.
    assert f"  ... first {RATCHET.LIST_LIMIT} shown" not in text


def test_real_corpus_advisory_total_is_never_hidden():
    """The REAL KB tree, with the total read from the result at run time.

    Nothing is hard-coded: if the baseline grows or shrinks tomorrow this guard keeps
    its meaning - it fails only when the report disagrees with the result it rendered.
    """
    kb_root = REPO_ROOT / RATCHET.DEFAULT_KB_ROOT
    if not kb_root.is_dir():
        pytest.skip(f"no KB tree at {kb_root}")
    ratchet = RATCHET.report_size_ratchet(kb_root, RATCHET.load_baseline(RATCHET.DEFAULT_BASELINE_PATH))

    assert ratchet["advisories_truncated"] is (ratchet["advisory_count"] > RATCHET.LIST_LIMIT)
    text = RATCHET.render_text(_report_result(kb_root, ratchet), REPO_ROOT)
    assert f"  advisories: {ratchet['advisory_count']}" in text
    # The reported total is still the whole list, and the absent class is still ONE line:
    # what is rendered is that line plus the advisories that print one per line.
    assert len(_advisory_lines(text)) == ((1 if ratchet["absent_count"] else 0)
                                          + len(ratchet["other_advisories"]))
    if ratchet["other_advisories_truncated"]:
        assert f"  ... first {RATCHET.LIST_LIMIT} advisories shown" in text
    else:
        assert "... advisories shown" not in text


# --- the baselined-but-absent class is ONE line, not a wall of them ----------
#
# The baseline is TRACKED and the documents it names are not, so a worktree, a clone or
# CI measures the same class of entry absent every single time. 96 identical-class lines
# is how the two real advisories beside them get ignored, and it is one fact, not 96.


def _absent_entries(n: int) -> dict:
    return {f"personal/gone-{i:02d}.md": {"bytes": 50, "lines": 1} for i in range(n)}


def _advisory_lines(text: str) -> list:
    return [line for line in text.splitlines() if line.startswith("  (advisory) ")]


def _result_with_absent(base: Path, n: int, *, linked: bool = False,
                        main_worktree=None) -> dict:
    """A renderable result whose ONLY advisories are ``n`` absent-baselined entries."""
    kb_root = base / "kb"
    _write(kb_root, "project/kept.md", "kept\n")
    ratchet = RATCHET.report_size_ratchet(
        kb_root, _baseline({"project/kept.md": {"bytes": 5, "lines": 1}, **_absent_entries(n)}))
    assert ratchet["advisory_count"] == n, "the fixture must be advisories, not findings"
    result = _report_result(kb_root, ratchet)
    result["linked_worktree"] = linked
    result["main_worktree"] = main_worktree
    return result


def test_the_absent_class_collapses_to_one_line_naming_the_measured_count(tmp_path):
    result = _result_with_absent(tmp_path, 96)
    text = RATCHET.render_text(result, tmp_path)

    lines = _advisory_lines(text)
    assert len(lines) == 1, lines
    assert "96 paths baselined-but-absent from this checkout" in lines[0]
    assert result["size_ratchet"]["absent_count"] == 96, "the count is the measurement, not a cap"
    # Not 40 paths and a truncation marker: the per-path list is opt-in (--verbose).
    assert "personal/gone-00.md" not in text


def test_one_absent_entry_is_also_exactly_one_line(tmp_path):
    """No threshold: collapsing is how the class is RENDERED, not a size trigger."""
    lines = _advisory_lines(RATCHET.render_text(_result_with_absent(tmp_path, 1), tmp_path))
    assert len(lines) == 1, lines
    assert "1 path baselined-but-absent from this checkout" in lines[0]


def test_the_collapsed_line_names_the_main_working_tree_only_when_it_is_known(tmp_path):
    main_worktree = (tmp_path / "primary").as_posix()

    # A linked worktree whose anchor RESOLVED: the files are somewhere, and it is known.
    result = _result_with_absent(tmp_path / "wt", 3, linked=True, main_worktree=main_worktree)
    line = _advisory_lines(RATCHET.render_text(result, tmp_path / "wt"))[0]
    assert f"main working tree {main_worktree}" in line

    # A PRIMARY checkout: its own root IS the main working tree, so there is no second
    # location to name - a path here would be a fact that was never resolved.
    result = _result_with_absent(tmp_path / "pc", 3, linked=False, main_worktree=main_worktree)
    line = _advisory_lines(RATCHET.render_text(result, tmp_path / "pc"))[0]
    assert main_worktree not in line
    assert "main working tree" not in line
    assert "3 paths baselined-but-absent from this checkout" in line

    # A linked worktree whose anchor FAILED: nothing was resolved, so nothing is named.
    result = _result_with_absent(tmp_path / "wt2", 3, linked=True, main_worktree=None)
    line = _advisory_lines(RATCHET.render_text(result, tmp_path / "wt2"))[0]
    assert "main working tree" not in line


def test_verbose_lists_every_absent_path_and_the_default_does_not(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", "kept\n")
    absent = _absent_entries(5)
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(json.dumps(_baseline({"project/kept.md": {"bytes": 5, "lines": 1}, **absent})),
                             encoding="utf-8")
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path)]

    assert RATCHET.main(argv) == 0
    default = capsys.readouterr().out
    assert "personal/gone-00.md" not in default
    assert len(_advisory_lines(default)) == 1

    # ONE flag, wired from the command line to the line it expands.
    assert RATCHET.main(argv + ["--verbose"]) == 0
    verbose = capsys.readouterr().out
    for rel in absent:
        assert rel in verbose
    assert len(_advisory_lines(verbose)) == 1 + len(absent)


def test_the_record_path_still_sees_every_absent_entry(tmp_path, capsys):
    """The collapse is presentation: the recorder must still see all of them.

    Pinned so a later 'cleanup' of the report cannot quietly drop entries from what is
    CARRIED: ``--ratchet-record`` keeps every absent ceiling, and ``--drop-absent`` - the
    only thing that deletes them - still deletes every one.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", "kept\n")
    absent = {rel: 50 for rel in _absent_entries(RATCHET.LIST_LIMIT + 5)}
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(json.dumps({"version": 1, "free_bytes": 1024,
                                         "files": {"project/kept.md": 5, **absent}}),
                             encoding="utf-8")
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record"]

    assert RATCHET.main(argv) == 0
    written = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert set(absent) <= set(written)
    assert all(written[rel] == 50 for rel in absent), "a carried ceiling must not move"
    assert f"CARRIED {len(absent)} baseline entries" in capsys.readouterr().out

    assert RATCHET.main(argv + ["--drop-absent"]) == 0
    dropped = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert not set(absent) & set(dropped)
    assert dropped == {"project/kept.md": 5}


# --- the remedy line: the text report names the fix, not just the problem ---


def test_every_finding_renders_the_archival_remedy_and_a_clean_file_none(tmp_path):
    """A finding line gains an indented remedy with the budget in it; clean gains none.

    The number is the ratchet's own derivation, printed with a path a reader can paste
    at a shell - a reader of the text report has no other way to learn it.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(160))
    grown = RATCHET.report_size_ratchet(
        kb_root, _baseline({"personal/lessons.md": {"bytes": 100, "lines": 1}}))

    text = RATCHET.render_text(_report_result(kb_root, grown), tmp_path)
    tool = RATCHET.kb_size_ratchet.SPLIT_TOOL
    remedy = f"    remedy: {tool} --apply --target-bytes 100 "
    assert remedy in text
    assert f"{remedy}{kb_root.as_posix()}/personal/lessons.md" in text
    # The finding line is still there, and still the one the seam built.
    assert grown["files"][0]["message"] in text
    # ONCE per finding: the command lives on the ``remedy`` key alone, so the block
    # between this finding's line and the totals names the tool exactly one time.
    block = text.split(grown["files"][0]["message"])[1].split("\n  advisories:")[0]
    assert block.count(tool) == 1, block
    assert block.count("    remedy: ") == 1, block

    clean_root = tmp_path / "clean"
    _write(clean_root, "personal/lessons.md", _body(60))
    slack = RATCHET.report_size_ratchet(
        clean_root, _baseline({"personal/lessons.md": {"bytes": 100, "lines": 1}}))
    assert slack["count"] == 0, "the fixture must be a compliant file"
    assert "remedy:" not in RATCHET.render_text(_report_result(clean_root, slack), tmp_path)

