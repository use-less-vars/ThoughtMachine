"""``SolverDefinition`` / ``build_argv``: a solver call chooses VALUES, never
the program, the door or the authority.

The definition is a FROZEN dataclass (the executable, placement, grain and
argument schema are fixed at definition time) and ``build_argv`` either
returns the exact argv or raises :class:`SolverArgumentError` -- there is no
free-form pass-through and no shell.
"""

from __future__ import annotations

import dataclasses
import sys

import pytest

from tools.host_solver_tool import (
    SOLVER_DEFINITION,
    SOLVER_DEFINITIONS,
    SOLVER_GRAIN,
    SOLVER_PLACEMENT,
    SolverArgument,
    SolverArgumentError,
    SolverDefinition,
)


def _definition(**overrides):
    base = dict(
        kind="solver",
        name="test-solver",
        executable=("/bin/echo",),
        argument_schema=(
            SolverArgument(name="target", flag="--target", pattern=r"[a-z0-9-]{1,16}", required=True),
            SolverArgument(name="label", flag="--label", pattern=r".*"),
        ),
    )
    base.update(overrides)
    return SolverDefinition(**base)


class TestFrozen:
    def test_definition_is_frozen(self):
        definition = _definition()
        with pytest.raises(dataclasses.FrozenInstanceError):
            definition.executable = ("/bin/sh",)  # type: ignore[misc]

    def test_argument_is_frozen(self):
        arg = SolverArgument(name="target", flag="--target")
        with pytest.raises(dataclasses.FrozenInstanceError):
            arg.required = True  # type: ignore[misc]

    def test_placement_and_grain_defaults(self):
        definition = _definition()
        assert definition.placement == SOLVER_PLACEMENT == "host-trusted"
        assert definition.grain == SOLVER_GRAIN == "host_bash"

    def test_default_definition_pins_the_interpreter(self):
        assert SOLVER_DEFINITION.executable[0] == sys.executable
        assert SOLVER_DEFINITION.placement == "host-trusted"
        assert SOLVER_DEFINITION.grain == "host_bash"

    def test_default_definition_is_registered(self):
        key = (SOLVER_DEFINITION.kind, SOLVER_DEFINITION.name)
        assert SOLVER_DEFINITIONS[key] is SOLVER_DEFINITION


class TestBuildArgv:
    def test_executable_is_first_and_flags_are_emitted(self):
        argv = _definition().build_argv({"target": "abc-1", "label": "hello world"})
        assert argv == ["/bin/echo", "--target", "abc-1", "--label", "hello world"]

    def test_optional_argument_omitted_is_not_emitted(self):
        argv = _definition().build_argv({"target": "abc"})
        assert argv == ["/bin/echo", "--target", "abc"]

    def test_positional_argument_has_no_flag(self):
        definition = _definition(
            argument_schema=(SolverArgument(name="path", flag=None, pattern=r".+", required=True),)
        )
        assert definition.build_argv({"path": "/tmp/x"}) == ["/bin/echo", "/tmp/x"]

    def test_undeclared_argument_is_refused(self):
        with pytest.raises(SolverArgumentError) as excinfo:
            _definition().build_argv({"target": "abc", "shell": "rm -rf /"})
        assert "shell" in str(excinfo.value)

    def test_missing_required_argument_is_refused(self):
        with pytest.raises(SolverArgumentError) as excinfo:
            _definition().build_argv({})
        assert "target" in str(excinfo.value)

    def test_pattern_mismatch_is_refused(self):
        with pytest.raises(SolverArgumentError):
            _definition().build_argv({"target": "NOT VALID!"})

    def test_metacharacters_stay_one_argv_word_never_a_shell(self):
        argv = _definition().build_argv({"target": "abc", "label": "x; rm -rf / && echo hi"})
        assert argv.count("x; rm -rf / && echo hi") == 1
        assert len(argv) == 5

    def test_empty_value_is_refused(self):
        with pytest.raises(SolverArgumentError):
            _definition().build_argv({"target": "abc", "label": ""})

    def test_nul_byte_is_refused(self):
        with pytest.raises(SolverArgumentError):
            _definition().build_argv({"target": "abc", "label": "a\x00b"})

    @pytest.mark.parametrize("value", [True, None, ["a"], {"a": 1}])
    def test_non_string_scalar_values_are_refused(self, value):
        with pytest.raises(SolverArgumentError):
            _definition().build_argv({"target": "abc", "label": value})

    def test_numbers_are_accepted_as_text(self):
        definition = _definition(
            argument_schema=(SolverArgument(name="n", flag="--n", pattern=r"-?\d+", required=True),)
        )
        assert definition.build_argv({"n": 7}) == ["/bin/echo", "--n", "7"]

    def test_definition_without_executable_is_refused(self):
        with pytest.raises(SolverArgumentError):
            _definition(executable=()).build_argv({})

    def test_empty_arguments_mapping_is_fine_when_nothing_required(self):
        definition = _definition(argument_schema=())
        assert definition.build_argv({}) == ["/bin/echo"]
        assert definition.build_argv(None) == ["/bin/echo"]
