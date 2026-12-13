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
    assert "--ratchet-record" in advisory["message"]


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
    record_argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record"]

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
    record_argv = ["--kb-root", str(kb_root), "--baseline", str(baseline_path), "--ratchet-record"]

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
    record_argv = ["--kb-root", str(kb), "--baseline", str(baseline_path), "--ratchet-record"]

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
# the two disagree: development_guides.md 68,392 (main) vs 63,067 (here),
# and operator_observations.md 156,114 (main, exactly its ceiling) vs 162,451 (here).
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
    # The KB split has not reached these three. Each still carries the content the
    # baseline recorded plus the sections added since, and none has been re-recorded
    # because re-recording is a deliberate act, not a way to go green.
    "project/PRIORITIES.md": 144_173,
    "project/development_guides.md": 68_392,
    "project/operator_observations.md": 162_451,
}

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
    result = RATCHET.evaluate(REAL_KB_ROOT, payload)
    assert result["status"] == "measured", result
    if result["measured"] == 0:
        pytest.skip(f"no markdown under {REAL_KB_ROOT} - nothing to ratchet")

    # The whole study in one line: no ceiling may be a stranger to this test.
    assert result["baseline_entries"] == len(payload["files"])

    today = dt.date.today()
    assert today <= DECLARED_KB_OVERAGE_UNTIL, (
        f"DECLARED_KB_OVERAGE expired on {DECLARED_KB_OVERAGE_UNTIL.isoformat()} and "
        f"{len(DECLARED_KB_OVERAGE)} KB file(s) are still over their ceilings "
        f"(today is {today.isoformat()}). Pay the debt, or re-declare with a fresh date "
        f"AND a note saying what was tried - a deadline that can be moved is not one.")

    undeclared = [f for f in result["findings"] if f["path"] not in DECLARED_KB_OVERAGE]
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

