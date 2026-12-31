"""Mutation guard for the push-event declaration resolution in the tripwire.

``scripts/contract_path_tripwire.py`` gates a diff against the declarations the
author wrote in the PULL-REQUEST BODY.  A ``push`` run has no
``github.event.pull_request``, so that body is empty and the declarations would
be lost -- which is exactly the fail-OPEN shape this gate exists to refuse: an
empty body parses to ZERO declarations, and a diff whose mapped files nobody
answered for must not become a pass because the body never arrived.

So on a push the tool RESOLVES the merged pull request behind the pushed sha
(``GET /repos/{owner}/{repo}/commits/{sha}/pulls``) and reads the declaration
blocks out of THAT body.  The properties pinned here:

  * the merged PR's body is what gets parsed, chosen deterministically (the PR
    whose ``merge_commit_sha`` IS the sha first, then recency, then number);
  * nothing resolves -- no merged PR, a blank sha, an HTTP or transport error,
    no token -- is a REFUSAL naming its layer: exit 2, never a pass and never a
    silent "no declarations" (cases 1, 3, 4, 6, 7, 8, 9, 13);
  * a pull-request run is untouched: the body comes off the event and the
    lookup is NEVER called, so no network call exists on that path (cases 2, 11);
  * end to end through ``main``: a push whose merged PR answered the mapped file
    PASSES; the same push with an empty or missing PR body FAILS or refuses
    rather than passing (cases 12, 13, 14, 15).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "contract_path_tripwire.py"


def _load_script():
    """Import scripts/contract_path_tripwire.py by path ('scripts' is no package)."""
    spec = importlib.util.spec_from_file_location(
        "contract_path_tripwire_push_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


TRIPWIRE = _load_script()

#: A merge commit sha, i.e. what ``GITHUB_SHA`` carries on a push to ``dev``.
MERGE_SHA = "1bc71347b0a316d6b9a268b5f80584581c0dbfb0"

#: An ``unaffected`` declaration for the C1 row of the tiny stand-in ledger.
BODY_C1_UNAFFECTED = "\n".join([
    "Fixes the gate's docstring.",
    "",
    "<!-- contract-path-tripwire-begin",
    "contract: C1",
    "status: unaffected",
    "reason: docstring-only edit; no behaviour change",
    "contract-path-tripwire-end -->",
])


def _pr(number=931, merge_commit_sha=MERGE_SHA, merged_at="2026-01-02T03:04:05Z",
        body=BODY_C1_UNAFFECTED, merged=True, name="pr-body"):
    """One pull-request object as the commit-pulls endpoint returns it."""
    return {
        "number": number,
        "name": name,
        "state": "closed",
        "merged": merged,
        "merged_at": merged_at,
        "merge_commit_sha": merge_commit_sha,
        "body": body,
    }


class _Fetch:
    """A recording fake of the lookup seam: the tests count its calls."""

    def __init__(self, result):
        self.result = result
        self.calls: list = []

    def __call__(self, sha):
        self.calls.append(sha)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _make_root(tmp_path):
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
        "**Mutation-proof test:** `tests/test_gate.py`\n",
        encoding="utf-8",
    )
    (root / "pkg" / "gate.py").write_text("def decide():\n    return True\n",
                                         encoding="utf-8")
    (root / "tests" / "test_gate.py").write_text("def test_decide():\n    assert True\n",
                                                encoding="utf-8")
    return root


def _wire_main(monkeypatch, root, changed, event, fetch):
    """Point ``main`` at the stand-in tree, the fake event and the fake lookup."""
    monkeypatch.setattr(TRIPWIRE, "ROOT", root)
    monkeypatch.setattr(TRIPWIRE, "changed_paths_between",
                        lambda base, r, head: list(changed))
    monkeypatch.setattr(TRIPWIRE, "_github_pulls_fetch", fetch)
    for name in ("GITHUB_EVENT_NAME", "GITHUB_SHA", "GITHUB_REPOSITORY", "GH_TOKEN",
                 "GITHUB_TOKEN", "PR_BODY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PR_BODY", "")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_SHA", MERGE_SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", "jojo/thoughtmachine")


def _main(tmp_path, capsys):
    receipt = tmp_path / "receipt.json"
    code = TRIPWIRE.main(["--check", "--base", "abc1234", "--pr-body-env", "PR_BODY",
                          "--receipt", str(receipt)])
    return code, capsys.readouterr().out


# --- the pure resolution ------------------------------------------------------


def test_a_push_reads_its_declarations_out_of_the_merged_prs_body():
    fetch = _Fetch([_pr()])

    texts = TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch)

    assert fetch.calls == [MERGE_SHA], "the pushed sha is what gets looked up"
    assert texts == (BODY_C1_UNAFFECTED,)
    declarations = TRIPWIRE.parse_pr_body_declarations(texts[0], "pr-body")
    assert len(declarations) == 1
    assert declarations[0].entry == "C1"
    assert declarations[0].status == "unaffected"
    assert declarations[0].malformed == ""


def test_a_pull_request_event_never_calls_the_lookup():
    fetch = _Fetch(RuntimeError("the lookup must not be reached on pull_request"))

    texts = TRIPWIRE.declaration_texts_for_event("pull_request", MERGE_SHA,
                                                 BODY_C1_UNAFFECTED, fetch)

    assert fetch.calls == []
    assert texts == (BODY_C1_UNAFFECTED,)


def test_an_unset_event_and_an_empty_body_make_no_call_and_carry_nothing():
    fetch = _Fetch(RuntimeError("no event, no lookup"))

    assert TRIPWIRE.declaration_texts_for_event("", MERGE_SHA, "", fetch) == ()
    assert TRIPWIRE.declaration_texts_for_event("workflow_dispatch", MERGE_SHA,
                                                "", fetch) == ()
    assert fetch.calls == [], "only a push event may look anything up"


def test_the_pr_whose_merge_commit_sha_is_the_pushed_sha_wins():
    # Newer, but merged by squash -- its merge_commit_sha is NOT the pushed sha.
    squash = _pr(number=940, merge_commit_sha="f" * 40,
                 merged_at="2026-02-09T00:00:00Z", body="the squash body", name="squash")
    exact = _pr(number=931, merge_commit_sha=MERGE_SHA,
                merged_at="2026-01-02T03:04:05Z", body="the merge-commit body", name="exact")
    fetch = _Fetch([squash, exact])

    texts = TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch)

    assert texts == ("the merge-commit body",), \
        "the exact merge_commit_sha match outranks mere recency"


def test_recency_then_number_decides_when_no_pr_matches_the_sha():
    older = _pr(number=900, merge_commit_sha="a" * 40,
                merged_at="2026-01-01T00:00:00Z", body="older")
    newest_low = _pr(number=920, merge_commit_sha="b" * 40,
                     merged_at="2026-03-01T00:00:00Z", body="newest, lower number")
    newest_high = _pr(number=925, merge_commit_sha="c" * 40,
                      merged_at="2026-03-01T00:00:00Z", body="newest, higher number")
    fetch = _Fetch([older, newest_low, newest_high])

    texts = TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch)

    assert texts == ("newest, higher number",), \
        "no sha match: the most recent merged_at wins, the higher number breaking the tie"


def test_an_unmerged_pull_request_is_never_resolved():
    fetch = _Fetch([_pr(number=931, merge_commit_sha=MERGE_SHA, merged=False,
                        merged_at=None, body=BODY_C1_UNAFFECTED)])

    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as excinfo:
        TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch)

    assert TRIPWIRE.PUSH_DECLARATIONS_LAYER in str(excinfo.value)
    assert MERGE_SHA in str(excinfo.value)


def test_no_pr_at_all_on_a_push_is_a_refusal_not_an_empty_declaration_set():
    fetch = _Fetch([])

    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as excinfo:
        TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch, "jojo/x")

    assert TRIPWIRE.PUSH_DECLARATIONS_LAYER in str(excinfo.value)
    assert MERGE_SHA in str(excinfo.value)
    assert "jojo/x" in str(excinfo.value)


def test_a_push_with_a_blank_sha_is_refused_without_looking_anything_up():
    fetch = _Fetch([_pr()])

    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as excinfo:
        TRIPWIRE.declaration_texts_for_event("push", "   ", "", fetch)

    assert fetch.calls == []
    assert "GITHUB_SHA" in str(excinfo.value)


def test_a_failing_lookup_is_a_refusal_naming_its_layer():
    fetch = _Fetch(RuntimeError("connection reset"))

    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as excinfo:
        TRIPWIRE.declaration_texts_for_event("push", MERGE_SHA, "", fetch)

    assert excinfo.value.layer == TRIPWIRE.PUSH_DECLARATIONS_LAYER
    assert "connection reset" in str(excinfo.value)


# --- the real lookup's refusals -----------------------------------------------


def test_the_lookup_refuses_without_a_token_or_a_repository():
    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as no_token:
        TRIPWIRE._github_commit_pulls("jojo/x", "", MERGE_SHA)
    assert "GH_TOKEN" in str(no_token.value)

    for bad_repo in ("", "jojo", "jojo/x/extra"):
        with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as no_repo:
            TRIPWIRE._github_commit_pulls(bad_repo, "tok", MERGE_SHA)
        assert "GITHUB_REPOSITORY" in str(no_repo.value)


class _Response:
    def __init__(self, payload, status=200):
        self._body = payload if isinstance(payload, bytes) else \
            json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_the_lookup_reads_the_commit_pulls_endpoint_with_a_token(monkeypatch):
    seen: dict = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in dict(request.header_items()).items()}
        seen["timeout"] = timeout
        return _Response([_pr()])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    payload = TRIPWIRE._github_commit_pulls("jojo/x", "tok-123", MERGE_SHA)

    assert seen["url"] == (
        f"https://api.github.com/repos/jojo/x/commits/{MERGE_SHA}/pulls")
    assert seen["headers"]["authorization"] == "Bearer tok-123"
    assert seen["headers"]["accept"] == "application/vnd.github+json"
    assert seen["headers"]["user-agent"] == "contract_path_tripwire"
    assert seen["timeout"] == TRIPWIRE.GITHUB_TIMEOUT_S
    assert [p["number"] for p in payload] == [931]


def test_an_http_error_from_the_lookup_is_a_refusal_naming_the_status(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as excinfo:
        TRIPWIRE._github_commit_pulls("jojo/x", "tok", MERGE_SHA)
    assert "HTTP 404" in str(excinfo.value)

    def broken_urlopen(request, timeout=None):
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr(urllib.request, "urlopen", broken_urlopen)
    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as unreachable:
        TRIPWIRE._github_commit_pulls("jojo/x", "tok", MERGE_SHA)
    assert "Name or service not known" in str(unreachable.value)


def test_a_payload_that_is_not_a_list_of_prs_is_a_refusal(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda request, timeout=None: _Response({"message": "nope"}))
    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as not_a_list:
        TRIPWIRE._github_commit_pulls("jojo/x", "tok", MERGE_SHA)
    assert "list of pull requests" in str(not_a_list.value)

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda request, timeout=None: _Response(b"<html>502</html>"))
    with pytest.raises(TRIPWIRE.DeclarationsUnavailable) as not_json:
        TRIPWIRE._github_commit_pulls("jojo/x", "tok", MERGE_SHA)
    assert "did not return JSON" in str(not_json.value)


# --- end to end through main() ------------------------------------------------


def test_a_push_whose_merged_pr_answered_the_mapped_file_passes(tmp_path, monkeypatch,
                                                               capsys):
    root = _make_root(tmp_path)
    fetch = _Fetch([_pr()])
    _wire_main(monkeypatch, root, ["pkg/gate.py"], "push", fetch)

    code, out = _main(tmp_path, capsys)

    assert fetch.calls == [MERGE_SHA]
    assert code == 0, out
    assert "PASS-unaffected" in out
    assert "declarations: 1 parsed, 0 malformed" in out


def test_a_push_that_resolves_no_pr_exits_2_and_never_passes(tmp_path, monkeypatch,
                                                             capsys):
    root = _make_root(tmp_path)
    _wire_main(monkeypatch, root, ["pkg/gate.py"], "push", _Fetch([]))

    code, out = _main(tmp_path, capsys)

    assert code == 2, out
    assert "COULD NOT MEASURE" in out
    assert TRIPWIRE.PUSH_DECLARATIONS_LAYER in out
    assert "RESULT: PASS" not in out
    assert "RESULT: FAIL" not in out


def test_a_push_whose_merged_pr_declared_nothing_fails_rather_than_passing(
        tmp_path, monkeypatch, capsys):
    root = _make_root(tmp_path)
    _wire_main(monkeypatch, root, ["pkg/gate.py"], "push", _Fetch([_pr(body="")]))

    code, out = _main(tmp_path, capsys)

    assert code == 1, out
    assert "FAIL-unaccounted" in out
    assert "declarations: 0 parsed, 0 malformed" in out


def test_a_pull_request_run_still_reads_the_event_body_and_never_looks_up(
        tmp_path, monkeypatch, capsys):
    root = _make_root(tmp_path)
    fetch = _Fetch(RuntimeError("the lookup must not be reached on pull_request"))
    _wire_main(monkeypatch, root, ["pkg/gate.py"], "pull_request", fetch)
    monkeypatch.setenv("PR_BODY", BODY_C1_UNAFFECTED)

    code, out = _main(tmp_path, capsys)

    assert fetch.calls == []
    assert code == 0, out
    assert "declarations: 1 parsed, 0 malformed" in out


def test_a_local_run_with_no_event_makes_no_network_call(tmp_path, monkeypatch, capsys):
    root = _make_root(tmp_path)
    fetch = _Fetch(RuntimeError("a local run must not touch the network"))
    _wire_main(monkeypatch, root, ["pkg/gate.py"], "", fetch)
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)

    code, out = _main(tmp_path, capsys)

    assert fetch.calls == []
    assert code == 1, out
    assert "FAIL-unaccounted" in out
