"""The KB evidence gate: an entry that names no evidence class is refused.

``mode=append``, ``mode=update`` and ``mode=create_domain`` must refuse an
incoming claim that does not say *how it was established*, and must refuse it
before a single byte reaches the disk. A refusal that still writes is worse than
no gate: the rumour is filed and the tool claims it stopped it.

``mode=report_friction`` and ``mode=archive`` are deliberately NOT gated -- a
friction-log line is not knowledge, and the archive moves entries that were
already accepted.

Hermetic: ``tmp_path`` only, no git, no real KB.
"""

from datetime import datetime, timedelta
from pathlib import Path

from tools.knowledge_base import KnowledgeBaseTool

DOMAIN = "test_notes"
REL_PATH = "personal/test_notes.md"

#: A claim-free document (no front matter) -- the legacy shape.
LEGACY = "# Notes\n\n## Alpha\n\nalpha body\n"

#: The same body, born with a valid tier-1 front matter block.
VALID_FM = "---\ntier: 1\nowner: jo\n---\n" + LEGACY

GATE = "KB evidence gate"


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


def _append(tmp_path: Path, entry: str) -> str:
    return _run(tmp_path, mode="append", entry=entry, summary="a claim")


# ---------------------------------------------------------------------------
# append: the happy path, and the refusal that writes nothing.
# ---------------------------------------------------------------------------


def test_append_with_evidence_class_succeeds(tmp_path):
    path = _write(tmp_path, VALID_FM)
    claim = "[MEASURED] p95 latency fell to 120ms after the index change"

    result = _append(tmp_path, claim)

    assert GATE not in result, result
    assert "✅" in result, result
    assert claim in path.read_text(encoding="utf-8")


def test_append_without_evidence_class_is_refused_and_writes_nothing(tmp_path):
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "the cache layer is fine now, trust me")

    assert GATE in result, result
    assert "nothing was written" in result, result
    assert "✅" not in result, result
    assert path.read_bytes() == before, "a refusal must leave the file byte-identical"


def test_append_with_bare_tag_is_refused(tmp_path):
    """``[INFERRED]`` with no claim after it classifies nothing."""
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "[INFERRED]")

    assert GATE in result, result
    assert "no claim after it" in result, result
    assert path.read_bytes() == before


def test_append_with_unknown_class_is_refused(tmp_path):
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "[GUESSED] the scheduler is the bottleneck")

    assert GATE in result, result
    assert "does not know the class" in result, result
    assert "GUESSED" in result
    # The refusal lists the classes that do exist, so the fix is in the message.
    for allowed in ("MEASURED", "INFERRED", "PLAN", "REFUTED", "UNVERIFIED"):
        assert allowed in result, f"{allowed} missing from {result}"
    assert path.read_bytes() == before


def test_append_with_lowercase_class_is_refused(tmp_path):
    """Classes are upper case; ``[measured]`` is not a class."""
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "[measured] p95 latency fell to 120ms")

    assert GATE in result, result
    assert "does not know the class" in result, result
    assert "measured" in result
    assert path.read_bytes() == before


def test_append_with_tag_mid_line_is_refused(tmp_path):
    """A class buried in a sentence classifies nothing."""
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "we already saw this [MEASURED] in the old log")

    assert GATE in result, result
    assert "begin a line" in result, result
    assert path.read_bytes() == before


def test_append_with_tag_in_backticks_is_refused(tmp_path):
    """Quoting the tag as documentation is not using it as a tag."""
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _append(tmp_path, "`[MEASURED]` p95 latency fell to 120ms")

    assert GATE in result, result
    assert "backticks" in result, result
    assert path.read_bytes() == before


def test_append_tagged_entry_to_legacy_document_succeeds(tmp_path):
    """A file with no front matter still accepts a classified entry."""
    path = _write(tmp_path, LEGACY)

    result = _append(tmp_path, "[REFUTED] the alpha section is stale")

    assert GATE not in result, result
    assert "[REFUTED] the alpha section is stale" in path.read_text(encoding="utf-8")


def test_append_accepts_a_tag_on_any_line_of_a_multi_line_entry(tmp_path):
    """The entry is text, not a header: the class may sit on any of its lines."""
    path = _write(tmp_path, VALID_FM)
    entry = "Some context.\n\n[PLAN] rerun the benchmark suite next week"

    result = _append(tmp_path, entry)

    assert GATE not in result, result
    assert "[PLAN] rerun the benchmark suite" in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# update: the replacement text is a claim too.
# ---------------------------------------------------------------------------


def test_update_without_evidence_class_is_refused_and_writes_nothing(tmp_path):
    path = _write(tmp_path, VALID_FM)
    before = path.read_bytes()

    result = _run(
        tmp_path, mode="update", section="Alpha", new_content="alpha body, rewritten"
    )

    assert GATE in result, result
    assert "nothing was written" in result, result
    assert path.read_bytes() == before


def test_update_with_evidence_class_succeeds(tmp_path):
    path = _write(tmp_path, VALID_FM)

    result = _run(
        tmp_path,
        mode="update",
        section="Alpha",
        new_content="[MEASURED] alpha body, verified by the rerun",
    )

    assert GATE not in result, result
    text = path.read_text(encoding="utf-8")
    assert "[MEASURED] alpha body, verified by the rerun" in text
    assert "alpha body\n" not in text, "the old section body must be replaced"


# ---------------------------------------------------------------------------
# create_domain: the caller's description is the only claim in a new domain.
# ---------------------------------------------------------------------------


def test_create_domain_with_untagged_description_is_refused(tmp_path):
    result = _run(
        tmp_path,
        mode="create_domain",
        domain="new_doc",
        category="project",
        description="Notes about how the cache behaves",
    )

    assert GATE in result, result
    assert not (_kb_root(tmp_path) / "project" / "new_doc.md").exists(), (
        "a refused create_domain must not leave a skeleton behind"
    )


def test_create_domain_with_tagged_description_succeeds(tmp_path):
    result = _run(
        tmp_path,
        mode="create_domain",
        domain="new_doc",
        category="project",
        description="[PLAN] notes about how the cache will behave",
    )

    assert GATE not in result, result
    path = _kb_root(tmp_path) / "project" / "new_doc.md"
    assert path.is_file()
    assert "[PLAN] notes about how the cache will behave" in path.read_text(
        encoding="utf-8"
    )


def test_create_domain_without_a_description_still_creates_a_skeleton(tmp_path):
    """No description means no claim -- a skeleton is not a statement."""
    result = _run(tmp_path, mode="create_domain", domain="new_doc", category="project")

    assert GATE not in result, result
    assert (_kb_root(tmp_path) / "project" / "new_doc.md").is_file()


# ---------------------------------------------------------------------------
# the modes that stay open.
# ---------------------------------------------------------------------------


def test_report_friction_accepts_untagged_text(tmp_path):
    """A friction-log line is not knowledge, so it names no class."""
    result = _run(
        tmp_path, mode="report_friction", friction="no ripgrep in the sandbox"
    )

    assert GATE not in result, result
    assert "✅" in result, result


def test_archive_accepts_untagged_entries(tmp_path):
    """Archive moves entries the gate already accepted; it does not re-judge."""
    body = "old body: bug/alpha-shape fixed"
    day = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d")
    path = _write(tmp_path, f"# Notes\n\nIntro.\n\n## {day} — ancient\n\n{body}\n")

    result = _run(tmp_path, mode="archive", domain=DOMAIN, older_than_days=30)

    assert GATE not in result, result
    assert "Entries archived: 1" in result, result
    assert body not in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# escape hatch + message distinctness.
# ---------------------------------------------------------------------------


def test_evidence_off_escape_hatch_allows_untagged_entries(tmp_path, monkeypatch):
    path = _write(tmp_path, VALID_FM)
    monkeypatch.setenv("TM_KB_EVIDENCE_OFF", "1")

    result = _append(tmp_path, "an untagged claim, filed under protest")

    assert GATE not in result, result
    assert "an untagged claim, filed under protest" in path.read_text(encoding="utf-8")


def test_the_four_refusals_say_four_different_things(tmp_path):
    """Each defect gets its own message: 'refused' alone does not teach the fix."""
    _write(tmp_path, VALID_FM)

    messages = [
        _append(tmp_path, "no class at all"),
        _append(tmp_path, "[INFERRED]"),
        _append(tmp_path, "[GUESSED] a made-up class"),
        _append(tmp_path, "a class mid-sentence [MEASURED] here"),
    ]

    for message in messages:
        assert GATE in message, message
        assert message.startswith("Error: refusing to append"), message
    assert len(set(messages)) == 4, messages
