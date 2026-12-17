"""CONTRACT: ``operation="check_ignore"`` answers "is PATH ignored, and by what".

Hermetic: this sandbox image has NO ``git`` executable, so every test fakes the
tool's git seam (``_run_git`` / ``_run_git_raw``) exactly the way
``tests/test_git_tool_verbs.py`` does and records the argv that would have run.

What is pinned here:

* an ignored path reports a VERDICT plus the rule git named, and the argv is
  the fixed ``check-ignore -v --no-index -- <path>`` (``-v`` to name the rule,
  ``--no-index`` so a TRACKED path still reports one, ``--`` so the path is a
  single positional element);
* a NEGATED rule (pattern starting with ``!``) is a RE-INCLUSION, not an
  ignore -- the two must never read the same;
* exit 1 (no rule matched) is ``not ignored``; any other non-zero exit (128 is
  git's fatal) is an ERROR carrying git's stderr, never a silent "not ignored";
* a missing / unsafe path is refused BEFORE any git call (argv stays empty),
  as is an argument this verb does not honour.
"""

from pathlib import Path
from unittest import mock

import pytest

from tools.git_info_tool import GitReadTool, _derive_source_label

#: Every git tool result ends with these two diagnostics lines (see the
#: ``GitReadTool`` docstring); the helper below strips them before comparing
#: BODY content -- it does not weaken any assertion.
_TRAILER_PREFIXES = ("execution_mode:", "failure_reason:")


def _body(out: str) -> str:
    return "\n".join(
        line for line in out.splitlines()
        if not line.startswith(_TRAILER_PREFIXES)
    )


def _tool(tmp_path: Path, argv: list, raw=(0, "", ""), **overrides):
    """Build a ``GitReadTool`` whose faked git seam records argv."""
    params = {
        "session_id": "s-check-ignore",
        "workspace_id": "ws-check-ignore",
        "session_permissions": {},
    }
    params.update(overrides)
    tool = GitReadTool(**params)

    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "ws-check-ignore")
    object.__setattr__(tool, "_use_container_mode", lambda: False)
    object.__setattr__(tool, "_validate_path", lambda p: str(p))

    def fake_run_git(repo_root, args, timeout=30):
        argv.append(list(args))
        return raw[1]

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        return raw

    object.__setattr__(tool, "_run_git", fake_run_git)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


def _run(tool, tmp_path: Path) -> str:
    """Drive the real ``execute()`` entry point (dispatch included)."""
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        return tool.execute()


def test_ignored_path_names_the_rule_and_the_verdict(tmp_path):
    """An ignored path: verdict + the rule git named + the fixed argv."""
    argv: list = []
    rule = ".gitignore:3:build/\tbuild/out.o"
    tool = _tool(
        tmp_path, argv, raw=(0, f"{rule}\n", ""),
        operation="check_ignore", path="build/out.o",
    )
    out = _run(tool, tmp_path)
    body = _body(out)

    assert argv == [["check-ignore", "-v", "--no-index", "--", "build/out.o"]], (
        "check_ignore must run the fixed verbose, index-independent form with "
        f"the path as ONE positional element after '--': {argv!r}"
    )
    assert "verdict: ignored" in body, f"no ignore verdict reported: {body!r}"
    assert "source: ignore-rule:.gitignore" in body, (
        f"the matched rule's source file must be named: {body!r}"
    )
    assert f"rule: {rule}" in body, f"the verbose rule line is missing: {body!r}"


def test_negated_rule_is_a_re_inclusion_not_an_ignore(tmp_path):
    """A ``!``-prefixed pattern re-includes the path; the verdict must say so."""
    argv: list = []
    rule = ".gitignore:4:!build/keep.o\tbuild/keep.o"
    tool = _tool(
        tmp_path, argv, raw=(0, f"{rule}\n", ""),
        operation="check_ignore", path="build/keep.o",
    )
    body = _body(_run(tool, tmp_path))

    assert "verdict: re-included (negated rule)" in body, (
        f"a negated rule must not read as an ignore: {body!r}"
    )
    assert "verdict: ignored" not in body, (
        f"re-inclusion reported as an ignore: {body!r}"
    )
    assert "source: ignore-rule:.gitignore" in body, f"rule source missing: {body!r}"


def test_exit_1_is_not_ignored(tmp_path):
    """git's exit 1 means NO RULE MATCHED -- a verdict, not an error."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(1, "", ""),
        operation="check_ignore", path="src/main.py",
    )
    body = _body(_run(tool, tmp_path))

    assert body.strip() == "verdict: not ignored (no matching rule)", (
        f"exit 1 must report 'not ignored': {body!r}"
    )
    assert argv == [
        ["check-ignore", "-v", "--no-index", "--", "src/main.py"]
    ], f"unexpected argv: {argv!r}"


def test_other_non_zero_exit_is_an_error_with_git_stderr(tmp_path):
    """Exit 128 is git's fatal: an error carrying stderr, NEVER 'not ignored'."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(128, "", "fatal: not a git repository\n"),
        operation="check_ignore", path="a.txt",
    )
    body = _body(_run(tool, tmp_path))

    assert "Git command failed (exit code 128):" in body, (
        f"a fatal exit must be reported as a failure: {body!r}"
    )
    assert "fatal: not a git repository" in body, (
        f"git's stderr must be surfaced, not swallowed: {body!r}"
    )
    assert "verdict:" not in body, (
        f"a failed call must not print a verdict: {body!r}"
    )


def test_exit_0_without_a_rule_names_no_verdict(tmp_path):
    """Exit 0 with no verbose rule cannot be turned into a guessed verdict."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""),
        operation="check_ignore", path="a.txt",
    )
    body = _body(_run(tool, tmp_path))

    assert body.startswith("Error:"), f"expected an error result: {body!r}"
    assert "verdict:" not in body, f"no verdict without a named rule: {body!r}"


def test_source_containing_a_colon_still_parses(tmp_path):
    """A Windows drive in the source must not shift the fields left.

    ``C:/repo/.gitignore:3:build/`` must parse to source ``C:/repo/.gitignore``,
    linenum 3 and pattern ``build/`` -- splitting from the LEFT would read
    ``/repo/.gitignore`` as the linenum and report the rule as unparseable.
    """
    argv: list = []
    rule = "C:/repo/.gitignore:3:build/\tbuild/out.o"
    tool = _tool(
        tmp_path, argv, raw=(0, f"{rule}\n", ""),
        operation="check_ignore", path="build/out.o",
    )
    body = _body(_run(tool, tmp_path))

    assert GitReadTool._split_ignore_rule(rule) == (
        "C:/repo/.gitignore", "3", "build/"
    ), "the source owns every ':' before the last two fields"
    assert "verdict: ignored" in body, f"no ignore verdict reported: {body!r}"
    assert "source: ignore-rule:C:/repo/.gitignore" in body, (
        f"the colon-bearing source must be named whole: {body!r}"
    )


@pytest.mark.parametrize("garbage", ["not a rule line", "x:y", "", ":3:pat"])
def test_unparseable_rule_line_yields_an_error_and_no_verdict(tmp_path, garbage):
    """An unparsed rule line must not be turned into a guessed verdict."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, f"{garbage}\n", ""),
        operation="check_ignore", path="a.txt",
    )
    body = _body(_run(tool, tmp_path))

    assert body.startswith("Error:"), f"expected an error result: {body!r}"
    assert "verdict:" not in body, (
        f"an unparseable rule line must not yield any verdict: {body!r}"
    )
    if garbage:
        assert garbage in body, (
            f"the error must name the unparsed line: {body!r}"
        )


def test_missing_path_is_refused_before_any_git_call(tmp_path):
    argv: list = []
    tool = _tool(tmp_path, argv, operation="check_ignore")
    body = _body(_run(tool, tmp_path))

    assert "Error: path is required for check_ignore operation" in body, (
        f"a missing path must be refused by name: {body!r}"
    )
    assert argv == [], f"no git call may be made without a path: {argv!r}"


@pytest.mark.parametrize(
    "bad_path",
    [
        "-x",
        "--quiet",
        "a;rm -rf .",
        "a$(id)",
        "  spaced.txt",
        "",
    ],
)
def test_unsafe_path_is_refused_before_any_git_call(tmp_path, bad_path):
    """An option-shaped or metacharacter path never reaches git."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, operation="check_ignore", path=bad_path,
    )
    body = _body(_run(tool, tmp_path))

    assert body.startswith("Error:"), (
        f"path {bad_path!r} must be refused: {body!r}"
    )
    assert argv == [], (
        f"path {bad_path!r} must be refused BEFORE any git call: {argv!r}"
    )


def test_arguments_the_verb_does_not_honour_are_refused(tmp_path):
    """``ref`` is not part of check_ignore's contract -- it must be refused."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, operation="check_ignore", path="a.txt", ref="HEAD",
    )
    body = _body(_run(tool, tmp_path))

    assert "Error: check_ignore: does not honour ref" in body, (
        f"ref must be refused, not silently dropped: {body!r}"
    )
    assert "Nothing was run." in body, f"refusal must say nothing ran: {body!r}"
    assert argv == [], f"a refused call must run no git: {argv!r}"


def test_source_label_for_check_ignore():
    """The source label is derived, and never defaulted when no rule matched."""
    assert (
        _derive_source_label("check_ignore", rule_source=".gitignore")
        == "ignore-rule:.gitignore"
    ), "a matched rule names its source file"
    unnamed = _derive_source_label("check_ignore")
    assert unnamed.startswith("unknown ("), (
        f"no matched rule must yield an 'unknown' label: {unnamed!r}"
    )
    assert "ignore-rule:" not in unnamed, (
        f"no rule may not be named as a rule: {unnamed!r}"
    )
