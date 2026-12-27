"""Tests for ``KnowledgeBaseTool(mode="verify")`` -- the front-matter re-stamp.

``verify`` rewrites ONLY the front matter of ONE workspace domain file:
``last_verified`` becomes today and ``verified_against`` becomes the artefact
paths the caller says the content was just checked against. Everything the
mode refuses, it refuses BEFORE a byte is written, and the two entry-refusal
classes are kept apart because they name different defects:

* a value that is not a path at all (a glob, a ref, whitespace, a trailing
  ``/``) is refused as a NON-PATH; reporting a glob as "missing" would name
  the wrong defect;
* a value that IS a path but is not on disk is refused as missing.

Hermetic: ``tmp_path`` only, no git, no network, no real KB.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

import agent.knowledge.global_kb as global_kb
import tools.knowledge_base as kb_mod
from tools.knowledge_base import KnowledgeBaseTool

DOMAIN = "test_notes"
REL_PATH = "personal/test_notes.md"

#: A tier-2 doc with a stale stamp and an old artefact list.
FRONT_MATTER = (
    "---\n"
    "tier: 2\n"
    "title: Notes\n"
    "owner: jo\n"
    "last_verified: 2024-01-01\n"
    "verified_against: [tools/old_tool.py]\n"
    "expires_when: never\n"
    "---\n"
)

#: Deliberately awkward: opens with a blank line, has a line with trailing
#: spaces, and does NOT end in a newline. ``parse_front_matter`` rebuilds the
#: body from its lines, so re-rendering over that body would quietly eat the
#: leading blank line -- the splice is what keeps this body byte-identical.
BODY = "\n# Notes\n\nalpha body with trailing spaces   \n\nbeta, no final newline"

ARTEFACT = "tools/knowledge_base.py"


def _kb_root(tmp_path: Path) -> Path:
    return tmp_path / ".thoughtmachine" / "knowledge"


def _write(tmp_path: Path, content: str, rel_path: str = REL_PATH) -> Path:
    path = _kb_root(tmp_path) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _artefact(tmp_path: Path, rel_path: str = ARTEFACT) -> Path:
    """Create an artefact file the stamp can legitimately name."""
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# artefact\n", encoding="utf-8")
    return path


def _tool(tmp_path: Path, **kwargs) -> KnowledgeBaseTool:
    params = {
        "workspace_path": str(tmp_path),
        "effective_permissions": {"filesystem": "write"},
        "scope": "workspace",
        "mode": "verify",
        "domain": DOMAIN,
    }
    params.update(kwargs)
    return KnowledgeBaseTool(**params)


def _run(tmp_path: Path, **kwargs) -> str:
    return _tool(tmp_path, **kwargs).execute()


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@pytest.fixture(autouse=True)
def _no_real_blob_probe(monkeypatch):
    """No git here: by default every entry's blob sha is unresolvable.

    A test that cares about the recorded hash re-patches ``blob_sha`` itself.
    """
    monkeypatch.setattr(kb_mod.kb_schema, "blob_sha", lambda *a, **k: None)


# ---------------------------------------------------------------------------
# the happy path: front matter rewritten, body untouched.
# ---------------------------------------------------------------------------


def test_verify_restamps_front_matter_and_leaves_the_body_byte_identical(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("✅"), result
    after = path.read_text(encoding="utf-8")
    # The body is spliced back from the raw text, so the blank line it opens
    # with, the trailing spaces and the missing final newline all survive.
    assert after.endswith("---\n" + BODY), after
    assert "alpha body with trailing spaces   \n" in after
    assert not after.endswith("\n")

    meta, _body = kb_mod.kb_schema.parse_front_matter(after)
    assert meta["last_verified"] == _today()
    assert meta["verified_against"] == [ARTEFACT]
    # Every other key survives the rewrite.
    assert meta["owner"] == "jo"
    assert meta["expires_when"] == "never"
    assert meta["title"] == "Notes"
    assert meta["tier"] == "2"
    assert "last_verified: 2024-01-01" not in after
    assert "tools/old_tool.py" not in after


def test_verify_receipt_names_old_and_new_stamp_and_the_entry_count(tmp_path):
    _artefact(tmp_path)
    _artefact(tmp_path, "tests/test_kb_verify_verb.py")
    _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT, "tests/test_kb_verify_verb.py"])

    assert f"last_verified: 2024-01-01 -> {_today()}" in result, result
    assert "verified_against: 2 entries written" in result, result
    assert "Entries existence-checked: 2" in result, result
    assert REL_PATH in result, result


def test_verify_accepts_an_untagged_mode_without_an_evidence_class(tmp_path):
    """The evidence gate is for appended CLAIMS; a stamp is not a claim."""
    _artefact(tmp_path)
    _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert "KB evidence gate" not in result, result
    assert result.startswith("✅"), result


# ---------------------------------------------------------------------------
# the two entry-refusal classes, and the empty list.
# ---------------------------------------------------------------------------


def test_verify_refuses_a_glob_entry_as_a_non_path(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["tools/*.py"])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "glob" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_a_ref_entry_as_a_non_path(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["dev@66c94a95"])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "dev@66c94a95" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_a_path_that_is_not_on_disk(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["tools/deleted_tool.py"])

    assert result.startswith("Error:"), result
    assert "does not exist on disk" in result, result
    assert "tools/deleted_tool.py" in result, result
    assert path.read_bytes() == before


def test_verify_refuses_a_comma_entry_the_list_format_cannot_round_trip(tmp_path):
    """`kb_schema._render_scalar` quotes it and `_parse_scalar` splits on ','."""
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["tools/a,b.py"])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "comma or a quote" in result, result
    assert "cannot round-trip" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_a_quote_entry_as_a_non_path(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=['tools/a"b.py'])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "comma or a quote" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_an_absolute_path_entry(tmp_path):
    """`ws_root / "/etc/passwd"` == `/etc/passwd` -- it would escape the root."""
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["/etc/passwd"])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "absolute path, not workspace-relative" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_a_parent_segment_entry(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=["../outside.py"])

    assert result.startswith("Error:"), result
    assert "is not a path" in result, result
    assert "'..' segment" in result, result
    assert "does not exist on disk" not in result, result
    assert path.read_bytes() == before


def test_verify_refuses_an_empty_verified_against(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    for kwargs in ({"verified_against": []}, {"verified_against": None}, {}):
        result = _run(tmp_path, **kwargs)
        assert result.startswith("Error:"), result
        assert "verified_against" in result, result
        assert "is empty" in result, result
        assert "✅" not in result
    assert path.read_bytes() == before


def test_verify_refuses_a_file_with_no_front_matter(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, "# Notes\n\nno front matter here\n")
    before = path.read_bytes()

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("Error:"), result
    assert "no front matter to rewrite" in result, result
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# scope and target refusals.
# ---------------------------------------------------------------------------


def test_verify_refuses_an_unknown_domain(tmp_path):
    _artefact(tmp_path)
    _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, domain="no_such_domain", verified_against=[ARTEFACT])

    assert result.startswith("Error:") or result.startswith("Unknown domain"), result
    assert "Unknown domain" in result, result
    assert "no_such_domain" in result, result


def test_verify_refuses_when_the_domain_file_does_not_exist(tmp_path):
    """``roadmap`` is a built-in name whose file is simply absent here.

    Driven at the handler: ``execute()`` materialises the workspace KB skeleton
    (which creates every built-in domain file) before dispatch, so this refusal
    is only reachable on the handler path.
    """
    _artefact(tmp_path)
    tool = _tool(tmp_path, domain="roadmap", verified_against=[ARTEFACT])

    result = tool._mode_verify(_kb_root(tmp_path))

    assert result.startswith("Error:"), result
    assert "project/roadmap.md" in result, result
    assert "does not exist; nothing to verify" in result, result
    assert not (_kb_root(tmp_path) / "project" / "roadmap.md").exists()


def test_verify_refuses_a_missing_domain_argument(tmp_path):
    _artefact(tmp_path)
    _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, domain=None, verified_against=[ARTEFACT])

    assert result.startswith("Error:"), result
    assert "`domain` parameter is required for verify mode" in result, result


def test_verify_is_refused_for_global_scope(tmp_path, monkeypatch):
    """The global KB is read-only for agents: verify writes nothing there."""
    gdir = tmp_path / "global"
    (gdir / "user").mkdir(parents=True, exist_ok=True)
    gpath = gdir / "user" / f"{DOMAIN}.md"
    gpath.write_text(FRONT_MATTER + BODY, encoding="utf-8")
    monkeypatch.setattr(global_kb, "GLOBAL_KB_DIR", gdir)
    monkeypatch.setattr(global_kb, "SYSTEM_DIR", gdir / "system")
    monkeypatch.setattr(global_kb, "USER_DIR", gdir / "user")
    before = gpath.read_bytes()
    _artefact(tmp_path)

    result = _run(tmp_path, scope="global", verified_against=[ARTEFACT])

    assert "✅" not in result, result
    assert "last_verified" not in result, result
    assert "verify" in result, result
    assert gpath.read_bytes() == before


# ---------------------------------------------------------------------------
# the write grain: verify is permission-bearing.
# ---------------------------------------------------------------------------


def test_verify_requires_filesystem_write():
    assert KnowledgeBaseTool.get_required_categories({"mode": "verify"}) == [
        "filesystem:write"
    ]


def test_verify_refused_when_filesystem_read(tmp_path):
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)
    before = path.read_bytes()

    result = _run(
        tmp_path,
        verified_against=[ARTEFACT],
        effective_permissions={"filesystem": "read"},
    )

    assert "filesystem:write" in result, result
    assert "✅" not in result, result
    assert path.read_bytes() == before


# ---------------------------------------------------------------------------
# the Literal / permission-table parity (mirrors test_kb_mode_permissions.py).
# ---------------------------------------------------------------------------


def test_verify_is_in_the_mode_permission_table():
    assert kb_mod._MODE_PERMISSION_CATEGORIES["verify"] == ["filesystem:write"]


def test_verify_is_a_declared_mode():
    assert "verify" in kb_mod._declared_kb_modes()


def test_permission_table_still_matches_the_mode_literal():
    declared = set(kb_mod._declared_kb_modes())
    assert declared <= set(kb_mod._MODE_PERMISSION_CATEGORIES)
    assert set(kb_mod._MODE_PERMISSION_CATEGORIES) <= declared


# ---------------------------------------------------------------------------
# verified_blobs: content hashes recorded beside the date stamp.
# ---------------------------------------------------------------------------

#: A front matter that already records a blob for the OLD artefact list, so a
#: verify has something stale to prune/repair.
STALE_BLOBS_FRONT_MATTER = FRONT_MATTER.replace(
    "verified_against: [tools/old_tool.py]\n",
    "verified_against: [tools/old_tool.py]\n"
    f"verified_blobs: [tools/old_tool.py={'c' * 40}]\n",
)


def test_verify_stamps_verified_blobs_for_each_entry(tmp_path, monkeypatch):
    """Each entry that resolves gets ``<path>=<blob sha>`` in ``verified_blobs``."""
    sha = "a" * 40
    calls = []

    def _fake_blob_sha(repo_root, path, **kwargs):
        calls.append((repo_root, path))
        return sha

    monkeypatch.setattr(kb_mod.kb_schema, "blob_sha", _fake_blob_sha)
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("\u2705"), result
    assert "verified_blobs: 1 of 1 entry stamped" in result, result
    assert "not blob-stamped" not in result, result
    meta, _body = kb_mod.kb_schema.parse_front_matter(path.read_text(encoding="utf-8"))
    assert meta["verified_blobs"] == [f"{ARTEFACT}={sha}"]
    # Measured against the SAME workspace root the entry was checked under.
    assert len(calls) == 1, calls
    root, entry = calls[0]
    assert Path(root).resolve() == tmp_path.resolve()
    assert entry == ARTEFACT


def test_verify_drops_entries_it_cannot_hash_and_stays_date_covered(tmp_path):
    """An unresolvable sha is not an error: the entry is simply left out."""
    _artefact(tmp_path)
    path = _write(tmp_path, FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("\u2705"), result
    after = path.read_text(encoding="utf-8")
    meta, _body = kb_mod.kb_schema.parse_front_matter(after)
    assert "verified_blobs" not in meta
    assert "verified_blobs" not in after
    assert meta["last_verified"] == _today()
    assert meta["verified_against"] == [ARTEFACT]
    assert "verified_blobs: 0 of 1 entry stamped" in result, result
    assert f"- not blob-stamped (date-covered only): {ARTEFACT}" in result, result


def test_verify_prunes_verified_blobs_entries_no_longer_verified_against(
    tmp_path, monkeypatch
):
    """The list is rebuilt from ``verified_against``, so old paths fall out."""
    monkeypatch.setattr(kb_mod.kb_schema, "blob_sha", lambda *a, **k: "b" * 40)
    _artefact(tmp_path)
    path = _write(tmp_path, STALE_BLOBS_FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("\u2705"), result
    after = path.read_text(encoding="utf-8")
    meta, _body = kb_mod.kb_schema.parse_front_matter(after)
    assert meta["verified_blobs"] == [f"{ARTEFACT}={'b' * 40}"]
    assert "tools/old_tool.py" not in after


def test_verify_repairs_a_stale_recorded_blob_sha(tmp_path, monkeypatch):
    """A recorded sha that no longer matches the artefact is overwritten."""
    fresh = "d" * 40
    monkeypatch.setattr(kb_mod.kb_schema, "blob_sha", lambda *a, **k: fresh)
    _artefact(tmp_path)
    path = _write(tmp_path, STALE_BLOBS_FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("\u2705"), result
    after = path.read_text(encoding="utf-8")
    meta, _body = kb_mod.kb_schema.parse_front_matter(after)
    assert meta["verified_blobs"] == [f"{ARTEFACT}={fresh}"]
    assert "c" * 40 not in after


def test_verify_removes_verified_blobs_when_nothing_resolves(tmp_path):
    """No stale list survives: when nothing resolves the key is dropped."""
    _artefact(tmp_path)
    path = _write(tmp_path, STALE_BLOBS_FRONT_MATTER + BODY)

    result = _run(tmp_path, verified_against=[ARTEFACT])

    assert result.startswith("\u2705"), result
    after = path.read_text(encoding="utf-8")
    meta, _body = kb_mod.kb_schema.parse_front_matter(after)
    assert "verified_blobs" not in meta
    assert "verified_blobs" not in after
    assert "tools/old_tool.py" not in after
    assert "verified_blobs: 0 of 1 entry stamped" in result, result
