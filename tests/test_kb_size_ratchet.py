"""Rules of the byte-size ratchet in tools/kb_size_ratchet.py, plus its CLI wiring.

The ratchet exists because the KB's most useful file grew until nobody could afford
to read it, and a flat threshold would fail on day one. So the baseline is a set of
FROZEN CEILINGS: the size each file has today, forbidden to grow. Every rule asserted
here was chosen because the naive alternative is worse in a specific way:

* growth past a ceiling is a FINDING - that is the whole point of a ratchet;
* a new file is free up to the admission limit and a FINDING above it, because a
  file must not be born huge without anyone looking;
* shrinking, a baselined file that is gone, and a small unbaselined file are only
  ADVISORIES: a ratchet that punished tidying would be abandoned, a successful split
  deletes the monolith, and today's tree is mostly unbaselined;
* re-recording may always tighten (adopt a new file, lower a shrunken ceiling) and
  may never loosen on its own: a raise needs the path named or the whole run forced;
* re-recording is idempotent byte for byte, because a baseline that churns on every
  run makes every diff untrustworthy;
* an absent baseline is UNINITIALISED, not an error: the check must not fail on a
  fresh checkout before anyone has recorded anything;
* a non-UTF-8 or unreadable file is a named warning, never a traceback.

Dependency-free beyond pytest itself: no docker, no network, no vault, no git.
Every test but the last works in ``tmp_path``; the last measures the REAL tree the
suite runs in, because a guard whose fixtures are all synthetic guards nothing.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # so ``tools`` imports without installing
    sys.path.insert(0, str(REPO_ROOT))

from scripts import git_read as GIT_READ  # noqa: E402 - path shim above runs first
from tools import kb_size_ratchet as RATCHET  # noqa: E402 - path shim above runs first

AUDIT_SCRIPT = REPO_ROOT / "scripts" / "kb_audit.py"


def _load_audit():
    """Import scripts/kb_audit.py by path (``scripts`` is not a package)."""
    spec = importlib.util.spec_from_file_location("kb_audit_for_ratchet_test", AUDIT_SCRIPT)
    assert spec is not None and spec.loader is not None, f"cannot load {AUDIT_SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --- helpers --------------------------------------------------------------


def _write(kb_root: Path, rel: str, text: str) -> Path:
    path = kb_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _body(size: int) -> str:
    return "x" * size


def _baseline(files: dict) -> dict:
    return {"version": 1, "recorded_at": "2026-01-01T00:00:00+00:00", "files": files}


def _pre_fix_dump(payload: dict) -> str:
    """The writer as it stood before unread keys were carried, frozen as the oracle.

    Kept verbatim so the next change to ``dump`` has to prove that a payload carrying
    no extra key still produces exactly this text, byte for byte.
    """
    ordered = {
        "version": int(payload.get("version", RATCHET.BASELINE_VERSION)),
        "recorded_at": payload.get("recorded_at"),
        "files": {str(rel): int(payload["files"][rel]) for rel in sorted(payload.get("files") or {})},
    }
    free = payload.get("free_bytes")
    if isinstance(free, int) and not isinstance(free, bool):
        ordered["free_bytes"] = free
    return json.dumps(ordered, indent=2, sort_keys=True) + "\n"


def _kinds(items) -> dict:
    return {item["path"]: item["kind"] for item in items}


# --- findings and advisories ----------------------------------------------


def test_growth_past_a_ceiling_is_a_finding_naming_delta_and_percent(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(160))
    result = RATCHET.evaluate(kb_root, _baseline({"personal/lessons.md": 100}))

    assert result["status"] == "measured"
    assert result["finding_count"] == 1
    finding = result["findings"][0]
    assert finding["kind"] == "grown"
    assert (finding["bytes"], finding["ceiling"], finding["delta"]) == (160, 100, 60)
    assert finding["percent"] == "60.0%"
    assert "personal/lessons.md" in finding["message"]
    assert "60 bytes" in finding["message"] and "+60.0%" in finding["message"]


def test_unchanged_file_passes_with_nothing_to_say(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/RULES.md", _body(100))
    result = RATCHET.evaluate(kb_root, _baseline({"project/RULES.md": 100}))

    assert result["finding_count"] == 0
    assert result["advisory_count"] == 0
    assert result["baseline_entries"] == 1


def test_shrink_is_only_an_advisory_suggesting_a_re_record(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(60))
    result = RATCHET.evaluate(kb_root, _baseline({"personal/lessons.md": 100}))

    assert result["finding_count"] == 0
    assert result["advisory_count"] == 1
    advisory = result["advisories"][0]
    assert advisory["kind"] == "shrunk"
    assert advisory["delta"] == 40
    assert "lowered by 40 bytes" in advisory["message"]
    assert "--ratchet-down personal/lessons.md" in advisory["message"]


def test_absent_baseline_is_uninitialised_not_an_error(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/anything.md", _body(900_000))

    missing, warnings = RATCHET.load_baseline(tmp_path / "not-there.json")
    assert missing is None
    assert warnings == []

    result = RATCHET.evaluate(kb_root, None)
    assert result["status"] == "uninitialised"
    # Nothing is frozen yet, so nothing may fail: the exit-code contribution is zero.
    assert result["finding_count"] == 0
    assert result["advisories"] == []
    assert result["measured"] == 1


def test_unbaselined_file_is_free_up_to_the_admission_limit(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/new.md", _body(500))
    result = RATCHET.evaluate(kb_root, _baseline({}), max_new=1000)

    assert result["finding_count"] == 0
    assert _kinds(result["advisories"]) == {"project/new.md": "unbaselined"}


def test_oversized_new_file_is_a_finding(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/new.md", _body(2000))
    result = RATCHET.evaluate(kb_root, _baseline({}), max_new=1000)

    assert result["finding_count"] == 1
    finding = result["findings"][0]
    assert finding["kind"] == "oversized-new"
    assert finding["delta"] == 1000
    assert "not in the baseline" in finding["message"]


def test_baseline_entry_with_no_file_is_an_advisory(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", _body(10))
    result = RATCHET.evaluate(kb_root, _baseline({"project/split-away.md": 999, "project/kept.md": 10}))

    assert result["finding_count"] == 0
    assert _kinds(result["advisories"]) == {"project/split-away.md": "absent"}


# --- recording ------------------------------------------------------------


def test_record_adds_and_lowers_but_refuses_to_raise(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/shrunk.md", _body(60))
    _write(kb_root, "personal/grown.md", _body(200))
    _write(kb_root, "project/added.md", _body(30))
    baseline = _baseline({"personal/shrunk.md": 100, "personal/grown.md": 50})

    outcome = RATCHET.record(kb_root, baseline)
    assert outcome["payload"]["files"] == {"project/added.md": 30, "personal/grown.md": 50,
                                           "personal/shrunk.md": 60}
    assert [item["path"] for item in outcome["added"]] == ["project/added.md"]
    assert [item["path"] for item in outcome["lowered"]] == ["personal/shrunk.md"]
    # The raise is refused, not applied, and it is reported rather than swallowed.
    assert [item["path"] for item in outcome["refused"]] == ["personal/grown.md"]
    assert outcome["refused"][0]["delta"] == 150
    assert outcome["raised"] == []

    forced = RATCHET.record(kb_root, baseline, force=True)
    assert forced["payload"]["files"]["personal/grown.md"] == 200
    assert [item["path"] for item in forced["raised"]] == ["personal/grown.md"]
    assert forced["refused"] == []


def test_record_bless_raises_exactly_the_named_entry(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/one.md", _body(200))
    _write(kb_root, "personal/two.md", _body(300))
    baseline = _baseline({"personal/one.md": 100, "personal/two.md": 100})

    outcome = RATCHET.record(kb_root, baseline, bless=("personal/one.md",))
    assert [item["path"] for item in outcome["raised"]] == ["personal/one.md"]
    assert [item["path"] for item in outcome["refused"]] == ["personal/two.md"]
    assert outcome["payload"]["files"] == {"personal/one.md": 200, "personal/two.md": 100}


def test_record_is_idempotent_byte_for_byte(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/b.md", "beta\n")
    _write(kb_root, "personal/a.md", "alpha\n")

    first = RATCHET.record(kb_root, None, now="2026-01-01T00:00:00+00:00")
    text = RATCHET.dump(first["payload"])
    # A different clock on the second run must not move the timestamp: nothing changed.
    second = RATCHET.record(kb_root, first["payload"], now="2026-06-06T06:06:06+00:00")
    assert RATCHET.dump(second["payload"]) == text
    assert json.loads(text)["recorded_at"] == "2026-01-01T00:00:00+00:00"
    # Deterministic order and a trailing newline, so a re-record is a no-op diff.
    assert list(json.loads(text)["files"]) == ["personal/a.md", "project/b.md"]
    assert text.endswith("\n")


def test_absent_entry_survives_recording_and_stays_an_advisory(tmp_path):
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", _body(10))
    outcome = RATCHET.record(kb_root, _baseline({"project/split-away.md": 999}))

    assert outcome["payload"]["files"]["project/split-away.md"] == 999
    assert [item["path"] for item in outcome["absent"]] == ["project/split-away.md"]
    verdict = RATCHET.evaluate(kb_root, outcome["payload"])
    assert _kinds(verdict["advisories"])["project/split-away.md"] == "absent"
    assert verdict["finding_count"] == 0
    # The exact byte number, unchanged - AND named as carried. A re-record in a checkout
    # that cannot see the file must REPORT the carry; a silent delete here is the bug
    # (a linked worktree's KB holds only the files that worktree created).
    assert outcome["carried"] == ["project/split-away.md"]
    assert outcome["carried_count"] == 1
    assert outcome["dropped"] == []
    assert outcome["dropped_count"] == 0


def test_drop_absent_deletes_the_entry_and_names_it(tmp_path):
    """Deleting is still possible - but only when the caller asks for it by name."""
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", _body(10))
    baseline = _baseline({"project/split-away.md": 999, "project/kept.md": 10})

    outcome = RATCHET.record(kb_root, baseline, drop_absent=True)

    assert outcome["payload"]["files"] == {"project/kept.md": 10}
    assert outcome["dropped"] == ["project/split-away.md"]
    assert outcome["dropped_count"] == 1
    # Exactly one of the two lists names it: nothing is dropped silently either way.
    assert outcome["carried"] == []
    assert outcome["carried_count"] == 0
    # It is still reported as an entry that WAS absent, so a deliberate drop is
    # distinguishable from a path that was never baselined at all.
    assert [item["path"] for item in outcome["absent"]] == ["project/split-away.md"]


def test_guard_leaves_the_present_file_path_untouched(tmp_path):
    """A file that IS on disk and shrank still ratchets down, carrying nothing.

    The guard must not decay into a freeze: the ordinary path has to keep tightening.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/shrunk.md", _body(60))
    _write(kb_root, "personal/at-ceiling.md", _body(70))
    baseline = _baseline({"personal/shrunk.md": 100, "personal/at-ceiling.md": 70})

    outcome = RATCHET.record(kb_root, baseline)

    assert outcome["payload"]["files"] == {"personal/at-ceiling.md": 70,
                                           "personal/shrunk.md": 60}
    assert [item["path"] for item in outcome["lowered"]] == ["personal/shrunk.md"]
    assert outcome["carried"] == [] and outcome["carried_count"] == 0
    assert outcome["dropped"] == [] and outcome["dropped_count"] == 0


# --- nothing crashes ------------------------------------------------------


def test_non_utf8_and_missing_root_are_named_warnings_not_tracebacks(tmp_path):
    kb_root = tmp_path / "kb"
    kb_root.mkdir()
    raw = b"\xff\xfe\x00 not utf-8 \x80"
    (kb_root / "binary.md").write_bytes(raw)
    sizes, warnings = RATCHET.scan(kb_root)
    assert sizes["binary.md"]["bytes"] == len(raw)
    assert [w["kind"] for w in warnings] == ["not-utf8"]

    result = RATCHET.evaluate(kb_root, _baseline({}), max_new=10)
    assert result["measured"] == 1
    assert [w["kind"] for w in result["warnings"]] == ["not-utf8"]

    absent_sizes, absent_warnings = RATCHET.scan(tmp_path / "nope")
    assert absent_sizes == {}
    assert [w["kind"] for w in absent_warnings] == ["missing-root"]


def test_malformed_baseline_is_a_warning_not_a_traceback(tmp_path):
    path = tmp_path / "baseline.json"
    path.write_text("{not json", encoding="utf-8")
    payload, warnings = RATCHET.load_baseline(path)
    assert payload is None
    assert [w["kind"] for w in warnings] == ["baseline-malformed"]


def test_legacy_entry_shape_is_still_read(tmp_path):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"version": 1, "free_bytes": 4096,
                                "files": {"a.md": {"bytes": 100, "lines": 3}, "b.md": 200}}),
                    encoding="utf-8")
    payload, warnings = RATCHET.load_baseline(path)
    assert warnings == []
    assert payload["files"] == {"a.md": 100, "b.md": 200}
    assert payload["free_bytes"] == 4096


# --- what is measured: markdown AND append-only ledgers -------------------
#
# A ledger is measured because it is read WHOLE into an agent's context: its bytes are
# paid on every read, which is exactly what this ratchet prices. `.json` is deliberately
# NOT measured, and that exclusion is itself a contract - the only `.json` in the KB is
# a machine-generated split manifest, already byte-verified against the live file by
# scripts/kb_split_md.py.


def _jsonl(count: int, pad: int = 0) -> str:
    """``count`` JSONL records: one JSON object a line, the append-only ledger shape."""
    return "".join(json.dumps({"n": index, "pad": _body(pad)}) + "\n" for index in range(count))


def test_a_ledger_is_measured_by_scan(tmp_path):
    kb_root = tmp_path / "kb"
    text = _jsonl(2, pad=8)
    _write(kb_root, "friction.jsonl", text)

    sizes, warnings = RATCHET.scan(kb_root)
    assert warnings == []
    assert sizes["friction.jsonl"] == {"bytes": len(text.encode("utf-8")), "lines": 2}


def test_a_baselined_ledger_is_ratcheted_like_a_markdown_file(tmp_path):
    kb_root = tmp_path / "kb"
    small, big = _jsonl(2), _jsonl(2, pad=60)
    _write(kb_root, "friction.jsonl", big)
    grown = RATCHET.evaluate(kb_root, _baseline({"friction.jsonl": len(small.encode("utf-8"))}))

    assert grown["finding_count"] == 1
    finding = grown["findings"][0]
    assert (finding["kind"], finding["path"]) == ("grown", "friction.jsonl")
    assert (finding["bytes"], finding["ceiling"]) == (len(big.encode("utf-8")),
                                                       len(small.encode("utf-8")))

    # Appending is the ledger's normal motion, so it is the ADVISORY that gets reported
    # here - the ceiling is slack, never silently followed down.
    _write(kb_root, "friction.jsonl", small)
    shrunk = RATCHET.evaluate(kb_root, _baseline({"friction.jsonl": len(big.encode("utf-8"))}))
    assert shrunk["finding_count"] == 0
    assert _kinds(shrunk["advisories"]) == {"friction.jsonl": "shrunk"}
    assert shrunk["advisories"][0]["delta"] == (len(big.encode("utf-8"))
                                                 - len(small.encode("utf-8")))


def test_an_unbaselined_ledger_is_judged_by_the_admission_limit(tmp_path):
    kb_root = tmp_path / "kb"
    text = _jsonl(2, pad=10)
    size = len(text.encode("utf-8"))
    _write(kb_root, "friction.jsonl", text)

    # Free AT the limit, exactly as an unbaselined markdown file is...
    at_limit = RATCHET.evaluate(kb_root, _baseline({}), max_new=size)
    assert at_limit["finding_count"] == 0
    assert _kinds(at_limit["advisories"]) == {"friction.jsonl": "unbaselined"}

    # ...and a finding one byte over it.
    over = RATCHET.evaluate(kb_root, _baseline({}), max_new=size - 1)
    assert over["advisory_count"] == 0
    assert _kinds(over["findings"]) == {"friction.jsonl": "oversized-new"}
    assert (over["findings"][0]["ceiling"], over["findings"][0]["delta"]) == (size - 1, 1)


def test_json_is_deliberately_not_measured(tmp_path):
    """The exclusion is a contract: a ``.json`` can never enter the sizes dict."""
    kb_root = tmp_path / "kb"
    _write(kb_root, "_archive/personal/lessons_learned.manifest.json", _body(200_000))
    _write(kb_root, "kb_size_baseline.json", _body(50))

    sizes, warnings = RATCHET.scan(kb_root)
    assert sizes == {}
    assert warnings == []

    # ...so it cannot produce a finding either, even against an absurd 1-byte limit.
    result = RATCHET.evaluate(kb_root, _baseline({}), max_new=1)
    assert result["measured"] == 0
    assert (result["finding_count"], result["advisory_count"]) == (0, 0)

    # The suffix is what decides, not the tree: the ledger beside it IS measured.
    _write(kb_root, "friction.jsonl", "{}\n")
    sizes, _ = RATCHET.scan(kb_root)
    assert list(sizes) == ["friction.jsonl"]


# --- the CLI gate ---------------------------------------------------------


def test_cli_records_lowers_and_only_raises_with_bless(tmp_path, capsys):
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/one.md", _body(100))
    baseline_path = tmp_path / "kb_size_baseline.json"
    # ``project/one.md`` is NEW on the first record, so the record has to decide which
    # half owns it - and this suite has no git. The list says tracked, which is exactly
    # where this ceiling went before the split existed. Later records adopt nothing and
    # never read it.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("project/one.md\n", encoding="utf-8")
    record_argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record",
                   "--assume-tracked-paths", str(tracked)]

    assert audit.main(record_argv) == 0
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"] == {"project/one.md": 100}

    _write(kb_root, "project/one.md", _body(160))
    # The raise is refused, so the re-record itself is not green any more.
    assert audit.main(record_argv) == 1
    capsys.readouterr()
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"]["project/one.md"] == 100
    audit_argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--json"]
    assert audit.main(audit_argv) == 0
    assert json.loads(capsys.readouterr().out)["size_ratchet"]["count"] == 1

    assert audit.main(record_argv + ["--ratchet-bless", "project/one.md"]) == 0
    capsys.readouterr()
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"]["project/one.md"] == 160
    assert audit.main(audit_argv) == 0
    assert json.loads(capsys.readouterr().out)["size_ratchet"]["count"] == 0


def test_record_refuses_oversized_new_file_unless_blessed(tmp_path):
    """Admission is a rule for recording too: a file born huge cannot slip in."""
    kb = tmp_path / "kb"
    _write(kb, "small.md", _body(20))
    _write(kb, "huge.md", _body(RATCHET.KB_MAX_NEW_FILE_BYTES + 500))

    outcome = RATCHET.record(kb, _baseline({}), now="2026-01-01T00:00:00+00:00")
    assert "huge.md" not in outcome["payload"]["files"], "record adopted a file over the limit"
    assert [item["path"] for item in outcome["refused"]] == ["huge.md"]
    assert outcome["refused"][0]["reason"] == "admission"
    assert outcome["refused"][0]["ceiling"] == RATCHET.KB_MAX_NEW_FILE_BYTES
    assert [item["path"] for item in outcome["added"]] == ["small.md"]

    # No ceiling was written, so the limit keeps applying on the next audit.
    verdict = RATCHET.evaluate(kb, outcome["payload"])
    assert [finding["kind"] for finding in verdict["findings"]] == ["oversized-new"]

    blessed = RATCHET.record(kb, _baseline({}), bless=("huge.md",), now="2026-01-01T00:00:00+00:00")
    assert blessed["payload"]["files"]["huge.md"] == RATCHET.KB_MAX_NEW_FILE_BYTES + 500
    assert blessed["refused"] == []
    assert [item["path"] for item in blessed["added"]] == ["huge.md", "small.md"]  # sorted order


def test_record_honours_legacy_free_bytes_as_admission_limit(tmp_path):
    """A legacy baseline's own free_bytes still governs admission when re-recording."""
    kb = tmp_path / "kb"
    _write(kb, "small.md", _body(20))
    _write(kb, "mid.md", _body(20000))  # 20 KB: over the legacy pin of 16384

    outcome = RATCHET.record(kb, {"version": 1, "free_bytes": 16384, "files": {}},
                             now="2026-01-01T00:00:00+00:00")
    assert "mid.md" not in outcome["payload"]["files"]
    assert [item["path"] for item in outcome["refused"]] == ["mid.md"]
    assert outcome["refused"][0]["ceiling"] == 16384




def test_dump_keeps_a_legacy_free_bytes_pin_and_its_tighter_limit(tmp_path):
    """Re-recording must not shed a pinned limit, and dump() is where it would be lost."""
    kb = tmp_path / "kb"
    _write(kb, "small.md", _body(20))
    _write(kb, "mid.md", _body(20000))  # 20 KB: refused by the pinned 8192, which dump() keeps
    path = tmp_path / "kb_size_baseline.json"
    path.write_text(json.dumps({"version": 1, "recorded_at": "2026-01-01T00:00:00+00:00",
                                "free_bytes": 8192, "files": {}}), encoding="utf-8")

    legacy, warnings = RATCHET.load_baseline(path)
    assert warnings == [] and legacy["free_bytes"] == 8192
    outcome = RATCHET.record(kb, legacy, now="2026-02-02T00:00:00+00:00")
    assert [item["path"] for item in outcome["refused"]] == ["mid.md"]
    path.write_text(RATCHET.dump(outcome["payload"]), encoding="utf-8")

    reloaded, warnings = RATCHET.load_baseline(path)
    assert warnings == []
    assert reloaded["free_bytes"] == 8192, "dump() dropped the pinned admission limit"
    # The pin must be genuinely TIGHTER than the module default, else every
    # assertion below compares 16384 with 16384 and none of them can fail.
    assert reloaded["free_bytes"] < RATCHET.KB_MAX_NEW_FILE_BYTES
    assert "mid.md" not in reloaded["files"]
    verdict = RATCHET.evaluate(kb, reloaded, max_new=reloaded["free_bytes"])
    assert verdict["max_new"] == 8192
    assert _kinds(verdict["findings"]) == {"mid.md": "oversized-new"}


def test_dump_never_invents_free_bytes(tmp_path):
    """Only a payload that carries the key emits it: no limit appears out of nowhere."""
    payload = _baseline({"a.md": 10})
    text = RATCHET.dump(payload)
    assert set(json.loads(text)) == {"version", "recorded_at", "files"}

    kb = tmp_path / "kb"
    _write(kb, "a.md", _body(10))
    recorded = RATCHET.record(kb, payload, now="2026-01-01T00:00:00+00:00")
    assert "free_bytes" not in recorded["payload"]
    assert set(json.loads(RATCHET.dump(recorded["payload"]))) == {"version", "recorded_at", "files"}


def test_an_unread_key_survives_dump_and_a_real_write(tmp_path):
    """A key the ratchet never reads is not the writer's to delete.

    The committed baseline carries a ``note`` saying what the numbers are. A writer that
    reshapes the payload and drops it rewrites the operator's record while every check
    still passes, which is exactly the failure the ratchet exists to prevent. So the
    key is asserted through the whole write path - load, record, dump - not just at
    ``dump``, because an earlier stage shedding it would look the same in the file.
    """
    note = "Frozen ceilings: growth is a finding; lowering one is always allowed."
    payload = dict(_baseline({"a.md": 10}), note=note)
    assert json.loads(RATCHET.dump(payload))["note"] == note
    # Nothing invented alongside it: still the spec shape, plus the one carried key.
    assert sorted(json.loads(RATCHET.dump(payload))) == ["files", "note", "recorded_at", "version"]

    # The same key through ``--ratchet-record``, which loads the file before dumping it.
    kb = tmp_path / "kb"
    _write(kb, "a.md", _body(10))
    path = tmp_path / "kb_size_baseline.json"
    path.write_text(json.dumps(dict(_baseline({"a.md": 10}), note=note)), encoding="utf-8")
    audit = _load_audit()
    assert audit.main(["--kb-root", str(kb), "--baseline", str(path), "--ratchet-record"]) == 0
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["note"] == note
    assert written["files"] == {"a.md": 10}

    # Carrying keys costs a payload without them nothing: byte-identical to the old text.
    for bare in (_baseline({"a.md": 10, "b.md": 200}),
                 dict(_baseline({"a.md": 10}), free_bytes=16384)):
        assert RATCHET.dump(bare) == _pre_fix_dump(bare)
    assert RATCHET.dump({}) == _pre_fix_dump({})


def test_cli_drop_absent_flag_exists_and_defaults_off():
    """The DEFAULT is the guard, so the default is what gets asserted."""
    audit = _load_audit()
    parser = audit.build_parser()

    assert parser.parse_args([]).drop_absent is False
    assert parser.parse_args(["--ratchet-record"]).drop_absent is False
    assert parser.parse_args(["--ratchet-record", "--drop-absent"]).drop_absent is True


def test_cli_record_carries_unseen_entries_by_default_and_says_so(tmp_path, capsys):
    """End to end: the carried entry reaches the FILE, and one line says it was carried."""
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/kept.md", _body(10))
    baseline_path = tmp_path / "kb_size_baseline.json"
    baseline_path.write_text(json.dumps(_baseline({"project/split-away.md": 999})),
                             encoding="utf-8")
    # ``project/kept.md`` is NEW, so it must be routed, and there is no git here: the
    # list says tracked, so the committed baseline is the half it lands in.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("project/kept.md\n", encoding="utf-8")
    record_argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record",
                   "--assume-tracked-paths", str(tracked)]

    assert audit.main(record_argv) == 0
    out = capsys.readouterr().out
    # PERSISTED, not merely returned: a carried entry that never reaches the file would
    # still shred the ratchet memory on the very next run.
    written = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert written["files"]["project/split-away.md"] == 999
    # ONE line, phrased as carried-over - not an error and not a finding.
    carry_lines = [line for line in out.splitlines() if "CARRIED" in line]
    assert len(carry_lines) == 1, out
    assert "1 baseline entry" in carry_lines[0]
    assert "project/split-away.md" in carry_lines[0]
    assert "not deleted" in carry_lines[0]

    assert audit.main(record_argv + ["--drop-absent"]) == 0
    assert "CARRIED" not in capsys.readouterr().out
    written = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert "project/split-away.md" not in written["files"]


def test_cli_record_exits_non_zero_when_a_path_is_refused(tmp_path, capsys):
    """The record path's exit code is the only signal a script sees; a refusal is not green."""
    audit = _load_audit()
    kb = tmp_path / "kb"
    _write(kb, "small.md", _body(20))
    baseline_path = tmp_path / "kb_size_baseline.json"
    # BOTH files are NEW at some point, and each must be routed: there is no git here,
    # so the list says tracked for both and the refusals below stay where they were - a
    # tracked half that refuses the file, not a local half that never sees it.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("huge.md\nsmall.md\n", encoding="utf-8")
    record_argv = ["--kb-root", str(kb), "--baseline", str(baseline_path), "--ratchet-record",
                   "--assume-tracked-paths", str(tracked)]

    assert audit.main(record_argv) == 0
    capsys.readouterr()

    _write(kb, "huge.md", _body(RATCHET.KB_MAX_NEW_FILE_BYTES + 500))
    assert audit.main(record_argv) == 1
    out = capsys.readouterr().out
    # The per-path line keeps its exact wording; the summary is the last thing printed.
    assert (f"kb_audit: REFUSED huge.md {RATCHET.KB_MAX_NEW_FILE_BYTES} -> "
            f"{RATCHET.KB_MAX_NEW_FILE_BYTES + 500} bytes (+500) - re-run with --ratchet-bless "
            f"huge.md or --ratchet-force") in out
    assert out.splitlines()[-1].startswith("kb_audit: 1 path(s) refused")
    assert "huge.md" not in json.loads(baseline_path.read_text(encoding="utf-8"))["files"]

    # A plain audit's exit codes are untouched: the finding is real, --strict is what fails.
    audit_argv = ["--kb-root", str(kb), "--baseline", str(baseline_path)]
    assert audit.main(audit_argv) == 0
    capsys.readouterr()
    assert audit.main(audit_argv + ["--strict"]) == 1

    # Blessing the path is the remedy the summary line names.
    assert audit.main(record_argv + ["--ratchet-bless", "huge.md"]) == 0
    capsys.readouterr()
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["files"]["huge.md"] == (
        RATCHET.KB_MAX_NEW_FILE_BYTES + 500)


# --- a NARROW re-record: new files only, never an existing ceiling --------
#
# ``--ratchet-record`` ADOPTS new files and moves nothing already recorded - not
# up (a raise needs a blessing) and not down either. That is what makes it safe to
# re-run in a checkout that was split: a ceiling a reviewer signed off on cannot
# drift as a side effect of a re-record, and the run says so rather than letting a
# green exit read as "every entry was re-measured".


def _record_argv(kb_root: Path, baseline_path: Path, *extra: str) -> list:
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record"]
    return argv + list(extra)


def test_cli_record_is_narrow_and_never_moves_an_existing_ceiling(tmp_path, capsys):
    """A shrunk AND a grown entry keep their recorded ceiling; the run says HELD and exits 1."""
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/shrunk.md", _body(60))
    _write(kb_root, "project/grown.md", _body(200))
    _write(kb_root, "project/brand-new.md", _body(40))
    baseline_path = tmp_path / "kb_size_baseline.json"
    _baseline_file(baseline_path, {"project/shrunk.md": 100, "project/grown.md": 150})
    # The NEW file must be routed, and there is no git here: the list says tracked.
    tracked = tmp_path / "tracked-path-list.txt"
    tracked.write_text("project/brand-new.md\n", encoding="utf-8")
    argv = _record_argv(kb_root, baseline_path, "--assume-tracked-paths", str(tracked))

    assert audit.main(argv) == 1
    printed = capsys.readouterr()
    written = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert written["project/brand-new.md"] == 40, "a NEW file is still adopted by a narrow record"
    # NEITHER existing ceiling moved: not lowered to the measured 60, not raised to 200.
    assert written["project/shrunk.md"] == 100
    assert written["project/grown.md"] == 150
    assert "kb_audit: NEW project/brand-new.md 40 bytes" in printed.out
    assert ("kb_audit: HELD project/shrunk.md at 100 bytes - the file is 60 bytes on disk "
            "(-40) - --ratchet-record never changes an existing ceiling; lower it "
            "deliberately with --ratchet-down project/shrunk.md (or re-run with "
            "--ratchet-bless project/shrunk.md to accept 60 bytes)") in printed.out
    # The grown entry is refused, not held: a raise is a refusal, not a deferral.
    assert "kb_audit: REFUSED project/grown.md 150 -> 200 bytes (+50)" in printed.out
    assert ("kb_audit: 1 existing ceiling(s) held unchanged - --ratchet-record never changes a "
            "recorded ceiling; lower one with --ratchet-down <path> (or --ratchet-bless <path> "
            "to accept it)") in printed.out
    # A refusal is the last word when there is one: the run was not green for two reasons.
    assert printed.out.splitlines()[-1].startswith("kb_audit: 1 path(s) refused")


def test_cli_record_defers_the_split_when_git_cannot_answer(tmp_path, monkeypatch, capsys):
    """Git failing is DEFERRED, not fail-closed: the new file is still recorded, and named."""
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/private.md", _body(20))
    baseline_path = tmp_path / "kb_size_baseline.json"
    _baseline_file(baseline_path, {})

    def _git_cannot_answer(root, lister=None):
        raise RATCHET.TrackedPathsError(
            "git ls-files exited 128 in /nowhere - the tracked half cannot be determined")

    monkeypatch.setattr(RATCHET, "tracked_paths", _git_cannot_answer)
    argv = _record_argv(kb_root, baseline_path)

    assert audit.main(argv) == 0, "a machine where git cannot answer must still be able to record"
    printed = capsys.readouterr()
    written = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert written == {"personal/private.md": 20}, (
        "deferring means the ceiling is recorded - in the tracked half - not dropped")
    assert not (tmp_path / "kb_size_baseline.local.json").exists(), (
        "nothing may be routed into the local half on an UNKNOWN population")
    assert "DEFERRED" in printed.err
    assert "personal/private.md" in printed.err
    assert "test_kb_baseline_tracked_guard.py" in printed.err
    assert "--split-baseline" in printed.err
    assert "NOTHING was written" not in printed.err


def test_cli_record_bless_lowers_an_existing_ceiling_when_named(tmp_path, capsys):
    """--ratchet-bless is the deliberate exception: a NAMED existing ceiling still moves."""
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/blessed.md", _body(60))
    baseline_path = tmp_path / "kb_size_baseline.json"
    _baseline_file(baseline_path, {"project/blessed.md": 100})
    # No NEW path, so no half is being chosen and the tracked population is never asked
    # for - which is why no --assume-tracked-paths is needed here.
    argv = _record_argv(kb_root, baseline_path, "--ratchet-bless", "project/blessed.md")

    assert audit.main(argv) == 0
    printed = capsys.readouterr()
    written = json.loads(baseline_path.read_text(encoding="utf-8"))["files"]
    assert written == {"project/blessed.md": 60}
    assert "kb_audit: LOWER project/blessed.md 100 -> 60 bytes (-40)" in printed.out
    assert "HELD" not in printed.out and "held unchanged" not in printed.out



# --- lowering exactly the named ceilings (--ratchet-down) -----------------
#
# ``--ratchet-record`` re-stamps every entry from the live tree; after a split that
# is more than the operation changed. ``--ratchet-down`` writes only the entries it
# was handed, so the baseline diff is the list of files that shrank - which means it
# must be impossible for that path to raise a ceiling, or to churn a refused file.


def _baseline_file(path: Path, files: dict, **extra) -> str:
    """Write a baseline file the way the tool does, and return its exact text."""
    payload = _baseline(files)
    payload.update(extra)
    text = RATCHET.dump(payload)
    path.write_text(text, encoding="utf-8")
    return text


def _down_argv(kb_root: Path, baseline_path: Path, paths) -> list:
    argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path)]
    for rel in paths:
        argv += ["--ratchet-down", rel]
    return argv


def test_ratchet_down_lowers_only_the_named_ceiling(tmp_path, capsys):
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/split.md", _body(200))
    _write(kb_root, "project/kept.md", _body(60))  # shrunk, but NOT named on the command line
    baseline_path = tmp_path / "kb_size_baseline.json"
    before = json.loads(_baseline_file(baseline_path, {"project/split.md": 500, "project/kept.md": 999},
                                       free_bytes=16384))

    assert audit.main(_down_argv(kb_root, baseline_path, ["project/split.md"])) == 0
    assert capsys.readouterr().out.splitlines() == ["LOWERED project/split.md: 500 -> 200"]

    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    # The ceiling became the MEASURED size, and the unnamed entry kept 999 even though
    # the file is now 60 bytes: re-recording would have lowered it, this must not.
    assert payload["files"] == {"project/kept.md": 999, "project/split.md": 200}
    assert payload["recorded_at"] == before["recorded_at"]
    assert payload["free_bytes"] == before["free_bytes"] == 16384
    assert payload["version"] == before["version"]
    # Atomic write: the temp file is renamed, never left beside the baseline.
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_ratchet_down_refuses_unbaselined_absent_and_not_lower(tmp_path, capsys):
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/new.md", _body(42))      # no ceiling to lower
    _write(kb_root, "project/same.md", _body(100))    # exactly at its ceiling
    baseline_path = tmp_path / "kb_size_baseline.json"
    before = _baseline_file(baseline_path, {"project/gone.md": 999, "project/same.md": 100})

    argv = _down_argv(kb_root, baseline_path, ["project/new.md", "project/gone.md", "project/same.md"])
    assert audit.main(argv) == 1
    assert capsys.readouterr().out.splitlines() == [
        "REFUSED project/new.md: unbaselined (ceiling=- bytes=42)",
        "REFUSED project/gone.md: absent (ceiling=999 bytes=-)",
        "REFUSED project/same.md: not-lower (ceiling=100 bytes=100)",
    ]
    # Every path was refused, so nothing came down and nothing was written: the file is
    # BYTE-identical, not merely JSON-equal, so the diff stays empty.
    assert baseline_path.read_text(encoding="utf-8") == before


def test_ratchet_down_refuses_growth_and_never_raises_the_ceiling(tmp_path, capsys):
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/grown.md", _body(160))
    baseline_path = tmp_path / "kb_size_baseline.json"
    before = _baseline_file(baseline_path, {"project/grown.md": 100})

    assert audit.main(_down_argv(kb_root, baseline_path, ["project/grown.md"])) == 1
    assert capsys.readouterr().out.splitlines() == [
        "REFUSED project/grown.md: grown (ceiling=100 bytes=160)"]
    assert baseline_path.read_text(encoding="utf-8") == before
    # The one thing this path must never do: write the larger number.
    assert json.loads(before)["files"]["project/grown.md"] == 100


def test_ratchet_down_writes_the_lowered_entries_but_still_exits_non_zero(tmp_path, capsys):
    """A refusal does not cancel the paths that did come down - but it is not green."""
    audit = _load_audit()
    kb_root = tmp_path / "kb"
    _write(kb_root, "project/split.md", _body(150))
    _write(kb_root, "project/grown.md", _body(400))
    baseline_path = tmp_path / "kb_size_baseline.json"
    _baseline_file(baseline_path, {"project/split.md": 300, "project/grown.md": 100})

    assert audit.main(_down_argv(kb_root, baseline_path,
                                 ["project/split.md", "project/grown.md"])) == 1
    assert capsys.readouterr().out.splitlines() == [
        "LOWERED project/split.md: 300 -> 150",
        "REFUSED project/grown.md: grown (ceiling=100 bytes=400)",
    ]
    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert payload["files"] == {"project/grown.md": 100, "project/split.md": 150}


# --- the ratchet applied to the real tree ----------------------------------
#
# Everything above runs on fixtures, and a guard whose fixtures are all synthetic
# guards nothing: it fails when the tests change and never when the KB does. This
# last block measures the KB this suite runs beside, against the baseline this
# repository ships. It is the only part of this file that reads real content, so it
# states its assumptions (a skip, never a silent pass) and its known debt (a literal,
# with an expiry) out loud.

REAL_KB_ROOT = REPO_ROOT / ".thoughtmachine" / "knowledge"
REAL_BASELINE = REPO_ROOT / "scripts" / "kb_size_baseline.json"

# Files that are over their frozen ceiling TODAY, with the size they are over it at.
# These entries are IOUs, not new ceilings:
#
# * a declared file may not grow past the byte count written here - growth on
#   borrowed time is still growth, and catching it is the whole point of the map;
# * an entry must be DELETED the moment its file is back at or under its baseline
#   ceiling: a paid debt that stays declared is how a ratchet turns into advice;
# * the map expires as a whole on DECLARED_KB_OVERAGE_UNTIL, so "we will get to it"
#   cannot outlive the quarter that said it.
#
# The numbers below are the LARGER of the two copies: the KB is ~2/3 gitignored, so
# the two disagree: development_guides.md 68,392 (main) vs 63,067 (here).
# operator_observations.md no longer carries that hazard: its 2026-12-17 split into
# .thoughtmachine/knowledge/_archive/project/operator_observations_2026-12-17.md left the
# live file at 67,824 B, under its 156,114 B ceiling, so that debt was paid and its entry
# removed from the map below.
# Here development_guides carries 5,325 bytes of slack before the guard fires: a real,
# known defect, not a tolerance policy. It cannot be tightened from this file: which copy
# is canonical is a property of the machine, not the repo, and nothing reconciles them,
# so a number pinned to one copy fails in the other. The durable fix is to stop
# ratcheting what git does not carry, or give the KB one copy; this comment is the
# receipt until then. development_guides.md is absent from a fresh clone (no .gitignore
# negation), so that entry is inert in CI, bounded only by the expiry.
DECLARED_KB_OVERAGE = {
    # personal/bugs_and_fixes.md is the KB entry-schema pilot - distilled and
    # evidence-tagged - but distillation cannot reach the ceiling for a telegraphic log,
    # so the split/archival policy is pending, and this declaration expires with the map
    # rather than becoming permanent.
    "personal/bugs_and_fixes.md": 97_891,
    # The KB split has not reached these two. Each still carries the content the
    # baseline recorded plus the sections added since, and none has been re-recorded
    # because re-recording is a deliberate act, not a way to go green.
    "project/PRIORITIES.md": 144_173,
    "project/development_guides.md": 70_390,
}

# Append-only journals are the raw record the KB is distilled from: they only ever
# grow, so they cannot be split or shrunk and a byte ceiling on one is a lie with a
# date on it. They are exempt from the undeclared-finding below - and from the debt
# map above, whose rule ("the debt is paid, so its declaration is now a lie: delete
# the entry") is one an append-only file can never satisfy.
APPEND_ONLY_JOURNALS = frozenset({
    "friction.jsonl",
})

# A debt with no deadline is a baseline with extra steps.
DECLARED_KB_OVERAGE_UNTIL = dt.date(2027, 3, 31)


def _real_baseline_or_skip() -> dict:
    """The shipped baseline, or a skip that says why there is nothing to measure.

    A skip is honest where a pass would not be: a checkout that carries no KB (the
    knowledge base is largely gitignored, so a fresh clone has far fewer files than
    the seat that produced the baseline) is not evidence that the KB obeys its
    ceilings. Silence there would be a green light nobody earned.
    """
    if not REAL_BASELINE.is_file():
        pytest.skip(f"no baseline to ratchet against at {REAL_BASELINE}")
    payload, warnings = RATCHET.load_baseline(REAL_BASELINE)
    assert not warnings, (
        "the shipped baseline does not load cleanly, so this guard would be measuring "
        f"against a partial set of ceilings: {warnings}")
    if payload is None:
        pytest.skip(f"{REAL_BASELINE} is uninitialised (no ceilings recorded)")
    if not REAL_KB_ROOT.is_dir():
        pytest.skip(f"no knowledge base at {REAL_KB_ROOT}")
    return payload


def test_real_knowledge_base_is_at_or_under_its_recorded_ceilings():
    """The KB in this tree, measured by the shipped ratchet against the shipped baseline.

    Three ways to fail, all of them real:

    * a file grew past its ceiling and nobody declared it - the regression;
    * a declared file grew past its DECLARED number, or came back under its ceiling
      while its declaration stayed behind - the debt changing without the record
      changing;
    * the declaration outlived its expiry - the debt becoming permanent.
    """
    payload = _real_baseline_or_skip()
    local_path = RATCHET.local_baseline_path(REAL_KB_ROOT)
    local = RATCHET.load_baseline(local_path)[0] if local_path.is_file() else None
    result = RATCHET.evaluate(REAL_KB_ROOT, payload, local=local)
    assert result["status"] == "measured", result
    if result["measured"] == 0:
        pytest.skip(f"no markdown under {REAL_KB_ROOT} - nothing to ratchet")

    # The whole study in one line: no ceiling may be a stranger to this test.
    assert result["baseline_entries"] == len(payload["files"]) + len((local or {}).get("files") or {})

    today = dt.date.today()
    assert today <= DECLARED_KB_OVERAGE_UNTIL, (
        f"DECLARED_KB_OVERAGE expired on {DECLARED_KB_OVERAGE_UNTIL.isoformat()} and "
        f"{len(DECLARED_KB_OVERAGE)} KB file(s) are still over their ceilings "
        f"(today is {today.isoformat()}). Pay the debt, or re-declare with a fresh date "
        f"AND a note saying what was tried - a deadline that can be moved is not one.")

    exempt = set(DECLARED_KB_OVERAGE) | APPEND_ONLY_JOURNALS
    undeclared = [f for f in result["findings"] if f["path"] not in exempt]
    assert not undeclared, (
        f"{len(undeclared)} KB file(s) are over their recorded ceilings and not declared:\n"
        + "\n".join(f"  {finding['message']}" for finding in undeclared)
        + "\nSplit them, or add them to DECLARED_KB_OVERAGE with today's byte count and a "
          f"reason; that map expires {DECLARED_KB_OVERAGE_UNTIL.isoformat()}.")

    stale = []
    for rel, declared in sorted(DECLARED_KB_OVERAGE.items()):
        path = REAL_KB_ROOT / rel
        if not path.is_file():
            # Not in this checkout. The ratchet reports that itself ('absent' advisory),
            # and the expiry above is what stops such a declaration living forever.
            continue
        size = path.stat().st_size
        ceiling = payload["files"].get(rel)
        if ceiling is not None and size <= ceiling:
            stale.append(
                f"  {rel}: {size} bytes, at or under its ceiling of {ceiling} - the debt is "
                f"paid, so its declaration is now a lie: delete the entry")
        elif size > declared:
            stale.append(
                f"  {rel}: {size} bytes, past its declared {declared} - declared debt may not "
                f"grow either; record the new size deliberately or split the file")
    assert not stale, "DECLARED_KB_OVERAGE no longer matches the tree:\n" + "\n".join(stale)



# --- the archival remedy: one number, derived once ------------------------
#
# A finding that only says "too big" is a complaint. The fix is a command, and the
# number in it is a claim about the split tool's own budget, so these guards check
# the claim against the tool rather than against a constant copied from it.


def _load_split_tool():
    """Import ``scripts/kb_split_md.py`` by path (``scripts`` is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "kb_split_md_for_ratchet_test", REPO_ROOT / "scripts" / "kb_split_md.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses look their defining module up in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_split_target_is_the_ceiling_itself_and_none_when_it_fits():
    """Below, exactly at, and above: only a file OVER its ceiling has a number.

    ``--target-bytes`` is the ceiling for the WHOLE new live file with the pointer
    line inside it (kb_split_md.py:54), so the budget that fits a ceiling is that
    ceiling - nothing is subtracted, and a file already inside it has nothing to fix.
    """
    assert RATCHET.split_target_bytes(99, 100) is None
    assert RATCHET.split_target_bytes(100, 100) is None, "at the ceiling is not over it"
    assert RATCHET.split_target_bytes(101, 100) == 100
    assert RATCHET.split_target_bytes(97891, 65336) == 65336


def test_split_target_is_pure_and_says_nothing_for_an_impossible_ceiling():
    """No I/O, no state; and a ceiling no budget can satisfy gets no number."""
    ceiling = 1234
    before = (ceiling, RATCHET.KB_MAX_NEW_FILE_BYTES)
    assert RATCHET.split_target_bytes(2000, ceiling) == ceiling
    assert RATCHET.split_target_bytes(1, 0) is None, "0 is not a budget the tool accepts"
    assert (ceiling, RATCHET.KB_MAX_NEW_FILE_BYTES) == before


def test_split_target_agrees_with_the_split_tools_own_budget_logic(tmp_path):
    """The helper's number must make the SPLIT TOOL leave a live file inside it.

    Checked on a synthetic mini KB shaped the way the tool derives its roots from,
    and against the tool's own pure results: the live remainder fits the ceiling, the
    pointer is inside that budget, and no byte of the original is lost.
    """
    split_tool = _load_split_tool()
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    (kb / "personal").mkdir(parents=True, exist_ok=True)
    text = ("---\ntier: 0\ntitle: synthetic\n---\n# Title\n\nintro prose\n\n"
            + "".join(f"## 2026-11-{i + 1:02d} - entry {i}\n{'x' * 200}\n" for i in range(6)))
    target = kb / "personal" / "big.md"
    target.write_text(text, encoding="utf-8")

    size = target.stat().st_size
    ceiling = size // 2
    budget = RATCHET.split_target_bytes(size, ceiling)
    assert budget == ceiling

    plan = split_tool.compute_plan(target, target_bytes=budget)
    assert plan.target_bytes == budget
    assert 0 < plan.split_index < len(plan.blocks), "no real split to check"
    # The live remainder fits the ceiling the ratchet would admit it under.
    assert plan.live_bytes <= ceiling, (plan.live_bytes, ceiling)
    assert plan.live_bytes == len(plan.live_data)
    # The pointer is INSIDE the budget, not on top of it.
    assert (plan.preamble_bytes + split_tool.byte_len(plan.pointer_line) + 1
            + plan.kept_bytes) == plan.live_bytes
    # No byte is lost and none is invented: live + moved == the original.
    assert plan.preamble_bytes + plan.moved_bytes + plan.kept_bytes == plan.original_bytes
    assert plan.moved_bytes + plan.kept_bytes == sum(
        split_tool.byte_len(block) for _heading, block in plan.blocks)


def test_a_grown_finding_carries_the_remedy_and_not_in_its_message(tmp_path):
    """The command lives on the ``remedy`` key only - the report prints it once.

    The message says what is wrong; pasting the command into the prose as well made
    every finding print the same line twice, so the one channel for the command is
    ``remedy`` and the renderer is the one place it is shown.
    """
    kb_root = tmp_path / "kb"
    _write(kb_root, "personal/lessons.md", _body(400))
    result = RATCHET.evaluate(kb_root, {"version": 1, "files": {"personal/lessons.md": 100}},
                              max_new=1000)

    finding = result["findings"][0]
    budget = RATCHET.split_target_bytes(finding["bytes"], finding["ceiling"])
    assert budget == 100
    assert f"{RATCHET.SPLIT_TOOL} --apply --target-bytes {budget} " in finding["remedy"]
    assert (kb_root / "personal" / "lessons.md").as_posix() in finding["remedy"]
    assert RATCHET.SPLIT_TOOL not in finding["message"]
    assert "remedy" not in finding["message"]


def test_an_admission_refusal_names_the_tool_and_the_budget(tmp_path):
    """A refused recording is the moment the file has no ceiling at all: say the fix.

    The reason token stays ``admission`` - callers and the CLI branch on it - and the
    remedy is one copy-pasteable line naming the split tool and the computed budget.
    """
    kb = tmp_path / "kb"
    _write(kb, "huge.md", _body(RATCHET.KB_MAX_NEW_FILE_BYTES + 500))
    outcome = RATCHET.record(kb, _baseline({}), now="2026-01-01T00:00:00+00:00")

    refused = outcome["refused"][0]
    assert refused["reason"] == "admission"
    budget = RATCHET.split_target_bytes(refused["bytes"], refused["ceiling"])
    assert budget == RATCHET.KB_MAX_NEW_FILE_BYTES
    assert f"{RATCHET.SPLIT_TOOL} --apply --target-bytes {budget} " in refused["remedy"]
    assert (kb / "huge.md").as_posix() in refused["remedy"]


# --- the baseline split: a TRACKED half and a LOCAL half -------------------
#
# ``scripts/kb_size_baseline.json`` is TRACKED but most of the KB it measures is
# GITIGNORED, so a clone inherits ceilings for documents it does not have and the
# documents it has go unguarded. The split fixes that by custody: the tracked half
# freezes what git carries, the local half freezes the rest, per checkout. Reading
# never needs git; only a caller recording the tracked half asks, and it asks through
# ``tracked_paths``. Every test below injects a ``lister`` (or fakes the module's git
# seam), so this file spawns no process at all.


def _raised(kb_root, lister):
    with pytest.raises(RATCHET.TrackedPathsError):
        RATCHET.tracked_paths(kb_root, lister=lister)


def test_local_half_path_is_derived_from_the_kb_root(tmp_path):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"
    local = RATCHET.local_baseline_path(kb_root)

    assert local == tmp_path / ".thoughtmachine" / RATCHET.LOCAL_BASELINE_NAME
    # Beside the KB, not inside it: bookkeeping, not a knowledge document. And derived
    # from the root the caller resolved, so no absolute path is pinned anywhere.
    assert local.parent == kb_root.parent
    assert not local.is_relative_to(kb_root)


def test_normalise_key_is_the_one_idempotent_normalisation_point(tmp_path):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"

    # repo-root-relative, the shape ``git ls-files`` speaks...
    assert RATCHET.normalise_key(".thoughtmachine/knowledge/project/status.md", kb_root) == (
        "project/status.md")
    # ...and KB-root-relative, the shape a baseline stores, is already the key.
    assert RATCHET.normalise_key("project/status.md", kb_root) == "project/status.md"

    once = RATCHET.normalise_key(".thoughtmachine/knowledge/personal/a.md", kb_root)
    assert once == "personal/a.md"
    assert RATCHET.normalise_key(once, kb_root) == once, "normalisation is not idempotent"

    for spelling in ("project\\status.md", "./project/status.md", "/project/status.md"):
        assert RATCHET.normalise_key(spelling, kb_root) == "project/status.md"

    # A path that IS the KB root is left alone rather than blanked into "".
    assert RATCHET.normalise_key(".thoughtmachine/knowledge", kb_root) == (
        ".thoughtmachine/knowledge")


def test_tracked_paths_keeps_what_lies_under_the_kb_and_drops_the_rest(tmp_path):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"
    kb_root.mkdir(parents=True)
    seen = []

    def lister(cwd):
        seen.append(cwd)
        return [".thoughtmachine/knowledge/project/status.md",
                ".thoughtmachine/knowledge/friction.jsonl",
                ".gitignore",
                "tools/kb_size_ratchet.py"]

    # KEYS, not git's repo-root-relative spelling: they compare directly with either
    # baseline's ``files`` map, which is the whole point of routing.
    assert RATCHET.tracked_paths(kb_root, lister=lister) == ["friction.jsonl",
                                                             "project/status.md"]
    # The lister was handed the KB root, and nothing was spawned.
    assert seen == [kb_root]


def test_tracked_paths_fails_closed_on_every_untrustworthy_listing(tmp_path):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"

    def boom(cwd):
        raise OSError("the listing died")

    _raised(kb_root, boom)                                            # the lister raised
    _raised(kb_root, lambda cwd: ".thoughtmachine/knowledge/a.md")    # one string, not a list
    _raised(kb_root, lambda cwd: b".thoughtmachine/knowledge/a.md")   # bytes are no better
    _raised(kb_root, lambda cwd: None)                                # not iterable at all
    _raised(kb_root, lambda cwd: 42)                                  # not iterable either
    _raised(kb_root, lambda cwd: [])                                  # EMPTY: 'wrong tree'
    _raised(kb_root, lambda cwd: [".gitignore", "tools/x.py"])         # nothing under the KB


def test_the_git_seam_is_fixed_argv_and_never_a_shell(tmp_path, monkeypatch):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"
    calls = []

    def fake(argv, **kwargs):
        calls.append((argv, kwargs))
        return GIT_READ.GitResult(
            returncode=0,
            stdout=(".thoughtmachine/knowledge/project/a.md\0"
                    ".thoughtmachine/knowledge/friction.jsonl\0"),
            stderr="",
            argv=("git", *argv),
        )

    # The seam is ``scripts.git_read``: the ratchet binds from that module at call
    # time, so patching it here intercepts without this module owning a spawner.
    monkeypatch.setattr(GIT_READ, "run", fake)
    assert RATCHET.tracked_paths(kb_root) == ["friction.jsonl", "project/a.md"]
    ((argv, kwargs),) = calls
    assert not isinstance(argv, (str, bytes)), "the argv was handed over as one string"
    # ``git`` itself is ``scripts.git_read.run``'s token now; the caller owns the rest.
    assert tuple(argv) == ("ls-files", "-z", "--full-name"), "the git argv is not fixed"
    # No shell: ``scripts.git_read.run`` takes no ``shell`` parameter at all, so the
    # only keywords this call may carry are that signature's own - there is nothing
    # here to hand the argv to, which is what the old ``shell=True`` guard meant.
    assert set(kwargs) <= {"cwd", "timeout", "safe_directory"}, (
        "the git seam took a keyword outside its own argv-only signature")


def test_tracked_paths_fails_closed_when_git_is_missing_or_refuses(tmp_path, monkeypatch):
    kb_root = tmp_path / ".thoughtmachine" / "knowledge"

    def missing(argv, **kwargs):
        raise GIT_READ.GitUnavailableError("the git binary is not installed")

    monkeypatch.setattr(GIT_READ, "run", missing)
    with pytest.raises(RATCHET.TrackedPathsError) as no_git:
        RATCHET.tracked_paths(kb_root)  # lister omitted: the real seam, faked
    assert kb_root.as_posix() in str(no_git.value), "the failure does not name the cwd"

    def refuses(argv, **kwargs):
        return GIT_READ.GitResult(
            returncode=128,
            stdout="",
            stderr="fatal: not a git repository",
            argv=("git", *argv),
        )

    monkeypatch.setattr(GIT_READ, "run", refuses)
    with pytest.raises(RATCHET.TrackedPathsError) as refused:
        RATCHET.tracked_paths(kb_root)
    assert kb_root.as_posix() in str(refused.value), "the failure does not name the cwd"
    assert "128" in str(refused.value), "git's exit status is not reported"


def test_evaluate_reads_the_union_of_both_halves(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "project/tracked.md", _body(100))
    _write(kb, "personal/local.md", _body(50))
    _write(kb, "personal/grown-locally.md", _body(90))

    result = RATCHET.evaluate(kb, _baseline({"project/tracked.md": 100}),
                              local=_baseline({"personal/local.md": 50,
                                               "personal/grown-locally.md": 60}))
    assert result["status"] == "measured"
    assert result["baseline_entries"] == 3, "the union of both halves is not policed"
    # A ceiling that lives only in the local half still bites.
    assert _kinds(result["findings"]) == {"personal/grown-locally.md": "grown"}
    assert result["advisory_count"] == 0


def test_a_path_in_both_halves_is_a_min_ceiling_and_an_advisory(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "project/both.md", _body(120))

    tracked_tighter = RATCHET.evaluate(kb, _baseline({"project/both.md": 100}),
                                       local=_baseline({"project/both.md": 200}))
    assert [finding["kind"] for finding in tracked_tighter["findings"]] == ["grown"]
    assert tracked_tighter["findings"][0]["ceiling"] == 100
    # A conflict is an ADVISORY, never an error: two records for one file is a
    # bookkeeping problem, and only min() may fail the guard.
    conflict = [item for item in tracked_tighter["advisories"] if item["kind"] == "conflict"]
    assert len(conflict) == 1
    assert (conflict[0]["tracked"], conflict[0]["local"], conflict[0]["ceiling"]) == (100, 200, 100)

    # The other direction: LOCAL tighter, and then it is the local number that bites.
    local_tighter = RATCHET.evaluate(kb, _baseline({"project/both.md": 200}),
                                     local=_baseline({"project/both.md": 100}))
    assert [finding["ceiling"] for finding in local_tighter["findings"]] == [100], (
        "a conflict relaxed a guard")

    # min() never relaxes: 120 bytes fits under both, so nothing fails - and the
    # disagreement is still reported rather than silently resolved.
    fitting = RATCHET.evaluate(kb, _baseline({"project/both.md": 400}),
                               local=_baseline({"project/both.md": 300}))
    assert fitting["finding_count"] == 0
    assert sorted(item["kind"] for item in fitting["advisories"]) == ["conflict", "shrunk"]
    assert [item["ceiling"] for item in fitting["advisories"] if item["kind"] == "conflict"] == [300]


def test_a_missing_local_half_is_empty_not_an_error(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "project/a.md", _body(10))
    local_path = RATCHET.local_baseline_path(kb)
    assert not local_path.exists()

    payload, warnings = RATCHET.load_baseline(local_path)
    assert payload is None and warnings == [], "an absent local half is not a warning"
    assert not local_path.exists(), "reading conjured a local baseline"

    result = RATCHET.evaluate(kb, _baseline({"project/a.md": 10}), local=payload)
    assert (result["finding_count"], result["advisory_count"]) == (0, 0)
    assert result["baseline_entries"] == 1


def test_record_without_local_is_byte_identical_to_before(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "project/added.md", _body(30))
    _write(kb, "personal/lowered.md", _body(60))
    _write(kb, "personal/grown.md", _body(200))
    baseline = _baseline({"personal/lowered.md": 100, "personal/grown.md": 50,
                          "project/split-away.md": 999})

    plain = RATCHET.record(kb, baseline, now="2026-01-01T00:00:00+00:00")
    explicit = RATCHET.record(kb, baseline, local=None, now="2026-01-01T00:00:00+00:00")

    # Omitting ``local`` is the unchanged path: same keys, same values, same text.
    assert plain == explicit
    assert set(plain) == {"payload", "added", "lowered", "held", "raised", "refused", "absent",
                          "carried", "carried_count", "dropped", "dropped_count", "warnings"}
    assert RATCHET.dump(plain["payload"]) == RATCHET.dump(explicit["payload"])
    # ...with every behaviour it already had, still in place.
    assert [item["path"] for item in plain["added"]] == ["project/added.md"]
    assert [item["path"] for item in plain["lowered"]] == ["personal/lowered.md"]
    assert [item["path"] for item in plain["refused"]] == ["personal/grown.md"]
    assert plain["carried"] == ["project/split-away.md"] and plain["carried_count"] == 1
    assert plain["dropped"] == [] and plain["dropped_count"] == 0


def test_record_does_not_adopt_a_path_the_local_half_holds(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "project/tracked.md", _body(40))
    _write(kb, "personal/local-only.md", _body(50))
    _write(kb, "project/new.md", _body(60))
    tracked = _baseline({})
    local = _baseline({"personal/local-only.md": 50})

    told = RATCHET.record(kb, tracked, local=local, now="2026-01-01T00:00:00+00:00")
    assert "personal/local-only.md" not in told["payload"]["files"], (
        "the tracked half stole an entry the local half holds")
    assert [item["path"] for item in told["added"]] == ["project/new.md", "project/tracked.md"]

    # Untold, the module cannot know custody and must not guess it: routing is the
    # CALLER's decision, so the old adopt-everything behaviour stands untouched.
    untold = RATCHET.record(kb, tracked, now="2026-01-01T00:00:00+00:00")
    assert "personal/local-only.md" in untold["payload"]["files"]
    assert len(untold["added"]) == 3


@pytest.mark.parametrize("drop_absent", [False, True])
def test_a_local_half_does_not_disturb_carrying_or_dropping(tmp_path, drop_absent):
    kb = tmp_path / "kb"
    _write(kb, "project/kept.md", _body(10))
    _write(kb, "personal/local-only.md", _body(50))
    tracked = _baseline({"project/split-away.md": 999, "project/kept.md": 10})
    local = _baseline({"personal/local-only.md": 50})

    outcome = RATCHET.record(kb, tracked, local=local, drop_absent=drop_absent,
                             now="2026-01-01T00:00:00+00:00")

    # ``absent`` is filled in BOTH modes; only carried/dropped say what happened.
    assert [item["path"] for item in outcome["absent"]] == ["project/split-away.md"]
    assert outcome["carried"] == ([] if drop_absent else ["project/split-away.md"])
    assert outcome["dropped"] == (["project/split-away.md"] if drop_absent else [])
    assert outcome["carried_count"] == len(outcome["carried"])
    assert outcome["dropped_count"] == len(outcome["dropped"])
    assert "personal/local-only.md" not in outcome["payload"]["files"]


def test_an_unchanged_tree_keeps_its_stamp_with_a_local_half_in_play(tmp_path):
    """The unchanged-tree branch, reached WITH a local half: no churn, no shadowing."""
    kb = tmp_path / "kb"
    _write(kb, "project/a.md", _body(20))
    _write(kb, "personal/local-only.md", _body(50))
    tracked = _baseline({"project/a.md": 20})
    local = _baseline({"personal/local-only.md": 50})

    outcome = RATCHET.record(kb, tracked, local=local, now="2026-06-06T06:06:06+00:00")
    # Nothing changed, so the stamp must not move...
    assert outcome["payload"]["recorded_at"] == "2026-01-01T00:00:00+00:00"
    assert RATCHET.dump(outcome["payload"]) == RATCHET.dump(tracked)
    # ...and the kept-stamp path must not have borrowed ``carried`` as scratch: a
    # string's length used to answer ``carried_count``, which is a real shipped bug.
    assert outcome["carried"] == [] and outcome["carried_count"] == 0
    assert outcome["payload"]["files"] == {"project/a.md": 20}


def test_recording_never_writes_or_conjures_the_local_half(tmp_path):
    kb = tmp_path / "kb"
    _write(kb, "personal/local-only.md", _body(50))
    local_path = RATCHET.local_baseline_path(kb)
    local = _baseline({})

    outcome = RATCHET.record(kb, _baseline({}), local=local, now="2026-01-01T00:00:00+00:00")

    assert outcome["payload"]["files"] == {"personal/local-only.md": 50}
    assert not local_path.exists(), "record conjured a local baseline file"
    assert local == _baseline({}), "record mutated the local payload it was handed"


def test_an_injected_lister_routes_each_path_into_the_right_half(tmp_path):
    """End to end: the lister decides custody, and the union is what gets policed."""
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    _write(kb, "project/tracked.md", _body(40))
    _write(kb, "personal/gitignored.md", _body(50))

    tracked_keys = RATCHET.tracked_paths(
        kb, lister=lambda cwd: [".thoughtmachine/knowledge/project/tracked.md"])
    assert tracked_keys == ["project/tracked.md"]

    sizes, _ = RATCHET.scan(kb)
    local_half = _baseline({rel: sizes[rel]["bytes"] for rel in sizes
                            if rel not in tracked_keys})
    tracked_half = RATCHET.record(kb, _baseline({}), local=local_half,
                                  now="2026-01-01T00:00:00+00:00")["payload"]

    assert list(tracked_half["files"]) == ["project/tracked.md"], (
        "the tracked half adopted a document git does not carry")
    assert sorted(local_half["files"]) == ["personal/gitignored.md"]
    # Nothing wrote the local half; the caller owns that file.
    assert not RATCHET.local_baseline_path(kb).exists()

    # Reading both halves back is the union: two ceilings, no findings, no conflicts.
    union = RATCHET.evaluate(kb, tracked_half, local=local_half)
    assert union["baseline_entries"] == 2
    assert (union["finding_count"], union["advisory_count"]) == (0, 0)

