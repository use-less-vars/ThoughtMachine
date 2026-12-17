"""Tests for ``scripts/kb_split_md.py``.

Fixture/property based on purpose: NOTHING here reads the real (299 KB)
``.thoughtmachine/knowledge/personal/lessons_learned.md``. Every case builds a
throw-away mini knowledge base under ``tmp_path`` with the same shape
(``<tmp>/.thoughtmachine/knowledge/personal/<file>.md``) so the tool's own path
derivation (kb root, archive dir, backup dir) is exercised for real.
"""

from __future__ import annotations

import copy
import importlib.util
import inspect
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SCRIPT = REPO_ROOT / "scripts" / "kb_split_md.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("kb_split_md_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their defining module through sys.modules, so the
    # module must be registered before exec_module runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_module()


# ---------------------------------------------------------------------------
# fixtures / corpora
# ---------------------------------------------------------------------------


def make_kb(tmp_path: Path, text: str, name: str = "big.md"):
    """Build ``<tmp>/.thoughtmachine/knowledge/personal/<name>`` and return it."""
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    tier = kb / "personal"
    tier.mkdir(parents=True, exist_ok=True)
    target = tier / name
    target.write_bytes(text.encode("utf-8"))
    return kb, target


def corpus(
    preamble: bool = True,
    n_blocks: int = 5,
    body: str = "x" * 60,
    dated: bool = True,
):
    """A synthetic KB file: optional preamble + whole ``## `` blocks."""
    parts = []
    if preamble:
        parts.append("---\ntier: 0\ntitle: synthetic\n---\n# Title\n\nintro prose\n\n")
    for index in range(n_blocks):
        if dated:
            heading = f"## 2026-11-{index + 1:02d} - entry {index}"
        else:
            heading = f"## Gen {index} entry"
        parts.append(f"{heading}\n{body}\n")
    return "".join(parts)


CORPORA = {
    "preamble+5": corpus(True, 5),
    "no-preamble+5": corpus(False, 5),
    "preamble+1": corpus(True, 1),
    "preamble+0": corpus(True, 0),
    "no-preamble+0": corpus(False, 0),
    "tiny-blocks": corpus(True, 7, body="Z"),
    "undated-blocks": corpus(True, 4, dated=False),
    "empty-body-blocks": corpus(True, 3, body=""),
}

BUDGETS = [1, 40, 120, 400, 900, 4000, 10**9]

#: Budget for the 6-block corpus where the cases below need a REAL 4-moved /
#: 2-kept split. ``--target-bytes`` is a ceiling for the whole new live file,
#: pointer line included, and this corpus's pointer line is ~247 B (the line names
#: the archive, the block count and the byte count), so the smallest workable
#: budget is 472 B -- and 474 B with ``--suffix 2``, whose archive name is two
#: characters longer. Above 556 B a third block fits and the split is 3/3. 500 B
#: is inside that measured window (474..556) with room on both sides.
SPLIT_BUDGET = 500


def tree_state(root: Path):
    """Sorted relative path -> size map, for before/after comparisons."""
    return {
        str(path.relative_to(root)): path.stat().st_size
        for path in sorted(root.rglob("*"))
    }


# ---------------------------------------------------------------------------
# (a) the one rule: reassembly is byte-exact, and there is only one rule
# ---------------------------------------------------------------------------


def test_single_rule_is_the_imported_one():
    """No local re-implementation: the rule is tools.knowledge_base's own."""
    from tools.knowledge_base import _kb_split_blocks

    assert mod._kb_split_blocks is _kb_split_blocks
    assert mod.SPLITTER_ORIGIN == "tools.knowledge_base._kb_split_blocks"


@pytest.mark.parametrize("name", sorted(CORPORA))
def test_splitter_reassembly_is_byte_exact(name):
    text = CORPORA[name]
    preamble, blocks = mod.split_blocks(text)
    assert preamble + "".join(block for _heading, block in blocks) == text


@pytest.mark.parametrize("name", sorted(CORPORA))
@pytest.mark.parametrize("budget", BUDGETS)
def test_plan_invariants_across_corpora_and_budgets(tmp_path, name, budget):
    """Whatever the budget, a plan keeps the preamble, keeps whole blocks, keeps a
    contiguous NEWEST suffix and reassembles byte-for-byte."""
    text = CORPORA[name]
    _kb, target = make_kb(tmp_path, text)
    original = text.encode("utf-8")

    plan = mod.compute_plan(target, target_bytes=budget)

    assert plan.preamble == mod.split_blocks(text)[0]
    assert original.startswith(plan.preamble.encode("utf-8"))
    # blocks are contiguous and in order: moved is a prefix, kept is a suffix
    assert plan.blocks[: plan.split_index] == plan.moved_blocks
    assert plan.blocks[plan.split_index :] == plan.kept_blocks
    # nothing is lost or duplicated
    assert (plan.preamble + plan.moved_text + plan.kept_text).encode() == original
    # the budget is honoured whenever anything is kept at all
    if plan.kept_blocks:
        assert plan.live_bytes <= budget
    else:
        # worst case: the budget cannot even hold the newest block -> nothing
        # kept, and the guard refuses (never a half-block, never an empty live file)
        assert mod.preflight_problems(plan)


@pytest.mark.parametrize("name", sorted(CORPORA))
def test_manifest_and_prover_roundtrip_in_memory(tmp_path, name):
    text = CORPORA[name]
    _kb, target = make_kb(tmp_path, text)
    # 500, not 200: 200 B no longer buys a kept block for most of these corpora
    # once the pointer line's own span (~247 B) is reserved inside the budget, and
    # a skip here would hide that instead of testing it (the sweep covers the
    # refusal side).
    plan = mod.compute_plan(target, target_bytes=SPLIT_BUDGET)
    if not plan.kept_blocks:
        pytest.skip("budget too small for this corpus; covered by the sweep")
    manifest = mod.build_manifest(plan)

    # the manifest covers every block exactly once, in order, with real offsets
    assert [block["index"] for block in manifest["blocks"]] == list(
        range(len(manifest["blocks"]))
    )
    offset = manifest["preamble_length"]
    for block in manifest["blocks"]:
        assert block["offset"] == offset
        offset += block["length"]
    assert offset == manifest["original_bytes"]
    assert manifest["moved_blocks"] + manifest["kept_blocks"] == manifest["block_count"]

    live = plan.live_text.encode("utf-8")
    archive = plan.moved_text.encode("utf-8")
    assert mod.reprove(manifest, live, archive) == []
    # and the prover is not vacuous: one flipped byte anywhere fails it
    assert mod.reprove(manifest, live[:-1] + bytes([live[-1] ^ 0xFF]), archive)
    if archive:
        assert mod.reprove(manifest, live, archive[:-1] + bytes([archive[-1] ^ 0xFF]))
    else:
        # nothing moved: the archive must be empty, and a live perturbation fails
        assert archive == b""
        assert mod.reprove(manifest, live + b"x", archive)


# ---------------------------------------------------------------------------
# (a2) ONE walk: the guard and the prover are the same code, not two opinions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CORPORA))
# 340 is added coverage, measured: `no-preamble+5` is the ONLY corpus that splits
# below 400 B (window 332..416). 400 also covers `preamble+5` (387..479 B), and
# `tiny-blocks` / `undated-blocks` / `empty-body-blocks` cannot split at ANY
# budget -- their whole file already fits once the ~247 B pointer is reserved.
@pytest.mark.parametrize("budget", [200, 340, 400, 900])
def test_guard_is_the_prover_plus_plan_guards(tmp_path, name, budget):
    """The guard is not a second opinion: it IS ``plan_guards() + reprove()``.

    The old guard carried its own reassembly walk; when the two drifted, a real
    split that the prover accepted was refused by the guard. Compare the verdicts
    directly, then insist that a real split is silent on both sides.
    """
    _kb, target = make_kb(tmp_path, CORPORA[name])
    plan = mod.compute_plan(target, target_bytes=budget)
    live = plan.live_text.encode("utf-8")
    archive = plan.moved_text.encode("utf-8")
    manifest = mod.build_manifest(plan)

    expected = mod.plan_guards(plan) + mod.reprove(manifest, live, archive)
    assert mod.preflight_problems(plan) == expected

    if plan.moved_blocks and plan.kept_blocks:
        # a genuine split: no guard may complain, on either path
        assert mod.plan_guards(plan) == []
        assert mod.reprove(manifest, live, archive) == []
        assert mod.preflight_problems(plan) == []


def test_there_is_exactly_one_reassembly_walk():
    """Order lives in ``assemble()`` only; both verdicts delegate to it."""
    assert "for block in" in inspect.getsource(mod.assemble)
    for caller in (mod.reprove, mod.preflight_problems):
        source = inspect.getsource(caller)
        assert "assemble(" in source, caller.__name__
        assert "for block in" not in source, caller.__name__


def _split_for_corruption(tmp_path):
    """A 6-block corpus whose budget splits 4 moved / 2 kept (measured)."""
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    plan = mod.compute_plan(target, target_bytes=SPLIT_BUDGET)
    assert plan.split_index == 4
    assert len(plan.moved_blocks) == 4 and len(plan.kept_blocks) == 2
    live = plan.live_text.encode("utf-8")
    archive = plan.moved_text.encode("utf-8")
    manifest = mod.build_manifest(plan)
    # not vacuous: the honest manifest passes both verdicts
    assert mod.reprove(manifest, live, archive) == []
    assert mod.preflight_problems(plan) == []
    return plan, manifest, live, archive


def test_a_corrupted_order_makes_both_the_guard_and_the_prover_fail(tmp_path):
    """Move one block across the live/archive boundary in the manifest only."""
    plan, manifest, live, archive = _split_for_corruption(tmp_path)
    corrupted = copy.deepcopy(manifest)
    boundary = plan.split_index
    corrupted["blocks"][boundary - 1]["destination"] = "live"
    corrupted["blocks"][boundary]["destination"] = "archive"

    proof = mod.reprove(corrupted, live, archive)
    guard = mod.preflight_problems(plan, manifest=corrupted)
    assert proof and guard
    assert bool(proof) == bool(guard)
    # and both are the same walk, so the guard reports the prover's own problems
    assert mod.assemble(corrupted, live, archive)[1] == proof


def test_a_reversed_block_list_makes_both_the_guard_and_the_prover_fail(tmp_path):
    """Order is the proof: reversing the manifest blocks must fail both."""
    _plan, manifest, live, archive = _split_for_corruption(tmp_path)
    reversed_manifest = copy.deepcopy(manifest)
    reversed_manifest["blocks"] = list(reversed(manifest["blocks"]))

    proof = mod.reprove(reversed_manifest, live, archive)
    guard = mod.preflight_problems(_plan, manifest=reversed_manifest)
    assert proof and guard
    assert bool(proof) == bool(guard)


# ---------------------------------------------------------------------------
# (b) dry run writes nothing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CORPORA))
def test_dry_run_creates_no_files(tmp_path, name, capsys):
    _kb, target = make_kb(tmp_path, CORPORA[name])
    before = tree_state(tmp_path)

    code = mod.main([str(target), "--target-bytes", "200"])
    capsys.readouterr()

    assert code in (0, 1)
    assert tree_state(tmp_path) == before, "dry run must not create or touch files"
    assert not (tmp_path / ".thoughtmachine" / "working_docs").exists()
    assert not (
        tmp_path / ".thoughtmachine" / "knowledge" / "_archive" / "personal"
    ).exists()


def test_dry_run_plan_output(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    code = mod.main([str(target), "--target-bytes", str(SPLIT_BUDGET)])
    out = capsys.readouterr().out
    assert code == 0
    assert "DRY RUN" in out
    assert "SIMULATED PROOF : PASS" in out
    assert "files written   : none" in out
    assert mod.SPLITTER_ORIGIN in out


# ---------------------------------------------------------------------------
# (c) apply then verify; verify fails on a single flipped byte in either file
# ---------------------------------------------------------------------------


def _manifest_path(kb: Path, tier: str = "personal"):
    found = sorted((kb / "_archive" / tier).glob("*" + mod.MANIFEST_SUFFIX))
    assert len(found) == 1, f"expected one manifest, found {found}"
    return found[0]


def _archive_for(manifest_path: Path) -> Path:
    return manifest_path.with_name(
        manifest_path.name[: -len(mod.MANIFEST_SUFFIX)] + ".md"
    )


def test_apply_then_verify_then_detect_corruption(tmp_path, capsys):
    text = corpus(True, 6)
    _kb, target = make_kb(tmp_path, text)
    kb = tmp_path / ".thoughtmachine" / "knowledge"

    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    manifest_path = _manifest_path(kb)
    archive = _archive_for(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # the artifacts really are new and the archive is a pure concatenation
    assert archive.is_file()
    archive_bytes = archive.read_bytes()
    # the archive is blocks only: the preamble never leaves the live file
    assert b"intro prose" not in archive_bytes
    assert target.read_bytes().startswith(b"---\ntier: 0\n")
    assert len(archive_bytes) == manifest["moved_bytes"]
    # The live file is preamble + pointer line + kept blocks, and the pointer is
    # INSIDE --target-bytes. Its span is read from the manifest, never hardcoded,
    # and the live file as a whole must stay within the budget.
    pointer_span = len(manifest["pointer"]["line"].encode("utf-8")) + 1
    # (first split: the line sits immediately after the preamble)
    assert manifest["pointer"]["offset"] == manifest["preamble_length"]
    assert len(target.read_bytes()) <= manifest["target_bytes"]
    assert len(target.read_bytes()) == (
        manifest["kept_bytes"] + manifest["preamble_length"] + pointer_span
    )
    assert (
        len(archive_bytes) + len(target.read_bytes()) - pointer_span
        == len(text.encode("utf-8"))
    )

    assert mod.main(["--verify", str(manifest_path)]) == 0

    # flip one byte in the archive
    archive.write_bytes(archive_bytes[:-1] + bytes([archive_bytes[-1] ^ 0xFF]))
    assert mod.main(["--verify", str(manifest_path)]) == mod.EXIT_PROOF_FAILED

    # restore the archive, flip one byte in the live file instead
    archive.write_bytes(archive_bytes)
    assert mod.main(["--verify", str(manifest_path)]) == 0
    live_bytes = target.read_bytes()
    target.write_bytes(live_bytes[:-1] + bytes([live_bytes[-1] ^ 0xFF]))
    assert mod.main(["--verify", str(manifest_path)]) == mod.EXIT_PROOF_FAILED
    capsys.readouterr()


def test_applied_live_file_is_still_a_valid_markdown_partition(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    live = target.read_text(encoding="utf-8")
    assert mod.fence_balanced(live)
    assert mod.has_h2(live)
    preamble, blocks = mod.split_blocks(live)
    assert preamble + "".join(block for _h, block in blocks) == live
    capsys.readouterr()


# ---------------------------------------------------------------------------
# (d) refuse-overwrite: archive, manifest, backup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["archive", "manifest", "backup"])
def test_refuse_overwrite(tmp_path, which, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    kb = tmp_path / ".thoughtmachine" / "knowledge"

    archive, manifest, backup = mod.output_paths(target, kb, mod.today_str(), None)
    victim = {"archive": archive, "manifest": manifest, "backup": backup}[which]
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text("pre-existing\n", encoding="utf-8")

    before_live = target.read_bytes()
    code = mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)])
    capsys.readouterr()

    assert code == mod.EXIT_REFUSED, "an existing artifact must refuse, not overwrite"
    assert target.read_bytes() == before_live
    assert victim.read_text(encoding="utf-8") == "pre-existing\n"
    for path in (archive, manifest, backup):
        if path != victim:
            assert not path.exists(), f"{path} must not be created by a refusal"


def test_suffix_picks_a_different_name(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    archive, _manifest, _backup = mod.output_paths(target, kb, mod.today_str(), None)
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_text("older split\n", encoding="utf-8")
    args = [str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]

    assert mod.main(args) == mod.EXIT_REFUSED
    assert mod.main(args + ["--suffix", "2"]) == 0
    capsys.readouterr()
    assert archive.read_text(encoding="utf-8") == "older split\n"
    assert (archive.parent / f"{target.stem}_{mod.today_str()}-2.md").is_file()
    assert (
        archive.parent / f"{target.stem}_{mod.today_str()}-2{mod.MANIFEST_SUFFIX}"
    ).is_file()


# ---------------------------------------------------------------------------
# (e) idempotence
# ---------------------------------------------------------------------------


def test_second_run_is_a_byte_identical_noop(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    live_sha = mod.sha256_bytes(target.read_bytes())
    before = tree_state(tmp_path)

    code = mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)])
    out = capsys.readouterr().out

    assert code == mod.EXIT_OK, "an already-small file is a genuine no-op (exit 0)"
    assert "NO-OP" in out
    assert mod.sha256_bytes(target.read_bytes()) == live_sha
    assert tree_state(tmp_path) == before, "a no-op must not touch anything"


def test_small_file_is_a_noop_in_dry_run_too(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, "tiny\n")
    before = tree_state(tmp_path)
    assert mod.main([str(target)]) == mod.EXIT_OK
    assert "NO-OP" in capsys.readouterr().out
    assert tree_state(tmp_path) == before


# ---------------------------------------------------------------------------
# (f) pre-flight guard: refuse and write NOTHING when reassembly is not exact
# ---------------------------------------------------------------------------


def test_apply_refuses_when_splitter_drops_a_byte(tmp_path, monkeypatch, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    before_live = target.read_bytes()
    before_tree = tree_state(tmp_path)

    real = mod.split_blocks

    def lossy(content):
        preamble, blocks = real(content)
        if blocks:
            heading, block_text = blocks[0]
            blocks[0] = (heading, block_text[:-1])  # one byte lost
        return preamble, blocks

    monkeypatch.setattr(mod, "split_blocks", lossy)
    code = mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)])
    err = capsys.readouterr().err

    assert code == mod.EXIT_REFUSED
    assert "reassembly is not byte-exact" in err
    assert target.read_bytes() == before_live
    assert tree_state(tmp_path) == before_tree, "a refusal must write nothing"
    assert not (kb / "_archive").exists()
    assert not (tmp_path / ".thoughtmachine" / "working_docs").exists()


def test_budget_too_small_for_newest_block_refuses(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 3, body="y" * 200))
    before = tree_state(tmp_path)
    code = mod.main([str(target), "--apply", "--target-bytes", "60"])
    err = capsys.readouterr().err
    assert code == mod.EXIT_REFUSED
    assert "refusing to split mid-block" in err
    assert tree_state(tmp_path) == before


def test_file_without_h2_refuses(tmp_path, capsys):
    _kb, target = make_kb(
        tmp_path, "---\ntier: 0\n---\n# only a title\n\nprose\n" * 20
    )
    before = tree_state(tmp_path)
    assert mod.main([str(target), "--target-bytes", "200"]) == mod.EXIT_REFUSED
    assert "no `## ` block boundary" in capsys.readouterr().err
    assert tree_state(tmp_path) == before


# ---------------------------------------------------------------------------
# (g) honest exit codes: 1 = refused/error, 2 = proof failed
# ---------------------------------------------------------------------------


def test_missing_file_exits_1(tmp_path, capsys):
    assert mod.main([str(tmp_path / "nope.md")]) == mod.EXIT_REFUSED
    assert "does not exist" in capsys.readouterr().err


def test_missing_manifest_exits_1(tmp_path, capsys):
    assert mod.main(["--verify", str(tmp_path / "nope.manifest.json")]) == 1
    capsys.readouterr()


def test_truncated_archive_exits_2(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    manifest_path = _manifest_path(kb)
    archive = _archive_for(manifest_path)
    data = archive.read_bytes()
    archive.write_bytes(data[: len(data) // 2])
    assert mod.main(["--verify", str(manifest_path)]) == mod.EXIT_PROOF_FAILED
    capsys.readouterr()


def test_missing_archive_exits_2(tmp_path, capsys):
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    manifest_path = _manifest_path(kb)
    _archive_for(manifest_path).unlink()
    assert mod.main(["--verify", str(manifest_path)]) == mod.EXIT_PROOF_FAILED
    capsys.readouterr()


def test_manifest_records_provenance(tmp_path, capsys):
    text = corpus(True, 6)
    _kb, target = make_kb(tmp_path, text)
    kb = tmp_path / ".thoughtmachine" / "knowledge"
    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    manifest = json.loads(_manifest_path(kb).read_text(encoding="utf-8"))
    assert manifest["tool"] == "kb_split_md"
    assert manifest["version"] == mod.TOOL_VERSION
    assert manifest["splitter"] == "tools.knowledge_base._kb_split_blocks"
    assert manifest["target_bytes"] == SPLIT_BUDGET
    assert manifest["target"] == "personal/big.md"
    assert manifest["created_at"]
    assert manifest["original_bytes"] == len(text.encode("utf-8"))
    assert manifest["original_sha256"] == mod.sha256_bytes(text.encode("utf-8"))
    assert manifest["preamble_sha256"] == mod.sha256_bytes(
        mod.split_blocks(text)[0].encode("utf-8")
    )
    capsys.readouterr()


# ---------------------------------------------------------------------------
# (h) the real corpus: this module's own doctrine -- a guard on the REAL KB file
# ---------------------------------------------------------------------------


KB_ROOT = REPO_ROOT / ".thoughtmachine" / "knowledge"
BASELINE_PATH = REPO_ROOT / "scripts" / "kb_size_baseline.json"


def over_ceiling_target(baseline):
    """The first real KB file in THIS checkout that is still over its ceiling.

    Resolved at TEST time, never hardcoded. development_guides.md was the fixed
    target until 2026-12-17, when its ceiling was re-recorded at its measured size:
    the over-ceiling premise vanished and this guard failed on a debt that had just
    been paid. Choosing the target from the baseline means the next debt paid cannot
    kill the guard the same way -- it moves to whatever file is still over.
    """
    # journals are append-only and exempt (same set the ratchet uses)
    from tests.test_kb_size_ratchet import APPEND_ONLY_JOURNALS

    for rel, ceiling in sorted(baseline["files"].items()):
        if rel in APPEND_ONLY_JOURNALS:
            continue
        path = KB_ROOT / rel
        if path.is_file() and path.stat().st_size > ceiling:
            return path, ceiling
    return None


def test_real_corpus_split_fits_its_recorded_ceiling(capsys):
    """A guard on the REAL corpus, not only on a ``tmp_path`` fixture.

    Both the target and its ceiling are read at test time (never hardcoded): the
    target is the first real KB file this checkout still has over its recorded
    ceiling, and the ceiling comes from the frozen baseline. The dry run proves
    nothing is written. Skips ONLY when the real KB or the baseline is absent, or
    when no real KB file in this checkout is over its ceiling -- that premise is
    gone, so the guard cannot run.
    """
    if not KB_ROOT.is_dir() or not BASELINE_PATH.is_file():
        pytest.skip("the real KB corpus or its size baseline is not present")
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    found = over_ceiling_target(baseline)
    if found is None:
        pytest.skip(
            f"no real KB file under {KB_ROOT} is over its recorded ceiling - the "
            "over-ceiling premise this guard rests on is gone, so there is nothing "
            "here to split")
    real_target, ceiling = found

    assert real_target.stat().st_size > ceiling, "the ratchet's finding: over ceiling"

    plan = mod.compute_plan(real_target, target_bytes=ceiling)
    assert plan.live_bytes > 0
    assert plan.live_bytes <= ceiling, (
        "the pointer line is being counted on top of --target-bytes instead of "
        f"inside it: live {plan.live_bytes} B > ceiling {ceiling} B"
    )
    # A split can also land in a no-op state (nothing left to move), where there is
    # no pointer line at all, so its span is conditional -- never assumed.
    pointer_span = (
        0 if plan.pointer_line is None else len(plan.pointer_line.encode("utf-8")) + 1
    )
    assert plan.preamble_bytes + pointer_span + plan.kept_bytes == plan.live_bytes

    before = real_target.read_bytes()
    code = mod.main([str(real_target), "--target-bytes", str(ceiling)])
    out = capsys.readouterr().out
    assert code == mod.EXIT_OK
    assert "files written   : none" in out, "a dry run must write nothing"
    assert real_target.read_bytes() == before


# ---------------------------------------------------------------------------
# the admission-limit MIRROR and its one advisory line
# ---------------------------------------------------------------------------
# The CLI must not import ``tools/kb_size_ratchet.py`` (it may be absent), so the
# mirror is kept equal by these tests rather than by an import.


def _load_ratchet_module():
    """Load ``tools/kb_size_ratchet.py`` by path: allowed HERE, never in the CLI."""
    path = REPO_ROOT / "tools" / "kb_size_ratchet.py"
    spec = importlib.util.spec_from_file_location("kb_size_ratchet_for_parity", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_admission_limit_mirror_matches_the_ratchet_module():
    """A lowered admission limit must not leave the split tool warning about a stale one."""
    ratchet = _load_ratchet_module()
    assert mod.KB_MAX_NEW_FILE_BYTES == ratchet.KB_MAX_NEW_FILE_BYTES, (
        f"kb_split_md.KB_MAX_NEW_FILE_BYTES is {mod.KB_MAX_NEW_FILE_BYTES} but "
        f"tools/kb_size_ratchet.KB_MAX_NEW_FILE_BYTES is "
        f"{ratchet.KB_MAX_NEW_FILE_BYTES}: the archive advisory would name the "
        "wrong admission limit. Update the mirror in scripts/kb_split_md.py (the "
        "CLI deliberately does not import that module)."
    )


def _advisory_lines(out):
    return [line for line in out.splitlines() if "ADVISORY" in line]


def test_an_archive_above_the_admission_limit_warns_exactly_once(tmp_path, capsys):
    """The archive IS a new file: above the limit, ONE line says so -- in both modes."""
    _kb, target = make_kb(tmp_path, corpus(True, 4, body="x" * 30000))
    plan = mod.compute_plan(target)  # the default --target-bytes
    assert plan.moved_bytes > mod.KB_MAX_NEW_FILE_BYTES, (
        "fixture precondition: the moved total must exceed the admission limit"
    )

    assert mod.main([str(target)]) == 0
    dry = _advisory_lines(capsys.readouterr().out)
    assert len(dry) == 1, dry
    assert str(plan.moved_bytes) in dry[0]
    assert str(mod.KB_MAX_NEW_FILE_BYTES) in dry[0]

    assert mod.main([str(target), "--apply"]) == 0
    applied = _advisory_lines(capsys.readouterr().out)
    assert len(applied) == 1, applied
    assert applied[0] == dry[0]


def test_an_archive_inside_the_admission_limit_says_nothing(tmp_path, capsys):
    """Below the limit there is no advice to give: no line at all, in both modes."""
    _kb, target = make_kb(tmp_path, corpus(True, 6))
    plan = mod.compute_plan(target, target_bytes=SPLIT_BUDGET)
    assert 0 < plan.moved_bytes <= mod.KB_MAX_NEW_FILE_BYTES

    assert mod.main([str(target), "--target-bytes", str(SPLIT_BUDGET)]) == 0
    assert _advisory_lines(capsys.readouterr().out) == []

    assert mod.main([str(target), "--apply", "--target-bytes", str(SPLIT_BUDGET)]) == 0
    assert _advisory_lines(capsys.readouterr().out) == []

