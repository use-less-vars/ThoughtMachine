"""Pin ``scripts/kb_reverify.py`` - the re-verify helper for ONE KB document.

The contract this script has to keep, almost all of it negative:

* it rewrites ONLY the mechanical facts a machine can measure
  (``last_verified``, ``last_verified_at``, ``verified_blobs``), and every other
  front-matter byte survives untouched - including the INLINE vs BLOCK list
  shape a document already uses (``kb_schema.render_front_matter`` is not used
  to write anything, because it renders every list inline);
* it appends exactly ONE dated, pure-ASCII record line that says in words that
  NO prose claim was re-measured, and running it a second time changes nothing;
* the sha it records is the sha the GATE compares (``git rev-parse HEAD:path``
  through ``scripts.git_read``) - the script spawns no process of its own, so
  the host-spawn census cannot grow a new offender from this file;
* a watched path with no blob at ``HEAD`` is left DATE-covered instead of being
  pinned to a sha the gate can never resolve (which would be a permanent
  "watched path missing at HEAD" - the one way this tool could make things
  worse);
* a MISSING document, a MISSING pinned path, an expired expiry and a document
  with no ``verified_against`` are loud and write NOTHING.

The git-backed cases build a real repository in ``tmp_path`` (``tests/`` is
outside the host-spawn census, so a test may spawn); the refusal cases need no
git at all.
"""

from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "kb_reverify.py"
KB_ROOT = ".thoughtmachine/knowledge"
DOC_REL = f"{KB_ROOT}/project/doc.md"

#: A sha no committed file has: the "stale" side of every fixture.
BOGUS_SHA = "1" * 40

TODAY = "2026-06-01"


def _load_script():
    """Import scripts/kb_reverify.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("kb_reverify_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


REVERIFY = _load_script()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    """Run real git in ``repo``; assert success and return stdout."""
    result = subprocess.run(
        [
            "git",
            "-c", "user.email=kb-reverify-test@example.com",
            "-c", "user.name=kb reverify test",
            "-c", "commit.gpgsign=false",
            "-c", "core.autocrlf=false",
            *args,
        ],
        cwd=str(repo),
        env=dict(os.environ, **(env or {})),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _dated(stamp: str) -> dict:
    """Commit env that pins the commit date, so ``--since`` is deterministic."""
    return {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}


@pytest.fixture()
def repo(tmp_path):
    """A real git checkout: two committed files dated 2026-01-02."""
    root = tmp_path / "repo"
    (root / "tools").mkdir(parents=True)
    (root / "tools" / "thing.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base", env=_dated("2026-01-02T12:00:00"))
    return root


def _head_sha(repo: Path, path: str) -> str:
    return _git(repo, "rev-parse", f"HEAD:{path}").strip()


def _write_doc(repo: Path, front: list[str], body: str = "", name: str = "doc.md") -> Path:
    path = repo / KB_ROOT / "project" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + "\n".join(front) + "\n---\n" + body, encoding="utf-8")
    return path


def _run(capsys, *argv: str) -> tuple[int, str]:
    code = REVERIFY.main(list(argv))
    return code, capsys.readouterr().out


def _reverify(capsys, repo: Path, doc: Path | str = DOC_REL, *extra: str) -> tuple[int, str]:
    return _run(capsys, "--repo-root", str(repo), "--today", TODAY, str(doc), *extra)


# --------------------------------------------------------------------------
# The command line and the spawn surface
# --------------------------------------------------------------------------
def test_help_states_the_boundary_the_sha_choice_and_the_exit_codes(capsys):
    with pytest.raises(SystemExit) as excinfo:
        REVERIFY.main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "MECHANICAL facts" in out
    assert "git rev-parse HEAD:<path>" in out
    assert "hash-object" in out and "PERMANENTLY stale" in out
    assert "no prose claim was re-measured" in out
    assert "--dry-run" in out and "--no-record" in out
    assert "EXIT CODES" in out
    for code in ("0 ", "1 ", "2 "):
        assert code in out


def test_the_script_spawns_no_process_of_its_own():
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert "subprocess" not in [alias.name for alias in node.names]
        if isinstance(node, ast.ImportFrom):
            assert node.module not in ("subprocess", "os", "pty", "multiprocessing")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            assert node.value.id != "os", "scripts/kb_reverify.py must not touch os.*"
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    assert "import subprocess" not in source
    assert "from scripts import git_read" in source


def test_the_git_runner_is_scripts_git_read_and_drops_the_git_token(monkeypatch):
    calls: list[tuple] = []

    def fake_run(argv, *, cwd=None, timeout=None, safe_directory=False):
        calls.append((tuple(argv), cwd, timeout, safe_directory))
        return SimpleNamespace(returncode=0, stdout="deadbeef\n", stderr="")

    monkeypatch.setattr(REVERIFY.git_read, "run", fake_run)
    assert REVERIFY._git_runner(["git", "rev-parse", "HEAD:tools/x.py"], "/somewhere") == (
        0, "deadbeef\n")
    assert calls == [(("rev-parse", "HEAD:tools/x.py"), "/somewhere", 120, True)]


# --------------------------------------------------------------------------
# Refusals: nothing written, loud words, non-zero exit
# --------------------------------------------------------------------------
def test_a_missing_document_refuses_and_writes_nothing(capsys, repo):
    code, out = _reverify(capsys, repo, f"{KB_ROOT}/project/ghost.md")
    assert code == 2
    assert "REFUSED" in out and "no such document" in out and "nothing written" in out
    assert not (repo / KB_ROOT / "project" / "ghost.md").exists()


def test_a_document_without_front_matter_refuses_and_writes_nothing(capsys, repo):
    path = repo / KB_ROOT / "project" / "doc.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# just prose\n", encoding="utf-8")
    before = path.read_bytes()
    code, out = _reverify(capsys, repo)
    assert code == 2
    assert "no front matter" in out
    assert path.read_bytes() == before


def test_a_missing_pinned_path_is_a_loud_refusal_and_writes_nothing(capsys, repo):
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py, tools/ghost.py]", "expires_when: never",
    ], body="[MEASURED] something.\n")
    before = doc.read_bytes()
    code, out = _reverify(capsys, repo)
    assert code == 2
    assert "MISSING tools/ghost.py" in out
    assert "nothing written" in out
    assert doc.read_bytes() == before


def test_an_expired_document_owes_editorial_work_and_writes_nothing(capsys, repo):
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]", "expires_when: 2026-02-01",
    ], body="[MEASURED] something.\n")
    before = doc.read_bytes()
    code, out = _reverify(capsys, repo)
    assert code == 1
    assert "OWES WORK" in out and "expires_when has passed" in out
    assert "nothing written" in out
    assert doc.read_bytes() == before


def test_a_document_with_no_verified_against_owes_work_and_writes_nothing(capsys, repo):
    doc = _write_doc(repo, ["title: Thing", "last_verified: 2026-01-05"],
                     body="[MEASURED] something.\n")
    before = doc.read_bytes()
    code, out = _reverify(capsys, repo)
    assert code == 1
    assert "no verified_against list to stamp" in out
    assert doc.read_bytes() == before


# --------------------------------------------------------------------------
# A fresh document is left alone; a stale one is fixed mechanically
# --------------------------------------------------------------------------
def test_a_fresh_document_is_left_alone_and_exits_zero(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={sha}]", "expires_when: never",
    ], body="[MEASURED] something.\n")
    before = doc.read_bytes()
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "before: fresh" in out
    assert "nothing to do" in out
    assert doc.read_bytes() == before


def test_a_stale_document_gets_its_blob_stamped_and_one_record_line(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "tier: 2", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
        "owner: housekeeping",
    ], body="# Thing\n\n[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    text = doc.read_text(encoding="utf-8")
    assert f"last_verified: {TODAY}" in text
    assert f"verified_blobs: [tools/thing.py={sha}]" in text
    assert f"path CHANGED tools/thing.py: recorded {BOGUS_SHA[:12]} / HEAD {sha[:12]}" in out
    # every other front-matter byte survived
    for kept in ("title: Thing", "tier: 2", "expires_when: never", "owner: housekeeping",
                 "verified_against: [tools/thing.py]"):
        assert kept in text
    # the gate's own verdict, on the text this run wrote
    meta, _body = REVERIFY.kb_schema.parse_front_matter(text)
    status, reason = REVERIFY.kb_schema.staleness(
        meta, repo, runner=REVERIFY._git_runner, today=dt.date(2026, 6, 1))
    assert (status, reason) == ("fresh", "")


def test_the_record_line_is_one_ascii_line_that_names_the_boundary(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    lines = doc.read_text(encoding="utf-8").splitlines()
    record = [line for line in lines if "kb_reverify:" in line]
    assert len(record) == 1
    line = record[0]
    assert line.startswith(f"[MEASURED] {TODAY} kb_reverify: verified_blobs stamped at HEAD for 1 ")
    assert f"changed: tools/thing.py {BOGUS_SHA[:12]}->{sha[:12]}" in line
    assert f"last_verified 2026-01-05->{TODAY}" in line
    assert line.endswith("No prose claim in this document was re-measured by this tool.")
    assert line.isascii()
    assert lines[-1] == line, "the record line is the LAST line of the document"
    assert out.isascii()


def test_a_second_run_changes_nothing_and_does_not_duplicate_the_record_line(capsys, repo):
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    first_code, _first_out = _reverify(capsys, repo)
    after_first = doc.read_text(encoding="utf-8")
    second_code, second_out = _reverify(capsys, repo)
    assert (first_code, second_code) == (0, 0)
    assert "nothing to do" in second_out
    assert doc.read_text(encoding="utf-8") == after_first
    assert after_first.count("kb_reverify:") == 1


def test_an_abbreviated_recorded_sha_is_normalised_to_the_full_sha(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={sha[:12]}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    # kb_schema compares the full string, so a 12-hex prefix IS stale to the gate
    assert "before: stale" in out
    assert "path UNCHANGED tools/thing.py" in out
    assert f"verified_blobs: [tools/thing.py={sha}]" in doc.read_text(encoding="utf-8")


def test_a_recorded_blob_for_a_path_no_longer_watched_is_pruned(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}, tools/gone.py={BOGUS_SHA}]",
        "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "path PRUNED tools/gone.py" in out
    text = doc.read_text(encoding="utf-8")
    assert f"verified_blobs: [tools/thing.py={sha}]" in text
    assert "tools/gone.py" not in text


def test_last_verified_at_is_restamped_only_where_the_key_exists(capsys, repo, monkeypatch):
    monkeypatch.setattr(REVERIFY, "_now_utc",
                        lambda: dt.datetime(2026, 6, 1, 10, 20, 30, tzinfo=dt.timezone.utc))
    with_key = _write_doc(repo, [
        "title: With instant", "last_verified: 2026-01-05",
        "last_verified_at: 2026-01-05T09:00:00Z",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n", name="with.md")
    without_key = _write_doc(repo, [
        "title: Without instant", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n", name="without.md")
    code_a, _out_a = _reverify(capsys, repo, f"{KB_ROOT}/project/with.md")
    code_b, _out_b = _reverify(capsys, repo, f"{KB_ROOT}/project/without.md")
    assert (code_a, code_b) == (0, 0)
    assert "last_verified_at: 2026-06-01T10:20:30Z" in with_key.read_text(encoding="utf-8")
    assert "last_verified_at" not in without_key.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# List shape: inline stays inline, block stays block
# --------------------------------------------------------------------------
def test_a_block_list_document_keeps_its_block_shape(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    gitignore_sha = _head_sha(repo, ".gitignore")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-01",
        "verified_against:",
        '  - "tools/thing.py"',
        '  - ".gitignore"',
        "expires_when: never",
    ], body="no tags here.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    text = doc.read_text(encoding="utf-8")
    assert "verified_blobs: [" not in text, "a block document must not gain an inline list"
    assert "verified_blobs:" in text
    assert f'  - "tools/thing.py={sha}"' in text
    assert f'  - ".gitignore={gitignore_sha}"' in text
    # the block the shape was copied from is untouched, byte for byte
    assert '  - "tools/thing.py"\n  - ".gitignore"' in text
    assert "no tags here." in text


def test_an_inline_document_stays_inline(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, _out = _reverify(capsys, repo)
    assert code == 0
    text = doc.read_text(encoding="utf-8")
    assert f"verified_blobs: [tools/thing.py={sha}]\n" in text
    assert "verified_blobs:\n" not in text


# --------------------------------------------------------------------------
# The untracked watched path: reported, date-covered, never pinned
# --------------------------------------------------------------------------
def test_a_watched_path_with_no_blob_at_head_is_left_date_covered(capsys, repo):
    (repo / "ignored.txt").write_text("a scratch note\n", encoding="utf-8")
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py, ignored.txt]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "path UNTRACKED ignored.txt" in out
    assert "left DATE-covered" in out
    text = doc.read_text(encoding="utf-8")
    assert f"verified_blobs: [tools/thing.py={sha}]" in text
    assert "ignored.txt=" not in text, "no blob entry for an untracked path"
    meta, _body = REVERIFY.kb_schema.parse_front_matter(text)
    status, reason = REVERIFY.kb_schema.staleness(
        meta, repo, runner=REVERIFY._git_runner, today=dt.date(2026, 6, 1))
    assert (status, reason) == ("fresh", ""), "stamping an unresolvable sha would be permanent staleness"


# --------------------------------------------------------------------------
# The claim lines: printed with file line numbers, never "verified"
# --------------------------------------------------------------------------
def test_claim_lines_are_printed_with_file_line_numbers_and_classes(capsys, repo):
    body = ("# Thing\n\n[MEASURED] alpha claim.\n\nwrapped prose.\n"
            "[PLAN] beta plan.\n[UNVERIFIED] gamma.\nplain line.\n")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body=body)
    code, out = _reverify(capsys, repo)
    assert code == 0
    file_lines = doc.read_text(encoding="utf-8").splitlines()
    for tag, expected in (("[MEASURED] alpha claim.", "MEASURED"),
                          ("[PLAN] beta plan.", "PLAN"),
                          ("[UNVERIFIED] gamma.", "UNVERIFIED")):
        number = file_lines.index(tag) + 1
        assert f"{number:>5}  {expected}  {tag}" in out
    assert "plain line." not in out
    assert "claim lines to re-measure BY HAND (3 tagged line(s)" in out


def test_a_body_without_evidence_tags_says_so_instead_of_inventing_a_list(capsys, repo):
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="# Thing\n\nno tags at all here.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "NONE FOUND" in out
    assert "has measured nothing in the prose" in out
    assert "claim lines to re-measure BY HAND: NONE FOUND" in out


# --------------------------------------------------------------------------
# --dry-run and --no-record
# --------------------------------------------------------------------------
def test_dry_run_writes_nothing_and_reports_the_same_verdict(capsys, repo):
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    before = doc.read_bytes()
    code, out = _reverify(capsys, repo, DOC_REL, "--dry-run")
    assert code == 0
    assert doc.read_bytes() == before
    assert "--dry-run" in out and "WOULD write" in out
    assert "after: fresh" in out


def test_no_record_rewrites_the_front_matter_without_a_record_line(capsys, repo):
    sha = _head_sha(repo, "tools/thing.py")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo, DOC_REL, "--no-record")
    assert code == 0
    text = doc.read_text(encoding="utf-8")
    assert f"verified_blobs: [tools/thing.py={sha}]" in text
    assert "kb_reverify:" not in text
    assert "record line: NONE (--no-record)" in out
    assert text.endswith("[MEASURED] alpha claim.\n")


# --------------------------------------------------------------------------
# The size ratchet the record line spends
# --------------------------------------------------------------------------
def test_a_record_line_past_the_frozen_ceiling_is_reported_loudly(capsys, repo):
    baseline = repo / "scripts" / "kb_size_baseline.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text('{"version": 1, "files": {"project/doc.md": 10}}', encoding="utf-8")
    doc = _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "PAST THE CEILING" in out
    assert "--no-record" in out
    assert "frozen ceiling 10 for project/doc.md" in out
    assert len(doc.read_bytes()) > 10


def test_a_document_under_its_ceiling_is_reported_within_it(capsys, repo):
    baseline = repo / "scripts" / "kb_size_baseline.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text('{"version": 1, "files": {"project/doc.md": 100000}}', encoding="utf-8")
    _write_doc(repo, [
        "title: Thing", "last_verified: 2026-01-05",
        "verified_against: [tools/thing.py]",
        f"verified_blobs: [tools/thing.py={BOGUS_SHA}]", "expires_when: never",
    ], body="[MEASURED] alpha claim.\n")
    code, out = _reverify(capsys, repo)
    assert code == 0
    assert "within the ceiling" in out
    assert "PAST THE CEILING" not in out


# --------------------------------------------------------------------------
# The pure helpers
# --------------------------------------------------------------------------
def test_render_list_honours_the_shape_it_is_given():
    inline = REVERIFY._render_list("verified_blobs", ["a=1", "b=2"],
                                   REVERIFY.ListShape(inline=True))
    assert inline == ["verified_blobs: [a=1, b=2]"]
    block = REVERIFY._render_list("verified_blobs", ["a=1"],
                                  REVERIFY.ListShape(inline=False, indent="  ", quote='"'))
    assert block == ["verified_blobs:", '  - "a=1"']


def test_shape_of_reads_inline_block_indent_and_quoting():
    lines = ["---", "abstract: [a, b]", "quoted: [\"a\"]", "block:", '  - "x"', "---"]
    assert REVERIFY._shape_of(lines, 5, 1) == REVERIFY.ListShape(inline=True, quote="")
    assert REVERIFY._shape_of(lines, 5, 2) == REVERIFY.ListShape(inline=True, quote='"')
    assert REVERIFY._shape_of(lines, 5, 3) == REVERIFY.ListShape(
        inline=False, indent="  ", quote='"')


def test_append_record_line_adds_one_trailing_newline_only():
    assert REVERIFY._append_record_line("body\n", "line") == "body\nline\n"
    assert REVERIFY._append_record_line("body", "line") == "body\nline\n"
    assert REVERIFY._append_record_line("body\n", "") == "body\n"


def test_the_record_line_names_at_most_three_changed_paths():
    rows = [REVERIFY.Row(path=f"p{i}.py", recorded="a" * 40, current="b" * 40,
                         verdict="CHANGED") for i in range(5)]
    line = REVERIFY._record_line(day=TODAY, pairs=[], rows=rows,
                                 old_verified="2026-01-05", new_verified=TODAY)
    assert "(+2 more)" in line
    assert line.count("->") == 3 + 1  # three shas, plus last_verified
    assert line.isascii()
