"""Every READ-side git verb REFUSES an argument it does not honour.

The tool used to ACCEPT every field on ``GitReadTool`` for every verb and then
silently drop the ones its handler did not read: ``status(ref="HEAD~3")``,
``show(path="a.txt")``, ``cat_file(ref="HEAD")`` and ``merge_base(commit1=...)``
all returned a confident answer to a question the caller never asked.  An
accepted-then-ignored argument yields an answer that LOOKS scoped and is not,
so each verb now advertises the arguments it honours (``_GIT_OPERATION_FIELDS``)
and refuses -- before resolving a repository or running anything -- every
explicitly-set argument outside that set.

What is pinned here:

* the full matrix: for every verb, EVERY field the tool declares that the verb
  does not honour is refused, with the field NAMED (and, where a redirect hint
  exists, the hint named too), and git is never invoked (``argv == []``);
* the matrix cannot silently shrink: the tool's own fields are partitioned
  exactly into "accepted by some verb" plus the three write-only names, and
  ``token_limit`` is the one accepted-but-not-own name;
* arguments a verb DOES honour still reach git (``show_file(source="committed",
  ref=...)``, ``show(commit=..., file_path=...)``);
* an unknown ``operation`` still gets its own "Unknown operation" error -- the
  new refusal must not preempt it.

Hermetic by necessity: this sandbox image has NO ``git`` executable, so the
tool's git seam (``_run_git`` / ``_run_git_raw``) is faked and records the argv
that would have been executed -- the same scaffolding as
``tests/test_git_tool_verbs.py`` (``GitReadTool`` is a pydantic model, so the
seam is installed with ``object.__setattr__``).
"""

from pathlib import Path
from unittest import mock

import pytest

from tools.git_info_tool import (
    GitReadTool,
    _GIT_FIELD_HINTS,
    _GIT_OPERATION_FIELDS,
    _GIT_READ_OWN_FIELDS,
    _GIT_ROUTING_FIELDS,
)

#: Every git tool result ends with these two diagnostics lines (see the
#: ``GitReadTool`` docstring).  They are real output; ``_body`` strips them
#: before comparing BODY content, it does not weaken any assertion.
_TRAILER_PREFIXES = ("execution_mode:", "failure_reason:")


def _body(out: str) -> str:
    return "\n".join(
        line for line in out.splitlines()
        if not line.startswith(_TRAILER_PREFIXES)
    )


def _tool(tmp_path: Path, argv: list, raw=(0, "", ""), git_out: str = "", **overrides):
    """Build a ``GitReadTool`` whose faked git seam records argv."""
    params = {
        "session_id": "s-refuse",
        "workspace_id": "ws-refuse",
        "session_permissions": {},
    }
    params.update(overrides)
    tool = GitReadTool(**params)

    object.__setattr__(tool, "_resolved_workspace_path", str(tmp_path))
    object.__setattr__(tool, "_resolved_workspace_id", "ws-refuse")
    object.__setattr__(tool, "_use_container_mode", lambda: False)
    object.__setattr__(tool, "_validate_path", lambda p: str(p))

    def fake_run_git(repo_root, args, timeout=30):
        argv.append(list(args))
        return git_out

    def fake_run_git_raw(repo_root, args, timeout=30):
        argv.append(list(args))
        return raw

    object.__setattr__(tool, "_run_git", fake_run_git)
    object.__setattr__(tool, "_run_git_raw", fake_run_git_raw)
    return tool


#: A plausible value per field, so a refusal can never be confused with a
#: pydantic validation error about the PROBE itself.
_FIELD_VALUES = {
    "a": "HEAD",
    "abbrev": True,
    "all_branches": True,
    "author": "someone",
    "b": "HEAD",
    "branch": "dev",
    "clone_target": "target-dir",
    "clone_url": "https://example.invalid/x.git",
    "commit": "HEAD",
    "commit1": "HEAD",
    "commit2": "HEAD",
    "config_name": "user.name",
    "file_path": "a.txt",
    "format": "%h",
    "grep": "needle",
    "is_ancestor": True,
    "limit": 7,
    "line_end": 9,
    "line_start": 3,
    "max_count": 5,
    "message": "a message",
    "name_only": True,
    "object": "HEAD",
    "path": "a.txt",
    "pattern": "refs/heads/*",
    "prefix": "refs/heads/",
    "recursive": True,
    "ref": "HEAD",
    "since": "2020-01-01",
    "source": "committed",
    "treeish": "HEAD",
    "type": "blob",
    "until": "2030-01-01",
}


def _offending_pairs():
    """``(verb, field)`` for every field a verb does NOT honour."""
    pairs = []
    for verb in sorted(_GIT_OPERATION_FIELDS):
        accepted = _GIT_OPERATION_FIELDS[verb]
        for field in sorted(_GIT_READ_OWN_FIELDS - accepted - _GIT_ROUTING_FIELDS):
            pairs.append((verb, field))
    return pairs


_OFFENDING_PAIRS = _offending_pairs()


# ---------------------------------------------------------------------------
# Coverage guards: the matrix is derived, so pin the partition it rests on.
# ---------------------------------------------------------------------------


def test_every_probe_field_has_a_plausible_value():
    """A missing probe value would turn a refusal test into a KeyError."""
    probed = _GIT_READ_OWN_FIELDS - _GIT_ROUTING_FIELDS
    assert not (probed - set(_FIELD_VALUES)), (
        "no probe value for declared field(s): "
        f"{sorted(probed - set(_FIELD_VALUES))}"
    )


def test_field_partition_is_exactly_the_three_write_only_names():
    """The read tool declares no field that NO read verb could honour.

    ``message`` / ``clone_url`` / ``clone_target`` are inherited from the
    write/clone surface of the same model, so they are legitimately refused by
    every read verb; anything else appearing here would silently escape the
    matrix below.
    """
    union = set()
    for accepted in _GIT_OPERATION_FIELDS.values():
        union |= set(accepted)
    unhonourable = _GIT_READ_OWN_FIELDS - union - _GIT_ROUTING_FIELDS
    assert unhonourable == {"message", "clone_url", "clone_target"}, (
        "unexpected never-honoured fields: "
        f"{sorted(unhonourable - {'message', 'clone_url', 'clone_target'})}"
    )
    assert union - _GIT_READ_OWN_FIELDS == {"token_limit"}, (
        "unexpected accepted-but-not-declared fields: "
        f"{sorted((union - _GIT_READ_OWN_FIELDS) - {'token_limit'})}"
    )
    assert _GIT_ROUTING_FIELDS <= _GIT_READ_OWN_FIELDS, (
        "routing fields must be declared on the tool: "
        f"{sorted(_GIT_ROUTING_FIELDS - _GIT_READ_OWN_FIELDS)}"
    )


def test_every_hint_names_a_field_the_verb_really_refuses():
    """A hint for a pair that is ACCEPTED (or unknown) is dead weight."""
    for (verb, field) in _GIT_FIELD_HINTS:
        assert verb in _GIT_OPERATION_FIELDS, f"hint for unknown operation {verb!r}"
        assert field in _GIT_READ_OWN_FIELDS, f"hint for unknown field {field!r}"
        assert field not in _GIT_OPERATION_FIELDS[verb], (
            f"hint for {verb}/{field} but {verb} HONOURS {field}"
        )


def test_matrix_is_not_vacuous():
    """The derived matrix must cover every verb and a real number of pairs."""
    verbs = {verb for verb, _field in _OFFENDING_PAIRS}
    assert verbs == set(_GIT_OPERATION_FIELDS), (
        f"verbs missing from the matrix: {sorted(set(_GIT_OPERATION_FIELDS) - verbs)}"
    )
    assert len(_OFFENDING_PAIRS) == 579, (
        f"matrix size changed: {len(_OFFENDING_PAIRS)} pairs"
    )


# ---------------------------------------------------------------------------
# The matrix itself.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "verb,field", _OFFENDING_PAIRS,
    ids=[f"{verb}-{field}" for verb, field in _OFFENDING_PAIRS],
)
def test_verb_refuses_an_argument_it_does_not_honour(tmp_path, verb, field):
    """``<verb>(<field>=...)`` is REFUSED, naming the field, with git untouched."""
    argv: list = []
    tool = _tool(tmp_path, argv, operation=verb, **{field: _FIELD_VALUES[field]})

    # No ``_git_repo_root`` stub on purpose: the refusal must not depend on the
    # repository being resolvable, and this test would fail loudly if it did.
    out = tool.execute()
    body = _body(out)

    prefix = f"Error: {verb}: does not honour "
    assert body.startswith(prefix), (
        f"{verb}({field}=...) must be REFUSED, got: {body!r}"
    )
    named = body[len(prefix):].split("; see the operation list")[0]
    hint = _GIT_FIELD_HINTS.get((verb, field))
    expected = f"{field} ({hint})" if hint else field
    assert named == expected, (
        f"the refusal must NAME the offending argument (and its redirect hint): "
        f"expected {expected!r}, got {named!r}"
    )
    assert argv == [], (
        f"a refused call must run NOTHING; git was invoked with {argv!r}"
    )
    assert "Nothing was run." in body, f"the refusal must say nothing ran: {body!r}"


@pytest.mark.parametrize("verb", sorted(_GIT_OPERATION_FIELDS))
def test_verb_alone_is_not_refused(tmp_path, verb):
    """A verb with only its own arguments set never triggers the refusal."""
    argv: list = []
    tool = _tool(tmp_path, argv, operation=verb)
    # Every verb needs a repository to answer; stub only the probe so the guard
    # under test (and not repo resolution) decides.
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()
    assert "does not honour" not in _body(out), (
        f"{verb}() with no extra arguments must not be refused: {_body(out)!r}"
    )


# ---------------------------------------------------------------------------
# Honoured arguments still reach git.
# ---------------------------------------------------------------------------


def test_show_file_still_honours_ref(tmp_path):
    """``show_file(source="committed")`` still builds ``<ref>:<path>``."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "content\n", ""),
        operation="show_file", source="committed", ref="HEAD~2", path="a.txt",
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"ref IS honoured by show_file: {body!r}"
    flat = [arg for call in argv for arg in call]
    assert "HEAD~2:a.txt" in flat, (
        f"show_file(source='committed') must read the blob at ref: {argv!r}"
    )


def test_show_file_working_source_still_allowed(tmp_path):
    """``source="working"`` is honoured (no refusal) and reads DISK, not git."""
    (tmp_path / "a.txt").write_text("on disk\n")
    argv: list = []
    tool = _tool(tmp_path, argv, operation="show_file", path="a.txt")
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"source/path are honoured: {body!r}"
    assert "on disk" in body, f"the default source must read the working tree: {body!r}"


def test_show_honours_commit_and_file_path(tmp_path):
    """``show(commit=..., file_path=...)`` still reads ``<commit>:<path>``."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "content\n", ""),
        operation="show", commit="HEAD~1", file_path="a.txt",
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"both args are honoured by show: {body!r}"
    flat = [arg for call in argv for arg in call]
    assert "HEAD~1:a.txt" in flat, (
        f"show(file_path=...) must read the content at commit: {argv!r}"
    )


def test_diff_cached_honours_file_path(tmp_path):
    """``diff_cached(file_path=...)`` still scopes the staged diff."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""), operation="diff_cached", file_path="a.txt",
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"file_path IS honoured: {body!r}"
    flat = [arg for call in argv for arg in call]
    assert "--cached" in flat and "a.txt" in flat, (
        f"diff_cached must scope the staged diff to the path: {argv!r}"
    )


def test_log_honours_ref_file_path_and_max_count(tmp_path):
    """A multi-argument verb keeps every argument it advertises."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, git_out="abc123 subject\n",
        operation="log", ref="dev", file_path="a.txt", max_count=3,
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"log honours all three: {body!r}"
    flat = [arg for call in argv for arg in call]
    assert "dev" in flat and "a.txt" in flat, f"log must scope to ref+path: {argv!r}"
    assert "-n3" in flat or any("3" in arg for arg in flat), (
        f"log must honour max_count: {argv!r}"
    )


# ---------------------------------------------------------------------------
# The refusal must not preempt the existing "Unknown operation" error.
# ---------------------------------------------------------------------------


def test_unknown_operation_is_not_preempted(tmp_path):
    """An unknown verb still reports ITSELF, not a bogus refusal."""
    argv: list = []
    tool = _tool(tmp_path, argv, operation="status")
    object.__setattr__(tool, "operation", "bogus")
    object.__setattr__(tool, "ref", "HEAD")

    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, (
        f"an unknown operation must never be reported as a refusal: {body!r}"
    )
    assert "Unknown operation: bogus" in body, (
        f"an unknown operation must keep its own error: {body!r}"
    )


def test_diff_cached_honours_commit1(tmp_path):
    """``diff_cached(commit1=...)`` compares the INDEX against THAT commit.

    The verb advertised ``commit1`` and never put it in the invocation, so a
    staged diff "against main" was really index-vs-HEAD wearing a scoped label.
    It now travels as its own argv element after the fixed flags and before any
    ``--`` path separator, and the verdict label names the base actually used;
    with ``commit1`` unset the argv is byte-identical to what it always was.
    """
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""),
        operation="diff_cached", commit1="HEAD~2", file_path="a.txt",
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    body = _body(out)
    assert "does not honour" not in body, f"commit1 IS honoured: {body!r}"
    assert argv, "diff_cached never reached git"
    call = argv[0]
    assert call[:5] == [
        "diff", "--cached", "--no-ext-diff", "--no-textconv", "HEAD~2",
    ], f"commit1 must follow the fixed flags: {call!r}"
    assert call.count("HEAD~2") == 1, f"commit1 must appear exactly once: {call!r}"
    assert "--" in call, f"the path scope must keep its separator: {call!r}"
    assert call.index("HEAD~2") < call.index("--"), (
        f"commit1 must precede the '--' path separator: {call!r}"
    )
    assert call[call.index("--") + 1:] == ["a.txt"], (
        f"the paths stay after the separator: {call!r}"
    )
    assert body.splitlines()[0].endswith("source: index-vs-HEAD~2"), (
        f"the verdict must name the base the argv used: {body.splitlines()[0]!r}"
    )


def test_diff_cached_without_commit1_is_byte_identical(tmp_path):
    """No ``commit1`` -> the argv and the label are unchanged from before."""
    argv: list = []
    tool = _tool(
        tmp_path, argv, raw=(0, "", ""), operation="diff_cached", file_path="a.txt",
    )
    with mock.patch.object(tool, "_git_repo_root", return_value=tmp_path):
        out = tool.execute()

    assert argv == [["diff", "--cached", "--no-ext-diff", "--no-textconv", "--", "a.txt"]], (
        f"an unset commit1 must add nothing to the argv: {argv!r}"
    )
    body = _body(out)
    assert body.splitlines()[0].endswith("source: index-vs-HEAD"), (
        f"the default base label must stay index-vs-HEAD: {body.splitlines()[0]!r}"
    )
