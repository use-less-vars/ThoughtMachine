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
Every test works in ``tmp_path``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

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
    _write(kb, "mid.md", _body(20000))  # over the legacy 16384, under 65536

    outcome = RATCHET.record(kb, {"version": 1, "free_bytes": 16384, "files": {}},
                             now="2026-01-01T00:00:00+00:00")
    assert "mid.md" not in outcome["payload"]["files"]
    assert [item["path"] for item in outcome["refused"]] == ["mid.md"]
    assert outcome["refused"][0]["ceiling"] == 16384




def test_dump_keeps_a_legacy_free_bytes_pin_and_its_tighter_limit(tmp_path):
    """Re-recording must not shed a pinned limit, and dump() is where it would be lost."""
    kb = tmp_path / "kb"
    _write(kb, "small.md", _body(20))
    _write(kb, "mid.md", _body(20000))  # free under 65536, refused under a pinned 16384
    path = tmp_path / "kb_size_baseline.json"
    path.write_text(json.dumps({"version": 1, "recorded_at": "2026-01-01T00:00:00+00:00",
                                "free_bytes": 16384, "files": {}}), encoding="utf-8")

    legacy, warnings = RATCHET.load_baseline(path)
    assert warnings == [] and legacy["free_bytes"] == 16384
    outcome = RATCHET.record(kb, legacy, now="2026-02-02T00:00:00+00:00")
    assert [item["path"] for item in outcome["refused"]] == ["mid.md"]
    path.write_text(RATCHET.dump(outcome["payload"]), encoding="utf-8")

    reloaded, warnings = RATCHET.load_baseline(path)
    assert warnings == []
    assert reloaded["free_bytes"] == 16384, "dump() dropped the pinned admission limit"
    assert "mid.md" not in reloaded["files"]
    verdict = RATCHET.evaluate(kb, reloaded, max_new=reloaded["free_bytes"])
    assert verdict["max_new"] == 16384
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

