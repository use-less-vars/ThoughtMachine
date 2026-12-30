"""Mutation guard for scripts/contract_path_tripwire.py.

That script turns ``docs/CONTRACTS.md`` into a machine-readable census of every
contract's fulfilment PATH SET and gates a pull-request diff against it: when a
diff changes a file a contract names as a fulfilment path, the diff must also
carry a RECEIPT (an evidence file in the same diff) or an explicit UNAFFECTED
declaration. Three properties make the gate worth having, and each has a case
here that goes red when the property is broken:

  * the census must read the SHIPPED ledger -- a path set that silently came
    back empty gates nothing, so Contract 9 on the real tree is pinned down:
    the path set, its three coverage receipts, a resolved symbol, the
    mapped-file index (case 1);
  * the gate must FAIL an unaccounted change, and must not be able to go
    vacuous: an invented path in the ledger is caught too, so "no hits" can
    never be an accident of an empty map (cases 2, 4, 5);
  * "could not measure" is EXIT 2 -- never a pass. Unlike
    ``scripts/verify_doc_citations.py`` this gate has no always-on document to
    fall back to, so an uncomputable diff is reported, not swallowed (case 6).
    The receipt it writes is deterministic and carries no timestamp, because a
    tracked/leftover receipt must never be able to answer for a later diff
    (case 7).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "contract_path_tripwire.py"


def _load_script():
    """Import scripts/contract_path_tripwire.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location("contract_path_tripwire_under_test",
                                                 SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


TRIPWIRE = _load_script()

#: The three mutation-proof tests Contract 9 of the shipped ledger cites.
CONTRACT_9_RECEIPTS = [
    "tests/test_credential_contract_holes.py",
    "tests/test_credential_grain_seam.py",
    "tests/test_host_solver_credentials.py",
]

#: The keys a check receipt carries. Asserted as an exact set: a timestamp
#: added later would make two identical diffs write two different receipts.
RECEIPT_KEYS = {
    "tool", "schema", "mode", "base", "head", "diff_digest", "changed_paths",
    "changed_mapped_files", "declarations", "unmeasured_reason", "result",
}


def _make_root(tmp_path, extra_ledger=""):
    """A tiny stand-in tree: one contract row, one gate, one test."""
    root = tmp_path / "root"
    (root / "docs").mkdir(parents=True)
    (root / "pkg").mkdir()
    (root / "tests").mkdir()
    (root / "docs" / "CONTRACTS.md").write_text(
        "# Contracts\n"
        "\n"
        "## Contract 1: the gate decides\n"
        "\n"
        "**Enforcement site:** `pkg/gate.py::decide`\n"
        "\n"
        "**Mutation-proof test:** `tests/test_gate.py`\n"
        + extra_ledger,
        encoding="utf-8",
    )
    (root / "pkg" / "gate.py").write_text("def decide():\n    return True\n",
                                          encoding="utf-8")
    (root / "tests" / "test_gate.py").write_text("def test_decide():\n    assert True\n",
                                                 encoding="utf-8")
    return root


def _pr_block(contract, status, **fields):
    """One declaration block in the documented PR-body grammar."""
    lines = ["<!-- contract-path-tripwire-begin",
             f"contract: {contract}",
             f"status: {status}"]
    lines += [f"{key}: {value}" for key, value in fields.items()]
    lines.append("contract-path-tripwire-end -->")
    return "\n".join(lines)


def _receipt(tmp_path, name="receipt.json"):
    path = tmp_path / name
    return path


def _run(base, root, changed, receipt_path=None, **kwargs):
    return TRIPWIRE.run_check(base, root=root, changed=changed,
                              receipt_path=receipt_path, **kwargs)


def test_the_census_reads_contract_9_off_the_real_ledger():
    census = TRIPWIRE.build_census(REPO_ROOT)

    assert census["tool"] == "contract_path_tripwire"
    assert census["schema"] == 1
    assert census["mode"] == "census"
    # 11 ledger rows (the ledger has no Contract 4) + the 2 indicators.
    # Contract 11 joined the ledger in #914; Contract 12 joined it in the bounded-sync row PR.
    assert len(census["entries"]) == 13
    # The blast radius of FAIL-unscoped-declaration, in one number: every entry
    # whose path set names more than one file (all rows but C2 and C7).
    assert census["multi_path_entries"] == 11

    by_id = {entry["id"]: entry for entry in census["entries"]}
    assert sorted(by_id) == ["B1", "B2", "C1", "C10", "C11", "C12", "C2", "C3",
                             "C5", "C6", "C7", "C8", "C9"]

    c9 = by_id["C9"]
    assert c9["kind"] == "contract"
    assert "thoughtmachine/host_port.py" in c9["path_set"]
    assert c9["path_set"] == sorted(c9["path_set"])
    assert c9["coverage_receipt"] == CONTRACT_9_RECEIPTS
    assert c9["missing_paths"] == []
    assert c9["unresolved_symbols"] == []

    symbols = {(s["path"], s["symbol"]): s for s in c9["symbols"]}
    credential_names = symbols[("thoughtmachine/host_port.py", "_credential_names")]
    assert credential_names["resolved"] is True
    assert credential_names["lines"][0] > 0

    # The index the gate actually gates on: a fulfilment path maps to the
    # entries that name it, and every mapped path is sorted.
    assert "C9" in census["mapped_files"]["thoughtmachine/host_port.py"]
    assert census["mapped_files"] == {path: sorted(ids) for path, ids
                                      in sorted(census["mapped_files"].items())}
    # A cited test file is evidence, not a fulfilment path: it is not mapped.
    assert "tests/test_credential_grain_seam.py" not in census["mapped_files"]


def test_a_changed_mapped_file_with_no_declaration_fails(tmp_path):
    root = _make_root(tmp_path)
    receipt_path = _receipt(tmp_path)

    assert _run("BASE", root, ["pkg/gate.py"], receipt_path) == 1

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "fail"
    assert [(row["path"], row["verdict"]) for row in payload["changed_mapped_files"]] \
        == [("pkg/gate.py", TRIPWIRE.FAIL_UNACCOUNTED)]
    assert payload["changed_mapped_files"][0]["entries"] == ["C1"]


def test_an_unaffected_declaration_passes_the_gate(tmp_path):
    root = _make_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "unaffected", reason="docstring-only edit; no behaviour change")

    assert _run("BASE", root, ["pkg/gate.py"], receipt_path,
                declarations_texts=(body,)) == 0

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "pass"
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.PASS_UNAFFECTED]


def test_a_diff_that_touches_no_mapped_file_passes(tmp_path):
    root = _make_root(tmp_path)
    receipt_path = _receipt(tmp_path)

    assert _run("BASE", root, ["pkg/other.py", "README.md"], receipt_path) == 0

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "pass"
    assert payload["changed_mapped_files"] == []
    assert payload["changed_paths"] == ["README.md", "pkg/other.py"]


def test_a_ledger_row_with_an_invented_path_is_still_caught(tmp_path):
    # Guard of the guard: the gate must not be able to go vacuous. A row naming
    # a file no census would have discovered on its own is exactly the case an
    # empty/failed map would report as "nothing to declare".
    root = _make_root(
        tmp_path,
        extra_ledger=""
        "\n"
        "## Contract 2: a row whose fulfilment file was invented\n"
        "\n"
        "**Enforcement site:** `pkg/ghost.py::phantom`\n"
        "\n"
        "**Mutation-proof test:** `tests/test_ghost.py`\n",
    )
    census = TRIPWIRE.build_census(root)
    by_id = {entry["id"]: entry for entry in census["entries"]}
    assert by_id["C2"]["missing_paths"], "the invented path must be reported missing"
    assert "pkg/ghost.py" in by_id["C2"]["path_set"]
    assert census["mapped_files"]["pkg/ghost.py"] == ["C2"]

    receipt_path = _receipt(tmp_path)
    assert _run("BASE", root, ["pkg/ghost.py"], receipt_path) == 1
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.FAIL_UNACCOUNTED]


def test_an_affected_receipt_outside_the_diff_fails(tmp_path):
    root = _make_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "affected", receipt="tests/test_gate.py")

    # tests/test_gate.py is the cited receipt, but THIS diff did not touch it.
    assert _run("BASE", root, ["pkg/gate.py"], receipt_path,
                declarations_texts=(body,)) == 1
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.FAIL_RECEIPT_NOT_IN_DIFF]

    # The same declaration PASSES once the receipt really is in the diff.
    assert _run("BASE", root, ["pkg/gate.py", "tests/test_gate.py"],
                _receipt(tmp_path, "r2.json"), declarations_texts=(body,)) == 0


def test_a_malformed_declaration_fails_even_when_it_matches_nothing(tmp_path):
    root = _make_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    # 'unaffected' with no reason is malformed; it names C1, so it is the
    # declaration the author wrote for the changed mapped file.
    body = _pr_block("C1", "unaffected")

    assert _run("BASE", root, ["pkg/gate.py"], receipt_path,
                declarations_texts=(body,)) == 1
    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.FAIL_MALFORMED]
    assert payload["declarations"][0]["malformed"]


def test_could_not_measure_is_exit_2_never_a_pass(tmp_path):
    root = _make_root(tmp_path)

    # No injectable diff and no measurable one (no git, or an unresolvable base).
    assert _run("BASE", root, None) == 2
    # A blank base is "nothing was measured", and never a pass.
    assert _run("", root, ["pkg/gate.py"]) == 2
    # Usage errors exit 2 as well.
    assert TRIPWIRE.main(["--check", "--base", ""]) == 2
    assert TRIPWIRE.main(["--check", "--base", "BASE", "--nonsense"]) == 2
    assert TRIPWIRE.main([]) == 2


def test_the_receipt_records_the_diff_and_is_deterministic(tmp_path):
    root = _make_root(tmp_path)
    first = _receipt(tmp_path, "first.json")
    second = _receipt(tmp_path, "second.json")
    changed = ["pkg/gate.py", "README.md"]
    body = _pr_block("C1", "unaffected", reason="no behaviour change")

    assert _run("BASE", root, changed, first, declarations_texts=(body,)) == 0
    assert _run("BASE", root, changed, second, declarations_texts=(body,)) == 0

    text_first = first.read_text(encoding="utf-8")
    assert text_first == second.read_text(encoding="utf-8")

    payload = json.loads(text_first)
    assert set(payload) == RECEIPT_KEYS
    assert payload["tool"] == "contract_path_tripwire"
    assert payload["mode"] == "check"
    assert payload["base"] == "BASE"
    assert payload["head"] == "HEAD"
    assert payload["unmeasured_reason"] is None
    assert payload["changed_paths"] == ["README.md", "pkg/gate.py"]
    assert payload["diff_digest"] == hashlib.sha256(
        "\n".join(["README.md", "pkg/gate.py"]).encode("utf-8")).hexdigest()
    assert payload["result"] == "pass"
    assert payload["changed_mapped_files"][0]["path"] == "pkg/gate.py"
    # A receipt can be matched to the diff it describes without the diff.
    assert text_first.endswith("\n")
    assert text_first == json.dumps(payload, sort_keys=True, indent=2) + "\n"


# --- FAIL-unscoped-declaration -------------------------------------------------
#
# A ``file:``-less ``unaffected`` declaration matches EVERY changed path of the
# entry it names, so on an entry that maps more than one changed mapped path the
# single reason gets printed as the justification for a file it was not written
# about. The gate refuses that instead of reporting it as accounted for.

TWO_PATHS = ["pkg/gate.py", "pkg/gate2.py"]


def _make_multi_root(tmp_path):
    """A stand-in tree whose ONE contract row names TWO enforcement files.

    Contract 1 maps ``pkg/gate.py`` AND ``pkg/gate2.py``, so a diff touching both
    leaves one entry covering two changed mapped paths -- the shape
    ``FAIL-unscoped-declaration`` exists for.
    """
    root = tmp_path / "multi"
    (root / "docs").mkdir(parents=True)
    (root / "pkg").mkdir()
    (root / "tests").mkdir()
    (root / "docs" / "CONTRACTS.md").write_text(
        "# Contracts\n"
        "\n"
        "## Contract 1: the gate decides\n"
        "\n"
        "**Enforcement sites:** `pkg/gate.py::decide`, `pkg/gate2.py::decide2`\n"
        "\n"
        "**Mutation-proof test:** `tests/test_gate.py`\n",
        encoding="utf-8",
    )
    (root / "pkg" / "gate.py").write_text("def decide():\n    return True\n",
                                          encoding="utf-8")
    (root / "pkg" / "gate2.py").write_text("def decide2():\n    return True\n",
                                           encoding="utf-8")
    (root / "tests" / "test_gate.py").write_text("def test_decide():\n    assert True\n",
                                                 encoding="utf-8")
    return root


def test_a_file_less_unaffected_declaration_fails_on_a_multi_path_entry(tmp_path):
    root = _make_multi_root(tmp_path)
    census = TRIPWIRE.build_census(root)
    assert census["mapped_files"]["pkg/gate.py"] == ["C1"]
    assert census["mapped_files"]["pkg/gate2.py"] == ["C1"]
    assert census["multi_path_entries"] == 1

    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "unaffected", reason="the only hunk is in pkg/gate.py")
    assert _run("BASE", root, TWO_PATHS, receipt_path, declarations_texts=(body,)) == 1

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "fail"
    rows = payload["changed_mapped_files"]
    assert [row["path"] for row in rows] == TWO_PATHS
    # BOTH paths are refused: the second must not be reported as accounted for by
    # a reason written about the first.
    assert [row["verdict"] for row in rows] == [TRIPWIRE.FAIL_UNSCOPED_DECLARATION] * 2
    for row, judged in zip(rows, TWO_PATHS):
        detail = row["detail"]
        # The refusal names the entry, BOTH changed mapped paths it would answer
        # for, the path being judged and the remedy.
        assert "pkg/gate.py" in detail and "pkg/gate2.py" in detail
        assert f"judging {judged}" in detail
        assert f"file: {judged}" in detail
        assert row["declaration"] == "C1"


def test_one_file_scoped_unaffected_declaration_per_changed_path_passes(tmp_path):
    root = _make_multi_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    body = "\n\n".join([
        _pr_block("C1", "unaffected", file="pkg/gate.py", reason="docstring-only edit"),
        _pr_block("C1", "unaffected", file="pkg/gate2.py", reason="docstring-only edit"),
    ])

    assert _run("BASE", root, TWO_PATHS, receipt_path, declarations_texts=(body,)) == 0

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "pass"
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.PASS_UNAFFECTED] * 2


def test_a_file_less_unaffected_declaration_still_passes_on_one_changed_path(tmp_path):
    # The count is over THIS run's changed mapped paths, never over the census:
    # an entry with several census paths and ONE changed path is unambiguous, so
    # today's behaviour stands.
    root = _make_multi_root(tmp_path)
    census = TRIPWIRE.build_census(root)
    assert len(census["mapped_files"]) == 2

    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "unaffected", reason="docstring-only edit")
    assert _run("BASE", root, ["pkg/gate.py"], receipt_path,
                declarations_texts=(body,)) == 0

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "pass"
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.PASS_UNAFFECTED]


def test_an_affected_declaration_needs_no_file_scope_on_a_multi_path_entry(tmp_path):
    # An ``affected`` declaration answers for the whole entry with a receipt,
    # which is the same claim whatever the number of changed files.
    root = _make_multi_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "affected", receipt="tests/test_gate.py")
    changed = TWO_PATHS + ["tests/test_gate.py"]

    assert _run("BASE", root, changed, receipt_path,
                declarations_texts=(body,)) == 0

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert payload["result"] == "pass"
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.PASS_RECEIPT] * 2


def test_a_malformed_declaration_outranks_the_unscoped_verdict(tmp_path):
    # First match wins, and validation is first: a broken block stays a broken
    # block on a multi-path entry rather than turning into the new verdict.
    root = _make_multi_root(tmp_path)
    receipt_path = _receipt(tmp_path)
    body = _pr_block("C1", "unaffected")  # no reason: malformed

    assert _run("BASE", root, TWO_PATHS, receipt_path, declarations_texts=(body,)) == 1

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert [row["verdict"] for row in payload["changed_mapped_files"]] \
        == [TRIPWIRE.FAIL_MALFORMED] * 2


def test_the_real_ledger_no_longer_mis_attributes_an_agent_reason(tmp_path):
    # The observed seam output printed ``PASS-unaffected agent/core/tool_executor.py
    # -- declared unaffected: the only hunk in agent/core/agent.py is line 2559``:
    # one file's reason reported as the justification for another. Contract 9
    # maps both, so a file-less ''unaffected'' declaration on it must now be
    # refused for BOTH rows.
    census = TRIPWIRE.build_census(REPO_ROOT)
    assert census["mapped_files"]["agent/core/agent.py"] == ["C9"]
    assert "C9" in census["mapped_files"]["agent/core/tool_executor.py"]

    body = _pr_block("C9", "unaffected",
                     reason="the only hunk in agent/core/agent.py is line 2559")
    changed = ["agent/core/agent.py", "agent/core/tool_executor.py"]
    receipt_path = _receipt(tmp_path)

    assert _run("2f089e7a", REPO_ROOT, changed, receipt_path,
                declarations_texts=(body,)) == 1

    payload = json.loads(receipt_path.read_text(encoding="utf-8"))
    rows = payload["changed_mapped_files"]
    assert [row["path"] for row in rows] == changed
    assert [row["verdict"] for row in rows] == [TRIPWIRE.FAIL_UNSCOPED_DECLARATION] * 2
    assert "judging agent/core/tool_executor.py" in rows[1]["detail"]

