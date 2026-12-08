"""Tests for the friction ledger (``tools/kb_schema.py``) and its opt-in report.

The ledger exists so an agent can say "this got in my way" without that sentence
becoming a build failure. Every rule below was chosen because the naive
alternative is worse:

* a record is five keys and ``count`` defaults to 1, so a hand-written line is
  still usable and one row never silently means zero events;
* identical normalized descriptions merge, case-distinct ones do not: the same
  whitespace-heavy sentence is one problem, ``No grep`` and ``no grep`` are not;
* the report is OPT-IN and never moves the exit code - friction events are
  expected observations, not KB defects, and a gate that reddens when an agent
  is honest gets deleted;
* an unknown ``error_type`` is a warning, not an error, so the taxonomy can grow;
* a blank line is not malformed, a garbage line is counted and skipped, and a
  missing ledger is an empty section - never a crash, never exit 2;
* the run is read-only: the ledger's bytes are identical afterwards.

Hermetic: ``tmp_path`` only, no network, no git, no writes to the real KB. The
modules are loaded straight from their files, so ``tools/__init__.py`` is not
dragged into the schema helper tests.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "tools" / "kb_schema.py"
SCRIPT_PATH = REPO_ROOT / "scripts" / "kb_audit.py"


def _load(name: str, path: Path):
    """Import a module by path (neither file lives in an importable package)."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


kb = _load("kb_schema_under_test", SCHEMA_PATH)
AUDIT = _load("kb_audit_under_test", SCRIPT_PATH)


# --- helpers --------------------------------------------------------------


def _ledger(kb_root: Path, records: list[dict]) -> Path:
    """Write one ledger file of JSON objects, one per line."""
    target = kb_root / kb.FRICTION_FILENAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return target


def _line(description: str, error_type: str = "other", seat: str | None = None,
          ts: str = "", count: int = 1) -> dict:
    record = {"ts": ts, "error_type": error_type, "description": description, "count": count}
    if seat is not None:
        record["seat"] = seat
    return record


def _section(text: str, header: str = "== friction") -> list[str]:
    """The lines of one ``== ... ==`` section, header excluded."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header))
    body: list[str] = []
    for line in lines[start + 1:]:
        if not line.strip() or line.startswith("=="):
            break
        body.append(line)
    return body


def _items(section: list[str]) -> list[str]:
    """The per-entry lines of a section (not the count line, not a notice)."""
    return [line for line in section if line.startswith("  ") and not line.startswith("  ...")
            and not line.startswith("  warning:")]


# --- (a) round trip -------------------------------------------------------


def test_make_record_round_trips_with_the_five_keys():
    made = kb.make_friction_record("  grep   tool  missing  ", "tool_gap", seat="w1")

    assert set(made) == {"ts", "seat", "error_type", "description", "count"}
    assert made["description"] == "grep tool missing"
    assert made["error_type"] == "tool_gap"
    assert made["seat"] == "w1"
    assert made["count"] == 1
    assert made["ts"].endswith("Z") and len(made["ts"]) == 20, made["ts"]

    assert kb.parse_friction_line(json.dumps(made)) == made
    assert kb.parse_friction_line("") is None
    assert kb.parse_friction_line("   ") is None


def test_record_defaults_are_usable_and_count_never_drops_below_one():
    sparse = kb.parse_friction_line(json.dumps({"description": "x"}))
    assert sparse == {"ts": "", "seat": "unattributed", "error_type": "other",
                      "description": "x", "count": 1}

    clamped = kb.parse_friction_line(json.dumps({"description": "x", "count": 0}))
    assert clamped["count"] == 1
    assert kb.parse_friction_line(json.dumps({"count": "nope"}))["count"] == 1
    assert kb.parse_friction_line(json.dumps({"count": 4}))["count"] == 4


# --- (b) aggregation ------------------------------------------------------


def test_aggregation_merges_identical_but_keeps_case_distinct():
    records = [
        _line("No  grep  tool", "tool_gap", seat="a", ts="2024-01-01T00:00:00Z", count=2),
        _line("no grep tool", "tool_gap", seat="b", ts="2024-02-01T00:00:00Z", count=1),
        _line("No grep tool", "tool_gap", seat="a", ts="2024-03-01T00:00:00Z", count=3),
    ]

    entries = kb.aggregate_friction(records)

    assert [entry["description"] for entry in entries] == ["No grep tool", "no grep tool"]
    assert [entry["count"] for entry in entries] == [5, 1]
    assert entries[0]["last_seen"] == "2024-03-01T00:00:00Z"
    assert entries[0]["seats"] == ["a"]
    assert entries[1]["seats"] == ["b"]
    assert set(entries[0]) == {"error_type", "description", "count", "last_seen", "seats"}


def test_aggregation_orders_by_count_then_last_seen_then_type_then_description():
    records = [
        _line("later", "b_type", ts="2024-05-01T00:00:00Z", count=3),
        _line("earlier", "a_type", ts="2024-01-01T00:00:00Z", count=3),
        _line("rare", "a_type", ts="2025-01-01T00:00:00Z", count=1),
    ]

    entries = kb.aggregate_friction(records)

    assert [(e["count"], e["last_seen"], e["error_type"], e["description"]) for e in entries] == [
        (3, "2024-05-01T00:00:00Z", "b_type", "later"),
        (3, "2024-01-01T00:00:00Z", "a_type", "earlier"),
        (1, "2025-01-01T00:00:00Z", "a_type", "rare"),
    ]


# --- (c) the text section -------------------------------------------------


def test_friction_text_shows_at_most_five_entries_worst_first(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    records = [_line(f"pain {index}", "tool_gap", seat="w1", ts="2024-01-01T00:00:00Z",
                     count=count)
               for index, count in enumerate([9, 8, 7, 6, 5, 4, 3])]
    _ledger(kb_root, records)

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction"]) == 0
    out = capsys.readouterr().out

    items = _items(_section(out))
    assert len(items) == 5, items
    assert "pain 0" in items[0] and "pain 4" in items[4]
    assert "pain 5" not in out and "pain 6" not in out

    counts = [int(line.split()[0].rstrip("x")) for line in items]
    assert counts == [9, 8, 7, 6, 5]
    assert "  ... first 5 shown" in _section(out)

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--friction-top", "2"]) == 0
    assert len(_items(_section(capsys.readouterr().out))) == 2


def test_friction_text_is_absent_unless_asked_for(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _ledger(kb_root, [_line("pain", "tool_gap")])

    assert AUDIT.main(["--kb-root", str(kb_root)]) == 0

    assert "== friction" not in capsys.readouterr().out


# --- (d) the JSON shape ---------------------------------------------------


def test_json_mode_carries_the_schema_report_verbatim(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _ledger(kb_root, [_line("silent pass", "silent_failure", seat="w2",
                            ts="2024-04-01T00:00:00Z")])

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["kb_root"] == kb_root.as_posix()
    assert set(payload["friction"]) == {"entries", "count", "total_events", "malformed_lines",
                                        "unknown_error_types", "truncated"}
    assert payload["friction"] == kb.friction_report(kb_root)
    assert set(payload["friction"]["entries"][0]) == {"error_type", "description", "count",
                                                      "last_seen", "seats"}

    assert AUDIT.main(["--kb-root", str(kb_root), "--json"]) == 0
    assert "friction" not in json.loads(capsys.readouterr().out)


# --- (e) an unknown error type -------------------------------------------


def test_unknown_error_type_is_tolerated_never_a_failure(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _ledger(kb_root, [_line("it was a banana", "banana")])

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--strict"]) == 0
    out = capsys.readouterr().out
    assert "banana" in out
    assert any(line.strip() == "warning: unknown error_type(s): banana"
               for line in _section(out)), _section(out)

    report = kb.friction_report(kb_root)
    assert report["unknown_error_types"] == ["banana"]
    assert report["entries"][0]["error_type"] == "banana"


# --- (f) a malformed line ------------------------------------------------


def test_garbage_line_is_counted_and_skipped_without_raising(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    ledger = _ledger(kb_root, [_line("slow read", "timeout")])
    ledger.write_text(ledger.read_text(encoding="utf-8")
                      + "\n   \nnot json at all\n[1, 2, 3]\n", encoding="utf-8")

    records, malformed = kb.read_friction(kb_root)
    assert len(records) == 1
    assert malformed == 2  # the garbage line and the JSON array; blank lines are not malformed

    report = kb.friction_report(kb_root)
    assert report["malformed_lines"] == 2
    assert report["total_events"] == 1

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction"]) == 0
    out = capsys.readouterr().out
    assert any(line.strip() == "warning: 2 malformed line(s) skipped"
               for line in _section(out)), _section(out)


# --- (g) read-only -------------------------------------------------------


def test_the_report_never_writes_the_ledger(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    ledger = _ledger(kb_root, [_line("a", "doc_rot", seat="w1"), _line("b", "timeout")])
    before = ledger.read_bytes()

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction"]) == 0
    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--json"]) == 0

    capsys.readouterr()
    assert ledger.read_bytes() == before
    assert [p.name for p in kb_root.iterdir()] == [kb.FRICTION_FILENAME]


# --- (h) a missing ledger ------------------------------------------------


def test_missing_ledger_is_an_empty_section_not_an_error(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction"]) == 0
    section = _section(capsys.readouterr().out)
    assert section == ["count: 0"]

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--strict", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["friction"] == {"entries": [], "count": 0, "total_events": 0,
                                   "malformed_lines": 0, "unknown_error_types": [],
                                   "truncated": False}

    assert kb.read_friction(kb_root) == ([], 0)
    assert kb.friction_report(tmp_path / "nowhere")["count"] == 0



# ===========================================================================
# TOOL MODE: ``KnowledgeBaseTool(mode="report_friction")``
# ===========================================================================
# The writer half of the ledger. Everything above exercises the schema/report
# reading the ledger; the tests below drive the tool itself (imported the normal
# way, exactly as tests/test_knowledge_base_tool.py does) and check that the
# writer and the reader agree on the same five-key line.
#
# Hermetic: ``tmp_path`` only. The tool's workspace KB root under ``tmp_path`` is
# ``<tmp_path>/.thoughtmachine/knowledge`` (see tests/test_knowledge_base_tool.py),
# never the real one.

from tools.knowledge_base import KnowledgeBaseTool  # noqa: E402


def _ws_kb_root(tmp_path: Path) -> Path:
    return tmp_path / ".thoughtmachine" / "knowledge"


def _report(tmp_path: Path, **kwargs) -> str:
    """Build and execute a workspace-scope KnowledgeBaseTool."""
    params = {
        "workspace_path": str(tmp_path),
        "effective_permissions": {"filesystem": "write"},
        "scope": "workspace",
    }
    params.update(kwargs)
    return KnowledgeBaseTool(**params).execute()


# --- (i) one call writes one parseable line -------------------------------


def test_report_friction_appends_one_parseable_line(tmp_path):
    kb_root = _ws_kb_root(tmp_path)

    result = _report(tmp_path, mode="report_friction", friction="  no   ripgrep in the sandbox ")

    assert "✅" in result
    ledger = kb.friction_path(kb_root)
    assert ledger.is_file()
    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1

    record = kb.parse_friction_line(lines[0])
    assert record is not None
    assert record["description"] == "no ripgrep in the sandbox"  # normalized
    assert record["count"] == 1
    assert record["seat"] == "unattributed"  # omitted seat never invented
    assert record["error_type"] == "other"  # omitted error_type
    assert record["ts"]  # stamped by the tool, not by the caller
    assert record["ts"] in result  # the success message shows that same ts


# --- (ii) append-only: the earlier bytes are never rewritten ---------------


def test_report_friction_is_append_only(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)

    _report(tmp_path, mode="report_friction", friction="first friction",
            error_type="tool_gap")
    after_first = ledger.read_bytes()

    _report(tmp_path, mode="report_friction", friction="second friction",
            error_type="permission")

    after_second = ledger.read_bytes()
    # Prefix-bytes comparison, not a line count: nothing above was rewritten.
    assert after_second.startswith(after_first)
    assert after_second != after_first
    lines = after_second.decode("utf-8").splitlines()
    assert len(lines) == 2
    assert kb.parse_friction_line(lines[0])["description"] == "first friction"
    assert kb.parse_friction_line(lines[1])["description"] == "second friction"


# --- (iii) the write mode is permission-bearing ---------------------------


def test_report_friction_requires_filesystem_write():
    assert KnowledgeBaseTool.get_required_categories({"mode": "report_friction"}) == [
        "filesystem:write"
    ]


# --- (iv) an unknown error_type is recorded, not rejected -----------------


def test_report_friction_records_unknown_error_type_verbatim(tmp_path):
    kb_root = _ws_kb_root(tmp_path)

    result = _report(tmp_path, mode="report_friction", friction="banana trouble",
                     error_type="banana")

    assert "✅" in result and "banana" in result
    report = kb.friction_report(kb_root)
    assert report["count"] == 1
    assert "banana" in report["unknown_error_types"]
    assert report["entries"][0]["error_type"] == "banana"


# --- (v) a missing description writes nothing ----------------------------


def test_report_friction_without_description_writes_nothing(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)

    missing = _report(tmp_path, mode="report_friction")
    empty = _report(tmp_path, mode="report_friction", friction="   \n  ")

    for result in (missing, empty):
        assert result.startswith("Error:")
        assert "friction" in result
        assert not result.startswith("✅")
    assert not ledger.exists(), "a rejected call must not create the ledger"


# --- (vi) round trip: the tool's row is what the report aggregates --------


def test_report_friction_round_trips_through_friction_report(tmp_path):
    kb_root = _ws_kb_root(tmp_path)

    _report(tmp_path, mode="report_friction", friction="cannot pin a date",
            error_type="tool_gap", seat="worker-3")
    _report(tmp_path, mode="report_friction", friction="cannot pin a date",
            error_type="tool_gap", seat="worker-3")

    records, malformed = kb.read_friction(kb_root)
    assert malformed == 0
    assert len(records) == 2

    report = kb.friction_report(kb_root)
    assert report["count"] == 1  # one distinct (type, description) group
    assert report["total_events"] == 2  # two rows written by the tool
    assert report["unknown_error_types"] == []
    entry = report["entries"][0]
    assert entry["error_type"] == "tool_gap"
    assert entry["description"] == "cannot pin a date"
    assert entry["count"] == 2
    assert entry["seats"] == ["worker-3"]


# ===========================================================================
# (j) RETRACTION: withdrawing a claim without rewriting a byte
# ===========================================================================
# A retraction is a SECOND record shape appended to the same ledger, so the
# refuted lines stay on disk exactly as they were written. It names the id the
# report prints beside a GROUP (``friction_group_id``) - derived on READ from
# ``(error_type, description)`` and never stored - so a ledger written before
# retraction existed needs no migration, no rewrite and no second read.
#
# A refuted group leaves the active ranking (a withdrawn claim is not evidence)
# but is never hidden (the claim and the reason it was withdrawn stay visible),
# and a retraction naming no known id is a warning like any other - the ledger
# records observations, so nothing here can reach the exit code.


def test_make_friction_retraction_refuses_a_blank_target_or_reason():
    for target, reason in (("", "the reason"), ("   ", "the reason"),
                           ("abc123def456", ""), ("abc123def456", "  ")):
        with pytest.raises(ValueError):
            kb.make_friction_retraction(target, reason)

    made = kb.make_friction_retraction("  abc123def456 ", "  it was a  false  alarm ", seat="w1")
    assert set(made) == {"type", "target", "reason", "seat", "ts"}
    assert made["type"] == kb.FRICTION_RETRACTION_TYPE == "retraction"
    assert made["target"] == "abc123def456"
    assert made["reason"] == "it was a false alarm"
    assert made["seat"] == "w1"
    assert made["ts"]  # stamped when the caller omits it, like an event record


def test_retraction_line_round_trips_through_the_ledger(tmp_path):
    kb_root = tmp_path / "kb"
    target = kb.friction_group_id("tool_gap", "no ripgrep")
    _ledger(kb_root, [
        _line("no ripgrep", "tool_gap", seat="w1", ts="2024-01-01T00:00:00Z"),
        kb.make_friction_retraction(target, "it was the wrong binary", seat="w2",
                                    ts="2024-01-02T00:00:00Z"),
    ])

    records, malformed = kb.read_friction(kb_root)
    assert malformed == 0 and len(records) == 2
    assert not kb.is_friction_retraction(records[0])
    assert kb.is_friction_retraction(records[1])
    assert records[1] == {"type": "retraction", "target": target,
                          "reason": "it was the wrong binary", "seat": "w2",
                          "ts": "2024-01-02T00:00:00Z"}
    # An event line is still exactly what it always was: a retraction is an
    # ADDITION to the format, never a change to the five-key event.
    assert set(records[0]) == {"ts", "seat", "error_type", "description", "count"}


def test_a_refuted_group_leaves_the_active_ranking_but_is_not_hidden(tmp_path):
    kb_root = tmp_path / "kb"
    refuted_id = kb.friction_group_id("timeout", "ten minute wait")
    _ledger(kb_root, [
        _line("ten minute wait", "timeout", seat="w1", ts="2024-03-01T00:00:00Z", count=9),
        _line("no ripgrep", "tool_gap", seat="w2", ts="2024-02-01T00:00:00Z", count=4),
        kb.make_friction_retraction(refuted_id, "the wait was a rerun, not friction", seat="w1",
                                    ts="2024-04-01T00:00:00Z"),
    ])

    records, _malformed = kb.read_friction(kb_root)
    assert [e["description"] for e in kb.aggregate_friction(records)] == ["no ripgrep"]

    report = kb.friction_report(kb_root)
    assert [e["description"] for e in report["entries"]] == ["no ripgrep"]
    assert report["count"] == 1
    assert report["total_events"] == 4  # the refuted group is not counted

    assert [e["description"] for e in report["refuted"]] == ["ten minute wait"]
    refuted = report["refuted"][0]
    assert set(refuted) == {"error_type", "description", "count", "last_seen", "seats",
                            "reason", "retracted_by", "retracted_at"}
    assert refuted["count"] == 9
    assert refuted["error_type"] == "timeout"
    assert refuted["reason"] == "the wait was a rerun, not friction"
    assert refuted["retracted_by"] == "w1"
    assert refuted["retracted_at"] == "2024-04-01T00:00:00Z"

    refuted_entries, unknown = kb.friction_retractions(records)
    assert [e["description"] for e in refuted_entries] == ["ten minute wait"]
    assert unknown == []
    assert "unknown_retractions" not in report  # nothing unknown, nothing said


def test_the_text_report_shows_the_ids_and_the_refuted_section(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    refuted_id = kb.friction_group_id("timeout", "ten minute wait")
    _ledger(kb_root, [
        _line("ten minute wait", "timeout", seat="w1", ts="2024-03-01T00:00:00Z", count=9),
        _line("no ripgrep", "tool_gap", seat="w2", ts="2024-02-01T00:00:00Z", count=4),
        kb.make_friction_retraction(refuted_id, "the wait was a rerun, not friction", seat="w1",
                                    ts="2024-04-01T00:00:00Z"),
    ])

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--strict"]) == 0
    out = capsys.readouterr().out

    active = _items(_section(out))
    assert not any("ten minute wait" in line for line in active), active
    # The id is printed beside every group: it is the only handle a retraction
    # can name, and it exists only because the reader derives it.
    assert any(kb.friction_group_id("tool_gap", "no ripgrep") in line for line in active), active

    refuted_section = _section(out, "== friction refuted")
    assert refuted_section[0] == "count: 1"
    refuted_items = _items(refuted_section)
    assert len(refuted_items) == 1
    line = refuted_items[0]
    assert "9x timeout - ten minute wait" in line
    assert refuted_id in line
    assert "retracted by w1 at 2024-04-01T00:00:00Z: the wait was a rerun, not friction" in line


def test_a_retraction_naming_no_known_id_only_warns(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    _ledger(kb_root, [
        _line("slow read", "timeout", ts="2024-01-01T00:00:00Z"),
        kb.make_friction_retraction("ffffffffffff", "wrong id, nothing to withdraw"),
    ])

    records, malformed = kb.read_friction(kb_root)
    assert malformed == 0 and len(records) == 2  # it parses; it is not garbage

    report = kb.friction_report(kb_root)
    assert report["count"] == 1  # the event is untouched
    assert "refuted" not in report
    assert report["unknown_retractions"] == ["ffffffffffff"]

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--strict"]) == 0
    out = capsys.readouterr().out
    assert any("retraction(s) name no known id: ffffffffffff" in line
               for line in _section(out)), _section(out)
    assert "== friction refuted" not in out


def test_retracting_one_group_twice_is_harmless_and_counted_once(tmp_path):
    kb_root = tmp_path / "kb"
    target = kb.friction_group_id("doc_rot", "stale doc")
    _ledger(kb_root, [
        _line("stale doc", "doc_rot", seat="w1", ts="2024-01-01T00:00:00Z", count=2),
        kb.make_friction_retraction(target, "first reason", seat="w1", ts="2024-01-02T00:00:00Z"),
        kb.make_friction_retraction(target, "second reason, same group", seat="w2",
                                    ts="2024-01-03T00:00:00Z"),
    ])

    report = kb.friction_report(kb_root)
    assert report["count"] == 0 and report["total_events"] == 0
    assert len(report["refuted"]) == 1
    # The first withdrawal stands: a repeat says nothing new, so it never
    # overwrites the reason the reader has already been given.
    assert report["refuted"][0]["reason"] == "first reason"
    assert report["refuted"][0]["retracted_by"] == "w1"
    assert "unknown_retractions" not in report


def test_an_explicit_record_id_addresses_its_group(tmp_path):
    kb_root = tmp_path / "kb"
    row = _line("no ripgrep", "tool_gap", seat="w1", ts="2024-01-01T00:00:00Z")
    row["id"] = "my-own-handle"  # a hand-written id: honoured, never invented
    _ledger(kb_root, [row, kb.make_friction_retraction("my-own-handle", "withdrawn by its own id")])

    assert kb.parse_friction_line(json.dumps(row))["id"] == "my-own-handle"

    report = kb.friction_report(kb_root)
    assert report["count"] == 0
    assert [e["description"] for e in report["refuted"]] == ["no ripgrep"]
    assert report["refuted"][0]["reason"] == "withdrawn by its own id"
    assert "unknown_retractions" not in report


def test_old_id_less_records_and_a_retraction_aggregate_in_any_order(tmp_path, capsys):
    kb_root = tmp_path / "kb"
    target = kb.friction_group_id("tool_gap", "no ripgrep")
    old = [  # written before retraction existed: five keys, no id, no "type"
        _line("no ripgrep", "tool_gap", seat="w1", ts="2024-01-01T00:00:00Z"),
        _line("no ripgrep", "tool_gap", seat="w2", ts="2024-02-01T00:00:00Z", count=2),
        _line("stale doc", "doc_rot"),
    ]
    retraction = kb.make_friction_retraction(target, "not friction, my own bug")
    ledger = _ledger(kb_root, old + [retraction])

    report = kb.friction_report(kb_root)
    assert [e["description"] for e in report["entries"]] == ["stale doc"]
    assert report["refuted"][0]["count"] == 3  # both old id-less rows, summed
    assert report["refuted"][0]["seats"] == ["w1", "w2"]
    assert report["malformed_lines"] == 0

    # Same records, retraction first: the answer does not depend on line order.
    _ledger(kb_root, [retraction] + old)
    assert kb.friction_report(kb_root) == report
    written = ledger.read_bytes()

    assert AUDIT.main(["--kb-root", str(kb_root), "--friction", "--json"]) == 0
    capsys.readouterr()
    assert ledger.read_bytes() == written  # read-only, retraction or not


def test_retractions_never_move_the_exit_code(tmp_path, capsys):
    plain = tmp_path / "plain"
    refuted = tmp_path / "refuted"
    _ledger(plain, [_line("slow read", "timeout", ts="2024-01-01T00:00:00Z")])
    target = kb.friction_group_id("timeout", "slow read")
    _ledger(refuted, [
        _line("slow read", "timeout", ts="2024-01-01T00:00:00Z"),
        kb.make_friction_retraction(target, "not friction at all"),
        kb.make_friction_retraction("000000000000", "and a stray one"),
    ])

    for flags in (["--friction"], ["--friction", "--strict"],
                  ["--friction", "--strict", "--json"]):
        with_ledger = AUDIT.main(["--kb-root", str(plain), *flags])
        capsys.readouterr()
        with_refutations = AUDIT.main(["--kb-root", str(refuted), *flags])
        capsys.readouterr()
        assert with_refutations == with_ledger, flags

    assert AUDIT.main(["--kb-root", str(refuted), "--friction", "--strict"]) == 0
    capsys.readouterr()



# ===========================================================================
# (k) TOOL MODE: ``KnowledgeBaseTool(mode="retract_friction")``
# ===========================================================================
# The writer half of retraction. ``report_friction`` writes the claim; this mode
# writes the withdrawal, into the same append-only ledger, so the claim and the
# reason it was withdrawn are both still on disk afterwards. The tool refuses a
# blank target or a blank reason before it opens the file: a withdrawal that
# names nothing, or explains nothing, is evidence of nothing.


def test_retract_friction_appends_one_parseable_retraction(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)
    _report(tmp_path, mode="report_friction", friction="no ripgrep", error_type="tool_gap")
    target = kb.friction_group_id("tool_gap", "no ripgrep")

    result = _report(tmp_path, mode="retract_friction", target=f"  {target} ",
                     reason="  it was the  wrong  binary ", seat="worker-7")

    assert "\u2705" in result
    assert target in result
    assert "it was the wrong binary" in result  # normalized, as the ledger stores it

    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    record = kb.parse_friction_line(lines[1])
    assert kb.is_friction_retraction(record)
    assert set(record) == {"type", "target", "reason", "seat", "ts"}
    assert record["type"] == kb.FRICTION_RETRACTION_TYPE
    assert record["target"] == target
    assert record["reason"] == "it was the wrong binary"
    assert record["seat"] == "worker-7"
    assert record["ts"] and record["ts"] in result


def test_retract_friction_without_a_seat_is_unattributed(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)
    _report(tmp_path, mode="report_friction", friction="slow read", error_type="timeout")

    _report(tmp_path, mode="retract_friction",
            target=kb.friction_group_id("timeout", "slow read"), reason="my own rerun")

    record = kb.parse_friction_line(ledger.read_text(encoding="utf-8").splitlines()[-1])
    assert record["seat"] == "unattributed"  # same default report_friction uses


def test_retract_friction_drops_the_group_but_keeps_it_visible(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    for _ in range(2):
        _report(tmp_path, mode="report_friction", friction="cannot pin a date",
                error_type="tool_gap", seat="w1")
    _report(tmp_path, mode="report_friction", friction="stale doc", error_type="doc_rot")
    target = kb.friction_group_id("tool_gap", "cannot pin a date")

    result = _report(tmp_path, mode="retract_friction", target=target,
                     reason="it was my own bug", seat="w2")

    report = kb.friction_report(kb_root)
    assert [e["description"] for e in report["entries"]] == ["stale doc"]
    assert report["count"] == 1
    assert report["total_events"] == 1
    assert [e["description"] for e in report["refuted"]] == ["cannot pin a date"]
    refuted = report["refuted"][0]
    assert refuted["count"] == 2  # both events, summed
    assert refuted["reason"] == "it was my own bug"
    assert refuted["retracted_by"] == "w2"
    # The tool says what it did, counted from disk after the append.
    assert "**Active:** 1 group(s), 1 event(s)" in result
    assert "refuted: 1 group(s)" in result


def test_retract_friction_without_target_or_reason_writes_nothing(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)
    _report(tmp_path, mode="report_friction", friction="no ripgrep", error_type="tool_gap")
    before = ledger.read_bytes()
    target = kb.friction_group_id("tool_gap", "no ripgrep")

    refusals = [
        (_report(tmp_path, mode="retract_friction", reason="because"), "target"),
        (_report(tmp_path, mode="retract_friction", target="   \n ", reason="because"), "target"),
        (_report(tmp_path, mode="retract_friction", target=target), "reason"),
        (_report(tmp_path, mode="retract_friction", target=target, reason="  \t "), "reason"),
    ]

    for result, param in refusals:
        assert result.startswith("Error:"), result
        assert f"`{param}`" in result, result
        assert not result.startswith("\u2705")
    assert ledger.read_bytes() == before, "a refused retraction must not touch the ledger"


def test_a_refused_retraction_does_not_create_the_ledger(tmp_path):
    ledger = kb.friction_path(_ws_kb_root(tmp_path))

    assert _report(tmp_path, mode="retract_friction").startswith("Error:")
    assert not ledger.exists()


def test_retract_friction_with_an_unknown_target_still_appends(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)
    _report(tmp_path, mode="report_friction", friction="no ripgrep", error_type="tool_gap")

    result = _report(tmp_path, mode="retract_friction", target="ffffffffffff",
                     reason="wrong id, nothing to withdraw")

    assert "\u2705" in result  # recorded, not rejected: the ledger records what happened
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2
    report = kb.friction_report(kb_root)
    assert report["count"] == 1  # the event is untouched
    assert "refuted" not in report
    assert report["unknown_retractions"] == ["ffffffffffff"]


def test_retract_friction_is_append_only(tmp_path):
    kb_root = _ws_kb_root(tmp_path)
    ledger = kb.friction_path(kb_root)
    _report(tmp_path, mode="report_friction", friction="slow read", error_type="timeout")
    events = ledger.read_bytes()
    target = kb.friction_group_id("timeout", "slow read")

    _report(tmp_path, mode="retract_friction", target=target, reason="not friction")
    after_first = ledger.read_bytes()
    assert after_first.startswith(events), "no event byte may be rewritten"

    _report(tmp_path, mode="retract_friction", target="000000000000", reason="a stray one")
    after_second = ledger.read_bytes()
    assert after_second.startswith(after_first)
    assert len(after_second.decode("utf-8").splitlines()) == 3

    report = kb.friction_report(kb_root)
    assert report["count"] == 0
    assert report["refuted"][0]["reason"] == "not friction"  # the first withdrawal stands
    assert report["unknown_retractions"] == ["000000000000"]


def test_retract_friction_requires_filesystem_write():
    assert KnowledgeBaseTool.get_required_categories({"mode": "retract_friction"}) == [
        "filesystem:write"
    ]

