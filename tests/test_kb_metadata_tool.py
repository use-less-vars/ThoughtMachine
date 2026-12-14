"""Front-matter integration tests for :class:`tools.knowledge_base.KnowledgeBaseTool`.

Every read mode that renders a document must prefix it with the one-line
``kb_schema`` badge, every write mode must preserve (or birth) the front
matter, and a document whose front matter is invalid must be refused rather
than silently extended.

The fixtures are deliberately local (no cross-test imports) and every one of
them makes a *legacy* claim-free document or a claim-free front matter, so
``kb_schema.staleness`` answers ``unknown`` without shelling out to git: these
tests are hermetic and fast.
"""

from pathlib import Path

from tools import kb_schema
from tools.knowledge_base import KnowledgeBaseTool

DOMAIN = "test_notes"
REL_PATH = "personal/test_notes.md"

#: Body of a claim-free document (no front matter).
LEGACY = "# Notes\n\n## Alpha\n\nalpha body\n"

#: The same body, born with a valid tier-1 front matter block.
VALID_FM = "---\ntier: 1\nowner: jo\n---\n" + LEGACY

#: Same body, front matter carrying an out-of-range tier (9 is not 0..3).
INVALID_FM = "---\ntier: 9\nowner: jo\n---\n" + LEGACY


def _kb_root(tmp_path: Path) -> Path:
    return tmp_path / ".thoughtmachine" / "knowledge"


def _write(tmp_path: Path, content: str, rel_path: str = REL_PATH) -> Path:
    path = _kb_root(tmp_path) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _run(tmp_path: Path, **kwargs) -> str:
    """Build and execute a workspace-scope KnowledgeBaseTool."""
    params = {
        "workspace_path": str(tmp_path),
        "effective_permissions": {"filesystem": "write"},
        "domain": DOMAIN,
        "scope": "workspace",
    }
    params.update(kwargs)
    return KnowledgeBaseTool(**params).execute()


# ---------------------------------------------------------------------------
# read mode: badge preamble for front-matter docs, byte-identical for legacy.
# ---------------------------------------------------------------------------


def test_read_legacy_doc_is_byte_identical(tmp_path):
    _write(tmp_path, LEGACY)

    result = _run(tmp_path, mode="read")

    assert result == f"## Domain: test_notes\n\n{LEGACY}"
    assert "[tier" not in result


def test_read_front_matter_doc_gets_badge_preamble(tmp_path):
    _write(tmp_path, VALID_FM)

    result = _run(tmp_path, mode="read")

    assert result.startswith("## Domain: test_notes\n\n[tier 1")
    # The badge replaces the front matter: the block itself is never echoed.
    assert "tier:" not in result
    assert "---" not in result
    assert result.endswith(LEGACY)


def test_read_invalid_front_matter_warns_but_still_reads_body(tmp_path):
    _write(tmp_path, INVALID_FM)

    result = _run(tmp_path, mode="read")

    assert "> WARNING: invalid front matter - " in result
    assert "## Alpha" in result
    assert "alpha body" in result


# ---------------------------------------------------------------------------
# append mode: refuse to extend an invalid doc, hint on a legacy one.
# ---------------------------------------------------------------------------


def test_append_refuses_invalid_front_matter_without_touching_file(tmp_path):
    path = _write(tmp_path, INVALID_FM)
    before = path.read_bytes()

    result = _run(tmp_path, mode="append", entry="new entry text")

    assert "refusing to append" in result
    assert "before appending" in result
    assert path.read_bytes() == before, "a refused append must not write"


def test_append_legacy_doc_returns_write_only_hint(tmp_path):
    path = _write(tmp_path, LEGACY)

    result = _run(tmp_path, mode="append", entry="[MEASURED] new entry text")

    assert "(hint: personal/test_notes.md has no front matter;" in result
    assert "(hint:" not in path.read_text(encoding="utf-8")
    assert "[MEASURED] new entry text" in path.read_text(encoding="utf-8")


def test_append_front_matter_doc_gets_no_hint(tmp_path):
    _write(tmp_path, VALID_FM)

    result = _run(tmp_path, mode="append", entry="[MEASURED] new entry text")

    assert "(hint:" not in result
    assert "Entry appended" in result


# ---------------------------------------------------------------------------
# create_domain: new docs are born with front matter.
# ---------------------------------------------------------------------------


def test_create_domain_births_front_matter(tmp_path):
    _run(tmp_path, mode="create_domain", domain="new_doc", category="project")

    text = (_kb_root(tmp_path) / "project" / "new_doc.md").read_text(encoding="utf-8")
    meta, body = kb_schema.parse_front_matter(text)

    assert text.startswith("---\n")
    assert str(meta["tier"]) == "2"
    assert meta["title"] == "New Doc"
    assert kb_schema.validate(meta) == []
    assert body.startswith("# New Doc")


# ---------------------------------------------------------------------------
# update mode: the front matter is re-rendered on top of the new body.
# ---------------------------------------------------------------------------


def test_update_preserves_front_matter(tmp_path):
    path = _write(tmp_path, VALID_FM)

    result = _run(
        tmp_path, mode="update", section="Alpha", new_content="[MEASURED] new body"
    )

    assert "✅" in result
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\ntier: 1\n")
    assert "## Alpha\n[MEASURED] new body\n" in text
    assert "alpha body" not in text
    meta, body = kb_schema.parse_front_matter(text)
    assert str(meta["tier"]) == "1"
    assert body == "# Notes\n\n## Alpha\n[MEASURED] new body\n"


# ---------------------------------------------------------------------------
# health mode: counts front matter, tiers and problems.
# ---------------------------------------------------------------------------


def test_health_reports_counts(tmp_path):
    _write(tmp_path, VALID_FM)
    _write(tmp_path, LEGACY, rel_path="personal/other_notes.md")

    result = _run(tmp_path, mode="health")

    assert "Files: 2 found" in result
    assert "1 with front matter" in result
    assert "t1=1" in result
    assert "Problems:" in result
    assert "invalid tier" not in result


def test_health_never_calls_an_unmeasured_staleness_verdict_healthy(tmp_path):
    """An 'unknown' staleness verdict is a problem, not a clean bill of health.

    Both fixtures are claim-free, so ``kb_schema.staleness`` answers ``unknown``
    without shelling out to git: the assertion holds whether or not this machine
    has git, and it says nothing about the live KB's contents.
    """
    _write(tmp_path, VALID_FM)
    _write(tmp_path, LEGACY, rel_path="personal/other_notes.md")

    lines = _run(tmp_path, mode="health").splitlines()
    staleness_at = next((i for i, line in enumerate(lines) if line.startswith("Staleness:")), None)
    problems_at = next((i for i, line in enumerate(lines) if line.startswith("Problems:")), None)

    assert staleness_at is not None and problems_at is not None, lines
    # The one thing that is measured here is that NOTHING was measured ...
    assert "unknown=2" in lines[staleness_at], lines[staleness_at]
    # ... so Problems: may not answer "none" to it.
    problems = [line.strip() for line in lines[problems_at + 1:staleness_at]]
    assert problems and problems != ["none"], lines[problems_at:staleness_at + 1]


def test_health_reports_non_key_links_by_class(tmp_path):
    """A link that is not a KB key is never called a defect on its own.

    Three different situations, three lines: a target that exists nowhere is
    the only `Broken:` one, a file the view excludes is named concretely, and
    a target outside the KB root is listed last as not a defect.
    """
    _write(
        tmp_path,
        "# Notes\n\n"
        "[gone](missing/nowhere.md)\n"
        "[handoff](HANDOFF.md)\n"
        "[outside](../../../docs/OUTSIDE.md)\n",
    )
    # Real, inside the KB root, but dropped by the view (SKIP_FILES).
    _write(tmp_path, "# Handoff\n", rel_path="personal/HANDOFF.md")
    # Real, but outside the KB root entirely.
    outside = _kb_root(tmp_path).parents[1] / "docs" / "OUTSIDE.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("# Outside\n", encoding="utf-8")

    result = _run(tmp_path, mode="health")

    assert "dangling" not in result
    assert "Broken: 1" in result
    assert "  - personal/test_notes -> missing/nowhere.md" in result
    assert "Excluded by view: 1" in result
    assert "(personal/HANDOFF.md)" in result
    assert "External (not a defect): 1" in result
    assert "  - personal/test_notes -> ../../../docs/OUTSIDE.md" in result
    # Broken first and loud, external last and explicitly not a defect.
    assert (
        result.index("Broken:")
        < result.index("Excluded by view:")
        < result.index("External (not a defect):")
    )


# ---------------------------------------------------------------------------
# list mode: the badge appears in the opt-in tree view only.
# ---------------------------------------------------------------------------


def test_list_tree_shows_badge_flat_list_does_not(tmp_path):
    _write(tmp_path, VALID_FM)

    flat = _run(tmp_path, mode="list")
    tree = _run(tmp_path, mode="list", tree=True)

    assert "  test_notes.md  [" not in flat
    assert "  test_notes.md  [tier 1" in tree


# ---------------------------------------------------------------------------
# summary mode: the badge rides on the title line, front matter is excluded.
# ---------------------------------------------------------------------------


def test_summary_badge_on_title_line(tmp_path):
    _write(tmp_path, VALID_FM)

    result = _run(tmp_path, mode="summary")

    assert result.splitlines()[0].startswith("📐 **test_notes** (")
    assert "[tier 1" in result
    assert "tier:" not in result
