"""Tests for ``tools/kb_schema.py`` (stdlib-only KB schema helpers).

Hermetic: ``tmp_path`` only, no network, no real git, no repository imports.
The module is loaded straight from its file so this suite does not drag in
``tools/__init__.py`` (which imports the whole tool universe).
"""

from __future__ import annotations

import datetime
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "kb_schema.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("kb_schema_under_test", _MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


kb = _load_module()

parse_front_matter = kb.parse_front_matter
render_front_matter = kb.render_front_matter
validate = kb.validate
parse_date = kb.parse_date
discover = kb.discover
resolve = kb.resolve
link_graph = kb.link_graph
classify_dangling = kb.classify_dangling
staleness = kb.staleness
badge = kb.badge
default_runner = kb.default_runner
blob_sha = kb.blob_sha
parse_verified_blobs = kb.parse_verified_blobs


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _write(root: Path, rel: str, text: str = "# doc\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_runner(code: int = 0, output: str = ""):
    """Fake git runner: records calls, returns a canned (rc, stdout)."""
    calls: list[tuple[list[str], str]] = []

    def runner(args, cwd):
        calls.append((list(args), cwd))
        return code, output

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def raising_runner(exc: BaseException):
    def runner(args, cwd):
        raise exc

    return runner


FULL_DOC = """\
---
tier: 2
title: "Status Page"
owner: 'housekeeping'
last_verified: 2026-01-01
verified_against: [tools/x.py, docs/y.md]
block_list:
  - alpha
  - beta
empty_val:
null_val: null
tilde: ~
---

body line 1
body line 2
"""


# ---------------------------------------------------------------------------
# 1. front matter: parsing
# ---------------------------------------------------------------------------


def test_parse_no_front_matter_returns_text_unchanged():
    text = "# Hello\n\nNo front matter here.\n"
    assert parse_front_matter(text) == ({}, text)


def test_parse_empty_string():
    assert parse_front_matter("") == ({}, "")


def test_parse_full_front_matter_inline_and_block_lists():
    meta, body = parse_front_matter(FULL_DOC)

    assert meta["tier"] == "2"  # NOT coerced to int
    assert meta["title"] == "Status Page"
    assert meta["owner"] == "housekeeping"
    assert meta["last_verified"] == "2026-01-01"  # NOT coerced to a date
    assert meta["verified_against"] == ["tools/x.py", "docs/y.md"]
    assert meta["block_list"] == ["alpha", "beta"]
    assert meta["empty_val"] is None
    assert meta["null_val"] is None
    assert meta["tilde"] is None
    assert body == "body line 1\nbody line 2\n"


def test_parse_body_strips_exactly_one_leading_newline():
    meta, body = parse_front_matter("---\ntitle: x\n---\n\n\ntwo blank lines\n")
    assert meta == {"title": "x"}
    assert body == "\ntwo blank lines\n"


def test_parse_unterminated_block_is_not_front_matter():
    text = "---\ntitle: x\nowner: nobody\n\nbody without a fence\n"
    assert parse_front_matter(text) == ({}, text)


def test_parse_front_matter_must_start_on_the_first_line():
    text = "\n---\ntitle: x\n---\nbody\n"
    assert parse_front_matter(text) == ({}, text)


def test_render_round_trips_through_parse():
    meta = {
        "owner": "housekeeping",
        "tier": "2",
        "title": "Status",
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "docs/y.md"],
        "expires_when": "never",
        "zeta": "z",
        "alpha": "a",
        "dropped": None,
    }

    rendered = render_front_matter(meta)

    assert rendered.startswith("---\n")
    assert rendered.endswith("---\n")
    assert "dropped" not in rendered

    back, body = parse_front_matter(rendered + "the body\n")

    assert back == {k: v for k, v in meta.items() if v is not None}
    assert body == "the body\n"


def test_render_key_order_is_priority_then_alphabetical():
    rendered = render_front_matter(
        {
            "zeta": "z",
            "owner": "o",
            "alpha": "a",
            "tier": "1",
            "title": "t",
        }
    )
    keys = [
        line.split(":", 1)[0]
        for line in rendered.splitlines()
        if line.strip() and line.strip() != "---"
    ]
    assert keys == ["tier", "title", "owner", "alpha", "zeta"]


# ---------------------------------------------------------------------------
# 2. front matter: validation and dates
# ---------------------------------------------------------------------------


def test_validate_empty_meta_is_valid():
    assert validate({}) == []


def test_validate_accepts_good_meta_and_unknown_keys():
    assert (
        validate(
            {
                "tier": 2,
                "last_verified": "2026-01-01",
                "verified_against": ["tools/x.py"],
                "expires_when": "never",
                "whatever_else": "permitted",
            }
        )
        == []
    )
    assert validate({"tier": "2"}) == []
    assert validate({"tier": 0}) == []


def test_validate_rejects_bad_tier():
    for bad in (4, -1, "9", "two", True, [2]):
        errors = validate({"tier": bad})
        assert errors and any("tier" in error for error in errors), bad


def test_validate_rejects_bad_last_verified():
    errors = validate({"last_verified": "last tuesday"})
    assert errors and any("last_verified" in error for error in errors)


def test_validate_rejects_verified_against_as_bare_string():
    errors = validate({"verified_against": "tools/x.py"})
    assert len(errors) == 1
    assert "bare string" in errors[0]
    assert "verified_against" in errors[0]


def test_validate_expires_when_never_and_bad_date():
    assert validate({"expires_when": "never"}) == []
    assert validate({"expires_when": "2026-01-01"}) == []
    errors = validate({"expires_when": "whenever"})
    assert errors and any("expires_when" in error for error in errors)


def test_parse_date_variants():
    assert parse_date("2026-01-05") == datetime.date(2026, 1, 5)
    assert parse_date("2026-01") == datetime.date(2026, 1, 1)
    assert parse_date("2026") == datetime.date(2026, 1, 1)

    already = datetime.date(2026, 1, 5)
    assert parse_date(already) == already

    for bad in ("", "nope", "2026-13-01", "2026-02-31", None, 20260105, "05/01/2026"):
        assert parse_date(bad) is None, bad


# ---------------------------------------------------------------------------
# 3. discovery and resolution
# ---------------------------------------------------------------------------


@pytest.fixture()
def kb_tree(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    _write(root, "project/status.md")
    _write(root, "project/DISPATCH/README.md")
    _write(root, "personal/bugs_and_fixes.md")
    _write(root, "personal/task_tracker.md")
    _write(root, "PRIVATE/secret.md")
    _write(root, "_archive/old.md")
    _write(root, ".hidden/dot.md")
    _write(root, "project/notes.txt")
    return root


def test_discover_recurses_and_skips(kb_tree: Path):
    found = discover(kb_tree)
    assert sorted(found) == [
        "personal/bugs_and_fixes",
        "personal/task_tracker",
        "project/DISPATCH/README",
        "project/status",
    ]
    assert found["project/DISPATCH/README"].name == "README.md"
    assert found["project/status"] == kb_tree / "project" / "status.md"


def test_discover_missing_root_returns_empty(tmp_path: Path):
    assert discover(tmp_path / "does-not-exist") == {}
    assert discover(tmp_path / "kb") == {}


def test_discover_skips_machine_generated_handoff(tmp_path: Path):
    root = tmp_path / "kb"
    _write(root, "project/HANDOFF.md")
    _write(root, "project/notes.md")

    assert sorted(discover(root)) == ["project/notes"]


def test_resolve_exact_legacy_alias_and_suffix(kb_tree: Path):
    found = discover(kb_tree)

    assert resolve(found, "project/status") == found["project/status"]
    assert resolve(found, "bugs_and_fixes") == found["personal/bugs_and_fixes"]
    assert resolve(found, "task_tracker") == found["personal/task_tracker"]
    assert resolve(found, "DISPATCH/README") == found["project/DISPATCH/README"]
    assert resolve(found, "nope") is None
    assert resolve(found, "") is None

    ambiguous = {"a/x": Path("a/x.md"), "b/x": Path("b/x.md")}
    assert resolve(ambiguous, "x") is None
    assert resolve(ambiguous, "a/x") == Path("a/x.md")


# ---------------------------------------------------------------------------
# 4. link graph
# ---------------------------------------------------------------------------


@pytest.fixture()
def linked_kb(tmp_path: Path) -> Path:
    root = tmp_path / "kb"
    _write(
        root,
        "project/ORIENTATION.md",
        '---\ntitle: "[fake](nope.md)"\n---\n'
        "# Orientation\n\n"
        "[log](LOG.md)\n"
        "[gone](missing/nowhere.md)\n"
        "[web](https://example.com/x)\n"
        "[anchor](#section-1)\n"
        "[mail](mailto:someone@example.com)\n",
    )
    _write(root, "project/LOG.md", "# Log\n\n[bugs](../personal/bugs_and_fixes.md)\n")
    _write(
        root,
        "personal/bugs_and_fixes.md",
        "# Bugs\n\n[back](../project/ORIENTATION.md)\n",
    )
    _write(root, "orphan/notes.md", "# Notes\n\nNo links here.\n")
    return root


def test_link_graph_out_in_dangling_unreachable(linked_kb: Path):
    graph = link_graph(discover(linked_kb))

    assert set(graph) == {"out", "in", "dangling", "unreachable"}

    assert graph["out"]["project/ORIENTATION"] == ["project/LOG"]
    assert graph["out"]["project/LOG"] == ["personal/bugs_and_fixes"]
    assert graph["out"]["personal/bugs_and_fixes"] == ["project/ORIENTATION"]
    assert graph["out"]["orphan/notes"] == []

    assert graph["in"]["project/LOG"] == ["project/ORIENTATION"]
    assert graph["in"]["personal/bugs_and_fixes"] == ["project/LOG"]
    assert graph["in"]["project/ORIENTATION"] == ["personal/bugs_and_fixes"]

    assert graph["dangling"] == [["project/ORIENTATION", "missing/nowhere.md"]]
    assert graph["unreachable"] == ["orphan/notes"]


def test_link_graph_custom_roots_and_empty_graph(linked_kb: Path):
    graph = link_graph(discover(linked_kb), roots=["orphan/notes"])
    assert graph["unreachable"] == [
        "personal/bugs_and_fixes",
        "project/LOG",
        "project/ORIENTATION",
    ]

    empty = link_graph({})
    assert empty == {"out": {}, "in": {}, "dangling": [], "unreachable": []}


def test_link_graph_records_a_repeated_link_once(tmp_path: Path):
    """The same target linked twice by one file is ONE edge, not two records."""
    root = tmp_path / "kb"
    _write(
        root,
        "project/LOG.md",
        "# Log\n\n[gone](missing/nowhere.md)\n[gone again](missing/nowhere.md)\n",
    )

    graph = link_graph(discover(root))

    assert graph["dangling"] == [["project/LOG", "missing/nowhere.md"]]


@pytest.fixture()
def classified_kb(tmp_path: Path) -> Path:
    """A KB with one edge of each kind: external, excluded (x2) and broken."""
    root = tmp_path / "kb"
    _write(
        root,
        "project/ORIENTATION.md",
        "# Orientation\n\n"
        "[contracts](../../docs/CONTRACTS.md)\n"
        "[handoff](HANDOFF.md)\n"
        "[private](PRIVATE/README.md)\n"
        "[gone](missing/nowhere.md)\n"
        "[gone again](missing/nowhere.md)\n",
    )
    # Both exist INSIDE the root but discover() drops them (SKIP_FILES/SKIP_DIRS).
    _write(root, "project/HANDOFF.md", "# Handoff\n")
    _write(root, "project/PRIVATE/README.md", "# Private\n")
    # Real, and OUTSIDE the root: not the KB's to own.
    _write(tmp_path / "docs", "CONTRACTS.md", "# Contracts\n")
    return root


def test_classify_dangling_splits_external_excluded_and_broken(
    classified_kb: Path,
):
    kb_map = discover(classified_kb)
    graph = link_graph(kb_map)
    edges = classify_dangling(kb_map, graph["dangling"])

    assert set(edges) == {"broken", "excluded", "external"}
    # The duplicate link contributes one record to the deduped union.
    assert len(graph["dangling"]) == 4

    assert [(edge["source"], edge["target"]) for edge in edges["external"]] == [
        ("project/ORIENTATION", "../../docs/CONTRACTS.md")
    ]
    assert [
        (edge["source"], edge["target"], edge["resolved"])
        for edge in edges["excluded"]
    ] == [
        ("project/ORIENTATION", "HANDOFF.md", "project/HANDOFF.md"),
        ("project/ORIENTATION", "PRIVATE/README.md", "project/PRIVATE/README.md"),
    ]
    assert [(edge["source"], edge["target"]) for edge in edges["broken"]] == [
        ("project/ORIENTATION", "missing/nowhere.md")
    ]

    # Every dangling edge is classified exactly once: the key stays the union.
    assert sum(len(edges[kind]) for kind in edges) == len(graph["dangling"])


def test_classify_dangling_of_an_empty_graph(linked_kb: Path):
    kb_map = discover(linked_kb)
    assert classify_dangling(kb_map, []) == {
        "broken": [],
        "excluded": [],
        "external": [],
    }
    assert classify_dangling({}, []) == {"broken": [], "excluded": [], "external": []}


# ---------------------------------------------------------------------------
# 5. staleness
# ---------------------------------------------------------------------------


BASE_META = {
    "tier": "2",
    "owner": "housekeeping",
    "last_verified": "2026-01-01",
    "verified_against": ["tools/x.py", "personal/z.md", "unrelated.md"],
}


def test_staleness_expired_wins_and_skips_git(tmp_path: Path):
    runner = make_runner()
    meta = dict(BASE_META, expires_when="2025-06-01")

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert (status, reason) == ("expired", "expired when: 2025-06-01")
    assert runner.calls == []


def test_staleness_unknown_without_meta(tmp_path: Path):
    runner = make_runner()

    assert staleness({}, tmp_path, runner=runner) == (
        "unknown",
        "no last_verified/verified_against",
    )
    assert staleness({"last_verified": "2026-01-01"}, tmp_path, runner=runner) == (
        "unknown",
        "no last_verified/verified_against",
    )
    assert runner.calls == []


def test_staleness_unknown_when_git_is_unavailable(tmp_path: Path):
    assert staleness(BASE_META, tmp_path, runner=make_runner(1, "")) == (
        "unknown",
        "git unavailable",
    )
    assert staleness(
        BASE_META, tmp_path, runner=raising_runner(FileNotFoundError("git"))
    ) == ("unknown", "git unavailable")
    assert staleness(BASE_META, tmp_path, runner=raising_runner(OSError("boom"))) == (
        "unknown",
        "git unavailable",
    )


def test_staleness_stale_when_tracked_files_changed(tmp_path: Path):
    runner = make_runner(0, "tools/x.py\n\npersonal/z.md\nsomeone/else.py\n")

    status, reason = staleness(
        BASE_META, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert status == "stale"
    assert reason == (
        "2 tracked file(s) changed since 2026-01-01: personal/z.md, tools/x.py"
    )
    assert runner.calls == [
        (
            [
                "git",
                "log",
                "--since=2026-01-01",
                "--name-only",
                "--pretty=format:",
            ],
            str(tmp_path),
        )
    ]


def test_staleness_fresh_when_nothing_tracked_changed(tmp_path: Path):
    runner = make_runner(0, "someone/else.py\nanother/file.md\n")

    assert (
        staleness(BASE_META, tmp_path, runner=runner, today=datetime.date(2026, 6, 1))
    ) == ("fresh", "")


def test_staleness_last_verified_at_is_the_git_bound(tmp_path: Path):
    """The optional ``last_verified_at`` instant replaces the date as ``--since``."""
    runner = make_runner(0, "someone/else.py\n")
    meta = dict(
        BASE_META,
        last_verified="2026-12-27",
        last_verified_at="2026-12-27T17:25:49+01:00",
    )

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 12, 28)
    )

    assert (status, reason) == ("fresh", "")
    assert runner.calls == [
        (
            [
                "git",
                "log",
                "--since=2026-12-27T17:25:49+01:00",
                "--name-only",
                "--pretty=format:",
            ],
            str(tmp_path),
        )
    ]


def test_staleness_same_day_instant_is_fresh_until_a_later_commit(tmp_path: Path):
    """The recurrence: an 09:00 re-verify against an 08:00 commit is FRESH."""
    meta = dict(
        BASE_META,
        last_verified="2026-12-27",
        last_verified_at="2026-12-27T09:00:00+01:00",
    )

    quiet = make_runner(0, "")
    assert (
        staleness(meta, tmp_path, runner=quiet, today=datetime.date(2026, 12, 27))
    ) == ("fresh", "")
    assert quiet.calls[0][0] == [
        "git",
        "log",
        "--since=2026-12-27T09:00:00+01:00",
        "--name-only",
        "--pretty=format:",
    ]

    noisy = make_runner(0, "tools/x.py\n")
    status, reason = staleness(
        meta, tmp_path, runner=noisy, today=datetime.date(2026, 12, 27)
    )
    assert status == "stale"
    assert reason == (
        "1 tracked file(s) changed since 2026-12-27T09:00:00+01:00: tools/x.py"
    )


def test_staleness_last_verified_at_tolerates_zulu_and_naive(tmp_path: Path):
    zulu = make_runner(0, "")
    meta = dict(
        BASE_META,
        last_verified="2026-12-27",
        last_verified_at="2026-12-27T09:00:00Z",
    )
    assert (
        staleness(meta, tmp_path, runner=zulu, today=datetime.date(2026, 12, 27))
    ) == ("fresh", "")
    assert zulu.calls[0][0][2] == "--since=2026-12-27T09:00:00+00:00"

    naive = make_runner(0, "")
    meta = dict(
        BASE_META,
        last_verified="2026-12-27",
        last_verified_at="2026-12-27T09:00:00",
    )
    assert (
        staleness(meta, tmp_path, runner=naive, today=datetime.date(2026, 12, 27))
    ) == ("fresh", "")
    assert naive.calls[0][0][2] == "--since=2026-12-27T09:00:00"


def test_staleness_unknown_when_last_verified_at_is_unparseable(tmp_path: Path):
    runner = make_runner(0, "")
    meta = dict(BASE_META, last_verified_at="late yesterday afternoon")

    assert staleness(meta, tmp_path, runner=runner) == (
        "unknown",
        "unparseable last_verified_at: late yesterday afternoon",
    )
    assert runner.calls == []


def test_staleness_defaults_to_today_and_accepts_never_expiry(tmp_path: Path):
    runner = make_runner(0, "")
    meta = dict(BASE_META, expires_when="never")

    assert staleness(meta, tmp_path, runner=runner) == ("fresh", "")


def test_staleness_rev_measures_the_same_claims_at_that_revision(tmp_path: Path):
    """``rev`` only adds the revision to the git argv; ``rev=None`` is unchanged."""
    at_head = make_runner(0, "")
    assert staleness(
        BASE_META, tmp_path, runner=at_head, today=datetime.date(2026, 6, 1),
        rev=None,
    ) == ("fresh", "")
    assert at_head.calls == [
        (
            ["git", "log", "--since=2026-01-01", "--name-only", "--pretty=format:"],
            str(tmp_path),
        )
    ]

    at_base = make_runner(0, "")
    assert staleness(
        BASE_META, tmp_path, runner=at_base, today=datetime.date(2026, 6, 1),
        rev="abc1234",
    ) == ("fresh", "")
    assert at_base.calls == [
        (
            [
                "git",
                "log",
                "--since=2026-01-01",
                "abc1234",
                "--name-only",
                "--pretty=format:",
            ],
            str(tmp_path),
        )
    ]


# ---------------------------------------------------------------------------
# 5b. verified_blobs: content-addressed verification
# ---------------------------------------------------------------------------

SHA_OLD = "a" * 40
SHA_NEW = "b" * 40
SHA_ABBREV = "c3d4e5f6"


def rev_parse_runner(shas: dict[str, str], log_output: str = ""):
    """Fake git: ``rev-parse <spec>:<path>`` is answered from ``shas``."""
    calls: list[tuple[list[str], str]] = []

    def runner(args, cwd):
        calls.append((list(args), cwd))
        if list(args)[:2] == ["git", "rev-parse"]:
            sha = shas.get(args[2])
            if sha is None:
                return 1, ""
            return 0, sha + "\n"
        return 0, log_output

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    """Run real git in ``repo``; assert success and return stdout."""
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=kb-schema-test@example.com",
            "-c",
            "user.name=kb schema test",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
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


def _git_runner(args: list[str], cwd: str) -> tuple[int, str]:
    """A ``Runner`` backed by real git (the property test only)."""
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, check=False
    )
    return result.returncode, result.stdout


def test_verified_blobs_round_trip_and_priority_order():
    meta = {
        "title": "Status",
        "verified_against": ["tools/x.py"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
        "owner": "housekeeping",
        "tier": "2",
    }

    rendered = render_front_matter(meta)
    keys = [
        line.split(":", 1)[0]
        for line in rendered.splitlines()
        if line.strip() and line.strip() != "---"
    ]
    assert keys[:4] == ["tier", "title", "owner", "verified_against"]
    assert keys[4] == "verified_blobs"

    back, _body = parse_front_matter(rendered + "body\n")
    assert back == meta

    block = (
        "---\nverified_blobs:\n"
        f"  - tools/x.py={SHA_OLD}\n"
        f"  - docs/y.md={SHA_NEW}\n"
        "---\n"
    )
    parsed, _body = parse_front_matter(block)
    assert parsed["verified_blobs"] == [
        f"tools/x.py={SHA_OLD}",
        f"docs/y.md={SHA_NEW}",
    ]


def test_staleness_matching_blob_is_fresh_though_git_log_says_changed(
    tmp_path: Path,
):
    """The squash-merge case: the date bound says STALE, the blob says FRESH."""
    runner = rev_parse_runner(
        {"HEAD:tools/x.py": SHA_OLD}, log_output="tools/x.py\n"
    )
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "docs/y.md"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert (status, reason) == ("fresh", "")
    rev_parses = [
        call for call in runner.calls if call[0][:2] == ["git", "rev-parse"]
    ]
    assert rev_parses == [
        (["git", "rev-parse", "HEAD:tools/x.py"], str(tmp_path))
    ]


def test_staleness_blob_covered_doc_never_runs_git_log(tmp_path: Path):
    runner = rev_parse_runner(
        {"HEAD:tools/x.py": SHA_OLD, "HEAD:docs/y.md": SHA_OLD},
        log_output="tools/x.py\n",  # WOULD be stale if git log were consulted
    )
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "docs/y.md"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}", f"docs/y.md={SHA_OLD}"],
    }

    assert (
        staleness(meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1))
    ) == ("fresh", "")
    assert runner.calls == [
        (["git", "rev-parse", "HEAD:docs/y.md"], str(tmp_path)),
        (["git", "rev-parse", "HEAD:tools/x.py"], str(tmp_path)),
    ]


def test_staleness_blob_mismatch_is_stale(tmp_path: Path):
    runner = rev_parse_runner({"HEAD:tools/x.py": SHA_NEW})
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    assert staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    ) == (
        "stale",
        "blob changed: tools/x.py "
        "(recorded aaaaaaaaaaaa, current bbbbbbbbbbbb)",
    )


def test_staleness_unresolvable_blob_is_stale_at_head_and_at_rev(tmp_path: Path):
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/gone.py"],
        "verified_blobs": [f"tools/gone.py={SHA_OLD}"],
    }

    at_head = rev_parse_runner({})
    assert staleness(
        meta, tmp_path, runner=at_head, today=datetime.date(2026, 6, 1)
    ) == ("stale", "watched path missing at HEAD: tools/gone.py")

    at_base = rev_parse_runner({})
    assert staleness(
        meta,
        tmp_path,
        runner=at_base,
        today=datetime.date(2026, 6, 1),
        rev="base1",
    ) == ("stale", "watched path missing at base1: tools/gone.py")
    assert at_base.calls == [
        (["git", "rev-parse", "base1:tools/gone.py"], str(tmp_path))
    ]


def test_staleness_mixed_doc_keeps_the_date_path_for_unblobbed_paths(
    tmp_path: Path,
):
    runner = rev_parse_runner(
        {"HEAD:tools/x.py": SHA_OLD},
        log_output="tools/x.py\npersonal/z.md\n",
    )
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "personal/z.md"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert status == "stale"
    assert reason == "1 tracked file(s) changed since 2026-01-01: personal/z.md"
    assert runner.calls[1] == (
        [
            "git",
            "log",
            "--since=2026-01-01",
            "--name-only",
            "--pretty=format:",
        ],
        str(tmp_path),
    )


def test_staleness_reports_blob_and_date_reasons_together(tmp_path: Path):
    runner = rev_parse_runner(
        {"HEAD:tools/x.py": SHA_NEW}, log_output="personal/z.md\n"
    )
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "personal/z.md"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    assert staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    ) == (
        "stale",
        "blob changed: tools/x.py (recorded aaaaaaaaaaaa, current "
        "bbbbbbbbbbbb); 1 tracked file(s) changed since 2026-01-01: "
        "personal/z.md",
    )


def test_staleness_without_verified_blobs_keeps_todays_argv_and_reason(
    tmp_path: Path,
):
    runner = make_runner(0, "tools/x.py\n")
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py", "docs/y.md"],
    }

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert status == "stale"
    assert reason == "1 tracked file(s) changed since 2026-01-01: tools/x.py"
    assert runner.calls == [
        (
            [
                "git",
                "log",
                "--since=2026-01-01",
                "--name-only",
                "--pretty=format:",
            ],
            str(tmp_path),
        )
    ]


@pytest.mark.parametrize(
    "value",
    [
        "tools/x.py",
        "=a1b2c3d",
        "tools/x.py=abc",
        f"tools/x.py={'a' * 41}",
        f"tools/x.py={SHA_OLD}",
        ["tools/x.py"],
        [7],
        7,
        {"a": SHA_OLD},
    ],
)
def test_malformed_verified_blobs_is_unknown_and_invalid(tmp_path: Path, value):
    """A malformed entry is visible to BOTH the gate and ``validate``."""
    runner = make_runner(0, "tools/x.py\n")
    meta = dict(BASE_META, verified_blobs=value)

    status, reason = staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    )

    assert status == "unknown"
    assert reason.startswith("invalid verified_blobs: ")
    assert runner.calls == []
    assert any(
        error.startswith("invalid verified_blobs: ") for error in validate(meta)
    )


def test_validate_refuses_a_bare_string_verified_blobs():
    errors = validate({"verified_blobs": f"tools/x.py={SHA_OLD}"})

    assert errors == [
        "invalid verified_blobs: must be a list of strings, not a bare string"
    ]
    assert "bare string" in errors[0]
    assert "verified_blobs" in errors[0]


def test_validate_accepts_good_and_absent_verified_blobs():
    assert validate({"verified_blobs": [f"tools/x.py={SHA_OLD}"]}) == []
    assert validate({"verified_blobs": []}) == []
    assert validate({}) == []


def test_parse_verified_blobs_splits_on_the_last_equals_and_trims():
    blobs, errors = parse_verified_blobs(
        {
            "verified_blobs": [
                f"tools/odd=name.py={SHA_OLD}",
                f"  docs/y.md  =  {SHA_ABBREV}  ",
            ]
        }
    )

    assert errors == []
    assert blobs == {"tools/odd=name.py": SHA_OLD, "docs/y.md": SHA_ABBREV}


def test_staleness_blob_sha_compare_is_case_insensitive(tmp_path: Path):
    runner = rev_parse_runner({"HEAD:tools/x.py": SHA_OLD})
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py"],
        "verified_blobs": [f"tools/x.py={SHA_OLD.upper()}"],
    }

    assert staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    ) == ("fresh", "")


def test_staleness_excludes_a_self_reference_and_reports_it(tmp_path: Path):
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["project/LOG.md", "tools/x.py"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    status, reason = staleness(
        meta,
        tmp_path,
        runner=rev_parse_runner({"HEAD:tools/x.py": SHA_NEW}),
        today=datetime.date(2026, 6, 1),
        self_path="project/LOG.md",
    )

    assert status == "stale"
    assert reason == (
        "blob changed: tools/x.py (recorded aaaaaaaaaaaa, current "
        "bbbbbbbbbbbb); ignored self-reference: project/LOG.md"
    )


def test_staleness_self_reference_only_is_fresh_and_never_runs_git(
    tmp_path: Path,
):
    runner = make_runner(1, "")  # would be "git unavailable" if it ran
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["project/LOG.md"],
        "verified_blobs": [f"project/LOG.md={SHA_OLD}"],
    }

    assert staleness(
        meta,
        tmp_path,
        runner=runner,
        today=datetime.date(2026, 6, 1),
        self_path="project/LOG.md",
    ) == ("fresh", "ignored self-reference: project/LOG.md")
    assert runner.calls == []


def test_staleness_self_path_not_watched_changes_nothing(tmp_path: Path):
    runner = make_runner(0, "")
    meta = {
        "last_verified": "2026-01-01",
        "verified_against": ["tools/x.py"],
    }

    assert staleness(
        meta,
        tmp_path,
        runner=runner,
        today=datetime.date(2026, 6, 1),
        self_path="project/OTHER.md",
    ) == ("fresh", "")
    assert runner.calls == [
        (
            [
                "git",
                "log",
                "--since=2026-01-01",
                "--name-only",
                "--pretty=format:",
            ],
            str(tmp_path),
        )
    ]


def test_staleness_unparseable_last_verified_at_is_unknown_even_with_blobs(
    tmp_path: Path,
):
    runner = rev_parse_runner({"HEAD:tools/x.py": SHA_OLD})
    meta = {
        "last_verified": "2026-01-01",
        "last_verified_at": "late yesterday afternoon",
        "verified_against": ["tools/x.py"],
        "verified_blobs": [f"tools/x.py={SHA_OLD}"],
    }

    assert staleness(
        meta, tmp_path, runner=runner, today=datetime.date(2026, 6, 1)
    ) == (
        "unknown",
        "unparseable last_verified_at: late yesterday afternoon",
    )
    assert runner.calls == []


def test_blob_sha_returns_the_lowercased_sha_or_none(tmp_path: Path):
    runner = rev_parse_runner({"HEAD:tools/x.py": SHA_OLD.upper()})

    assert blob_sha(tmp_path, "tools/x.py", runner=runner) == SHA_OLD
    assert runner.calls == [
        (["git", "rev-parse", "HEAD:tools/x.py"], str(tmp_path))
    ]

    at_base = rev_parse_runner({"base1:tools/x.py": SHA_NEW})
    assert (
        blob_sha(tmp_path, "tools/x.py", rev="base1", runner=at_base) == SHA_NEW
    )
    assert at_base.calls == [
        (["git", "rev-parse", "base1:tools/x.py"], str(tmp_path))
    ]

    assert blob_sha(tmp_path, "tools/x.py", runner=rev_parse_runner({})) is None
    assert (
        blob_sha(
            tmp_path,
            "tools/x.py",
            runner=raising_runner(FileNotFoundError("git")),
        )
        is None
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_verified_blobs_are_stable_across_a_squash_merge(tmp_path: Path):
    """The recurrence: a squash merge re-stamps the DATE, not the blob."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _write(repo, "tools/x.py", "v1\n")
    _git(repo, "add", "-A")
    sha = _git(repo, "hash-object", "tools/x.py").strip()
    meta = {
        "last_verified": "2020-01-01",
        "verified_against": ["tools/x.py"],
        "verified_blobs": [f"tools/x.py={sha}"],
    }
    _write(repo, "kb/doc.md", render_front_matter(meta) + "body\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "land the re-verification")
    first = _git(repo, "rev-parse", "HEAD").strip()

    assert staleness(meta, repo, runner=_git_runner) == ("fresh", "")

    squash = {
        "GIT_AUTHOR_DATE": "2030-01-01T00:00:00 +0000",
        "GIT_COMMITTER_DATE": "2030-01-01T00:00:00 +0000",
    }
    _git(repo, "commit", "-q", "--amend", "--no-edit", env=squash)
    second = _git(repo, "rev-parse", "HEAD").strip()

    assert second != first
    assert staleness(meta, repo, runner=_git_runner) == ("fresh", "")

    dated_only = {
        "last_verified": "2020-01-01",
        "verified_against": ["tools/x.py"],
    }
    assert staleness(dated_only, repo, runner=_git_runner)[0] == "stale"

    _write(repo, "tools/x.py", "v2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change the watched file")
    status, reason = staleness(meta, repo, runner=_git_runner)
    assert status == "stale"
    assert reason.startswith("blob changed: tools/x.py (recorded ")


def test_default_runner_propagates_missing_binary(tmp_path: Path):
    with pytest.raises(OSError):
        default_runner(["__kb_schema_no_such_binary__"], str(tmp_path))


# ---------------------------------------------------------------------------
# 6. badge
# ---------------------------------------------------------------------------


def test_badge_full_shape():
    assert (
        badge({"tier": 2, "owner": "housekeeping"}, "fresh")
        == "[tier 2 | fresh | owner: housekeeping]"
    )


def test_badge_includes_reason():
    reason = "2 tracked file(s) changed since 2026-01-01: tools/x.py"
    assert (
        badge({"tier": "2", "owner": "housekeeping"}, "stale", reason)
        == f"[tier 2 | stale: {reason} | owner: housekeeping]"
    )


def test_badge_omits_absent_segments_and_never_raises():
    assert badge({}, "unknown") == "[unknown]"
    assert badge({"tier": None, "owner": ""}, "fresh", "") == "[fresh]"
    assert badge(None, "fresh") == "[fresh]"  # type: ignore[arg-type]


def test_badge_is_ascii_and_single_line():
    line = badge({"owner": "caf\u00e9 \u2014 team"}, "stale", "a\nb")
    assert "\n" not in line
    line.encode("ascii")  # must not raise
    assert line.startswith("[") and line.endswith("]")
