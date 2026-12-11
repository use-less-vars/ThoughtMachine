"""Tests for scripts/check_docs_tracked.py.

git is monkeypatched at the module's single git seam (``_git``), so no test
spawns a process and none needs a real repository or a git binary.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import check_docs_tracked as cdt  # noqa: E402


def _write_tree(root: Path, names: list[str]) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")


#: The exact argv of each of the script's two git calls. Pinned as tuples, not
#: as ``argv[0] == "ls-files"``: dropping ``--ignored``/``--exclude-standard``
#: makes real git return every untracked path, so untracked-but-not-ignored docs
#: would be reported as ignored and no looser assertion would notice.
_TRACKED_ARGV = ("ls-files", "-z", "--", "docs")
_IGNORED_ARGV = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", "docs")


def _fake_git(tracked: list[str], ignored: list[str]):
    """Stand-in for ``cdt._git``: serves the two ls-files calls, nothing else."""

    def _git(argv, root):
        if argv not in (_TRACKED_ARGV, _IGNORED_ARGV):
            raise AssertionError(
                f"unexpected git argv: {argv!r} -- the ignore query must keep "
                "--exclude-standard, or untracked-but-not-ignored docs are reported as ignored"
            )
        paths = ignored if argv == _IGNORED_ARGV else tracked
        return 0, "".join(f"{p}\0" for p in paths), ""

    return _git


def _unavailable_git(argv, root):
    raise cdt.GitUnavailable("the git binary is not installed")


def _failing_git(argv, root):
    """git is present and ran, but it failed -- not the same as git being absent."""
    return 128, "", "fatal: not a git repository (or any of the parent directories): .git"


def _last_line(out: str) -> str:
    return [line for line in out.splitlines() if line.strip()][-1]


def test_present_but_ignored_is_findings(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/kept.md", "docs/hidden.md"])
    monkeypatch.setattr(cdt, "_git", _fake_git(["docs/kept.md"], ["docs/hidden.md"]))

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "docs/hidden.md: present but ignored" in out
    assert "check_docs_tracked: FINDINGS" in _last_line(out)


def test_tracked_but_missing_is_findings(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/kept.md"])
    monkeypatch.setattr(cdt, "_git", _fake_git(["docs/kept.md", "docs/gone.md"], []))

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "docs/gone.md: tracked but missing on disk" in out
    assert "check_docs_tracked: FINDINGS" in _last_line(out)


def test_clean_tree_is_ok_and_reports_a_nonzero_count(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/a.md", "docs/sub/b.md"])
    monkeypatch.setattr(cdt, "_git", _fake_git(["docs/a.md", "docs/sub/b.md"], []))

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 0
    assert "check_docs_tracked: OK (checked 2 docs paths)" in _last_line(out)
    assert "docs/a.md" not in out


def test_untracked_and_not_ignored_is_not_reported(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/new.md"])
    monkeypatch.setattr(cdt, "_git", _fake_git([], []))

    rc = cdt.main(["--root", str(tmp_path)])

    assert rc == 0
    assert "docs/new.md" not in capsys.readouterr().out


def test_git_unavailable_is_unknown_and_never_ok(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/a.md"])
    monkeypatch.setattr(cdt, "_git", _unavailable_git)

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 2
    assert "check_docs_tracked: UNKNOWN" in _last_line(out)
    assert "git" in out


def test_git_failing_is_unknown_not_ok(tmp_path, monkeypatch, capsys) -> None:
    _write_tree(tmp_path, ["docs/a.md"])
    monkeypatch.setattr(cdt, "_git", _failing_git)

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 2
    assert rc != 0
    assert "check_docs_tracked: UNKNOWN" in _last_line(out)
    assert "rc=128" in out


def test_empty_docs_is_never_a_silent_ok(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cdt, "_git", _fake_git([], []))

    rc = cdt.main(["--root", str(tmp_path)])
    out = capsys.readouterr().out

    assert rc == 2
    assert "check_docs_tracked: UNKNOWN" in _last_line(out)
    assert "nothing was measured" in out
