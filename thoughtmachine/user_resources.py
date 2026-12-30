"""Vault-side user resource definitions (Contract 10, slice 1: define).

Contract 10 ("A user-declared resource can only name authority the vocabulary
already has", ``docs/CONTRACTS.md``) has a GAP verdict: nothing in the tree can
make a definition outside the shipped set into authority.  The design of
record is ``docs/design/contract10-user-resources-2026-12-26.md``; this module
lands receipt 1 of its eight ("define") and nothing else:

* ONE FILE PER RESOURCE at ``<vault>/resources/<name>.json`` (ruling 1);
* ``revision`` is COMPUTED, never authored, and hashes the INVOCATION-RELEVANT
  SUBSET only -- ``schema_version``, ``placement``, ``runs``, ``vocab``,
  ``needs``, ``workspace_switch``, ``default_policy`` -- so a prose edit
  (``title``/``description``), a reordering or a reformat does NOT force a
  re-import (ruling 2);
* ``placement`` is ``host`` only in slice 1 (design 2.2);
* a user resource may not shadow a built-in name (ruling 5, ``builtin_names``);
* a definition cannot name a grain the catalog vocabulary does not have
  (design 2.6 -- the ceiling stays the ceiling);
* ``needs.env`` carries NAMES only, shaped and capped exactly as the host port
  already shapes them (``thoughtmachine/host_port.py::CREDENTIAL_NAME_CAP``).

Fail-closed, in the shipped loader's own style: every refusal is a
:class:`UserResourceInvalid` whose message names the definition FILE and the
offending FIELD (``<file>: <field>: <message>``, the shape
``thoughtmachine/resource_definitions/loader.py::_fail`` already has), and a
missing or empty directory is REFUSED rather than read as an empty registry.

What this module deliberately does NOT do (later receipts): it does not read
the workspace import list, does not resolve a credential, does not gate, does
not spawn -- the ladder, the port and the audit row are other receipts.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence

#: The vault sub-directory holding the hand-authored user definitions.
USER_RESOURCES_DIRNAME = "resources"

#: The one definition schema version this reader understands.
USER_RESOURCES_SCHEMA_VERSION = 1

#: Length of the computed revision hash -- the ladder's own pin length
#: (``tools/resource_registry.py::REVISION_LENGTH``).
REVISION_LENGTH = 16

#: Cap on a declared ``needs`` name list.  The host port's own cap
#: (``thoughtmachine/host_port.py::CREDENTIAL_NAME_CAP``); a test asserts the
#: two stay equal, so this constant cannot drift from it silently.
ENV_NAME_CAP = 8

#: Placement is host only in slice 1: every other placement is refused at
#: define time naming ``placement``.
ALLOWED_PLACEMENTS: tuple = ("host",)

_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")

#: The closed top-level key set of a user resource definition.
TOP_LEVEL_KEYS: tuple = (
    "schema_version",
    "name",
    "title",
    "description",
    "placement",
    "runs",
    "vocab",
    "needs",
    "workspace_switch",
    "default_policy",
)

#: The fields the revision hash is computed over (ruling 2).  ``title``,
#: ``description``, ``name`` and ``revision`` are deliberately absent.
INVOCATION_KEYS: tuple = (
    "schema_version",
    "placement",
    "runs",
    "vocab",
    "needs",
    "workspace_switch",
    "default_policy",
)

_RUNS_KEYS = ("argv", "cwd", "timeout")
_VERB_KEYS = ("arguments", "argv")
_ARGUMENT_KEYS = ("name", "required", "pattern")
_NEEDS_KEYS = ("env", "credentials")

DEFAULT_TIMEOUT_SECONDS = 30


class UserResourceInvalid(ValueError):
    """A user resource definition violated the define rules of slice 1."""


def _fail(source: str, field: str, message: str) -> "UserResourceInvalid":
    return UserResourceInvalid(f"{source}: {field}: {message}")


def user_resources_dir() -> Path:
    """Return ``<vault_root>/resources`` (design section 2, ruling 1)."""
    from thoughtmachine.vault import vault_root

    return Path(vault_root()) / USER_RESOURCES_DIRNAME


def builtin_resource_names() -> frozenset:
    """Return the shipped built-in resource names, read from their own loader.

    Used as the default for the no-shadowing rule (ruling 5).  Read lazily and
    fail-closed: the shipped loader refuses an empty set, so this cannot
    silently return nothing.
    """
    from thoughtmachine.resource_definitions import loader

    return frozenset(loader.load_definitions().keys())


def definition_revision(body: Mapping[str, Any]) -> str:
    """Return the computed revision of a definition body (pure, no I/O).

    ``sha256`` over the INVOCATION-RELEVANT SUBSET -- :data:`INVOCATION_KEYS`
    -- canonicalised (``sort_keys=True``, no whitespace, UTF-8), truncated to
    :data:`REVISION_LENGTH` hex characters.  File formatting, key order and
    prose (``title``/``description``) therefore do not affect it; any change to
    a field the invocation actually depends on does.
    """
    subset = {key: body.get(key) for key in INVOCATION_KEYS}
    canonical = json.dumps(
        subset, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:REVISION_LENGTH]


def _require_mapping(
    value: Any, source: str, field: str, message: str
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _fail(source, field, message)
    return value


def _require_sequence(value: Any, source: str, field: str, message: str) -> Sequence:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _fail(source, field, message)
    return value


def _check_closed_keys(
    mapping: Mapping[str, Any], allowed: Sequence[str], source: str, prefix: str
) -> None:
    for key in mapping:
        if key not in allowed:
            field = f"{prefix}{key}"
            raise _fail(
                source,
                field,
                f"unknown field {key!r}; allowed fields are {list(allowed)}",
            )


def _validate_name_list(
    raw: Any, source: str, field: str
) -> list:
    """Validate a ``needs`` name list: shaped, capped, duplicate-free."""
    items = _require_sequence(raw, source, field, "must be a list of names")
    if len(items) > ENV_NAME_CAP:
        raise _fail(
            source,
            field,
            f"{len(items)} names exceeds the cap of {ENV_NAME_CAP}: declare only "
            "what this resource needs",
        )
    seen = set()
    out = []
    for item in items:
        if not isinstance(item, str) or _ENV_NAME_RE.fullmatch(item) is None:
            raise _fail(
                source,
                field,
                f"{item!r} is not an environment-variable-shaped name "
                f"(must match {_ENV_NAME_RE.pattern})",
            )
        if item in seen:
            raise _fail(source, field, f"duplicate name {item!r}")
        seen.add(item)
        out.append(item)
    return out


def _validate_runs(runs: Any, source: str) -> Dict[str, Any]:
    mapping = _require_mapping(
        runs, source, "runs", "runs must be an object carrying at least argv"
    )
    _check_closed_keys(mapping, _RUNS_KEYS, source, "runs.")
    argv = _require_sequence(
        mapping.get("argv"),
        source,
        "runs.argv",
        "runs.argv must be a non-empty list of strings (the executable and "
        "its fixed arguments)",
    )
    if not argv:
        raise _fail(
            source,
            "runs.argv",
            "runs.argv must be a non-empty list of strings (the executable "
            "and its fixed arguments)",
        )
    for item in argv:
        if not isinstance(item, str) or not item:
            raise _fail(source, "runs.argv", f"{item!r} must be a non-empty string")
    cwd = mapping.get("cwd", "")
    if not isinstance(cwd, str):
        raise _fail(source, "runs.cwd", f"{cwd!r} must be a string")
    timeout = mapping.get("timeout", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise _fail(source, "runs.timeout", f"{timeout!r} must be a positive number")
    if timeout <= 0:
        raise _fail(source, "runs.timeout", f"{timeout!r} must be greater than 0")
    return {"argv": list(argv), "cwd": cwd, "timeout": timeout}


def _validate_vocab(vocab: Any, source: str) -> Dict[str, Dict[str, Any]]:
    mapping = _require_mapping(
        vocab, source, "vocab", "vocab must be a non-empty object of named verbs"
    )
    if not mapping:
        raise _fail(
            source,
            "vocab",
            "vocab must be a non-empty object of named verbs: a resource with "
            "no verb can never be called",
        )
    out: Dict[str, Dict[str, Any]] = {}
    for verb_name, verb in mapping.items():
        if not isinstance(verb_name, str) or _NAME_RE.fullmatch(verb_name) is None:
            raise _fail(
                source,
                "vocab",
                f"{verb_name!r} is not a lowercase [a-z0-9_] verb name",
            )
        base = f"vocab.{verb_name}"
        spec = _require_mapping(verb, source, base, "a verb must be an object")
        _check_closed_keys(spec, _VERB_KEYS, source, f"{base}.")
        declared: Dict[str, Dict[str, Any]] = {}
        for argument in _require_sequence(
            spec.get("arguments", []),
            source,
            f"{base}.arguments",
            "arguments must be a list of argument declarations",
        ):
            arg = _require_mapping(
                argument, source, f"{base}.arguments", "an argument must be an object"
            )
            _check_closed_keys(arg, _ARGUMENT_KEYS, source, f"{base}.arguments.")
            arg_name = arg.get("name")
            if not isinstance(arg_name, str) or _NAME_RE.fullmatch(arg_name) is None:
                raise _fail(
                    source,
                    f"{base}.arguments",
                    f"{arg_name!r} is not a lowercase [a-z0-9_] argument name",
                )
            if arg_name in declared:
                raise _fail(
                    source, f"{base}.arguments", f"duplicate argument {arg_name!r}"
                )
            required = arg.get("required", False)
            if not isinstance(required, bool):
                raise _fail(
                    source,
                    f"{base}.arguments",
                    f"argument {arg_name!r}: required must be a boolean",
                )
            pattern = arg.get("pattern")
            if pattern is not None:
                if not isinstance(pattern, str):
                    raise _fail(
                        source,
                        f"{base}.arguments",
                        f"argument {arg_name!r}: pattern must be a string",
                    )
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise _fail(
                        source,
                        f"{base}.arguments",
                        f"argument {arg_name!r}: pattern {pattern!r} does not compile: {exc}",
                    ) from exc
            declared[arg_name] = {
                "name": arg_name,
                "required": required,
                "pattern": pattern,
            }
        verb_argv = _require_sequence(
            spec.get("argv", []),
            source,
            f"{base}.argv",
            "argv must be a list of strings",
        )
        for item in verb_argv:
            if not isinstance(item, str):
                raise _fail(source, f"{base}.argv", f"{item!r} must be a string")
            if item.count("{") != item.count("}"):
                raise _fail(
                    source,
                    f"{base}.argv",
                    f"{item!r} has an unbalanced placeholder brace",
                )
            for placeholder in _PLACEHOLDER_RE.findall(item):
                if placeholder not in declared:
                    raise _fail(
                        source,
                        f"{base}.argv",
                        f"placeholder {{{placeholder}}} names no declared argument "
                        f"of verb {verb_name!r} (declared: {sorted(declared)})",
                    )
        out[verb_name] = {
            "arguments": list(declared.values()),
            "argv": list(verb_argv),
        }
    return out


def _validate_needs(needs: Any, source: str) -> Dict[str, list]:
    mapping = _require_mapping(
        needs, source, "needs", "needs must be an object"
    )
    _check_closed_keys(mapping, _NEEDS_KEYS, source, "needs.")
    return {
        key: _validate_name_list(mapping.get(key, []), source, f"needs.{key}")
        for key in _NEEDS_KEYS
    }


def _validate_default_policy(policy: Any, source: str) -> Dict[str, str]:
    mapping = _require_mapping(
        policy, source, "default_policy", "default_policy must be an object"
    )
    if not mapping:
        return {}
    from security.resource_catalog import ENTRY_POLICIES, RESOURCE_CATALOG

    out: Dict[str, str] = {}
    for grain, value in mapping.items():
        if grain not in RESOURCE_CATALOG:
            raise _fail(
                source,
                "default_policy",
                f"{grain!r} is not a grain in RESOURCE_CATALOG: a definition may "
                "not name authority the vocabulary does not have",
            )
        if value not in ENTRY_POLICIES:
            raise _fail(
                source,
                "default_policy",
                f"{grain}: {value!r} is not one of {list(ENTRY_POLICIES)}",
            )
        out[grain] = value
    return out


def validate_definition(
    body: Any,
    *,
    source: str,
    builtin_names: Iterable[str] = (),
) -> Dict[str, Any]:
    """Validate one definition body and return its NORMALISED copy.

    Raises :class:`UserResourceInvalid` on the first violation, naming
    *source* and the offending field.  ``builtin_names`` is the no-shadowing
    set (ruling 5); empty means "no built-in names to refuse".
    """
    if not isinstance(body, Mapping):
        raise _fail(source, "<file>", "a user resource definition must be a JSON object")

    if "revision" in body:
        raise _fail(
            source,
            "revision",
            "revision is computed from the definition body and is never "
            "authored; remove the field",
        )
    _check_closed_keys(body, TOP_LEVEL_KEYS, source, "")

    version = body.get("schema_version")
    if isinstance(version, bool) or version != USER_RESOURCES_SCHEMA_VERSION:
        raise _fail(
            source,
            "schema_version",
            f"unknown schema_version {version!r} (this reader reads "
            f"{USER_RESOURCES_SCHEMA_VERSION})",
        )

    name = body.get("name")
    if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
        raise _fail(
            source, "name", f"{name!r} is not a lowercase [a-z0-9_] identifier"
        )
    if name in set(builtin_names):
        raise _fail(
            source,
            "name",
            f"{name!r} shadows a built-in resource name: a user resource may "
            "not redeclare a name the shipped layer already declares",
        )

    for prose_field in ("title", "description"):
        prose = body.get(prose_field, "")
        if not isinstance(prose, str):
            raise _fail(source, prose_field, f"{prose!r} must be a string")

    placement = body.get("placement")
    if placement not in ALLOWED_PLACEMENTS:
        raise _fail(
            source,
            "placement",
            f"{placement!r} is not an allowed placement for a user resource "
            f"(slice 1 is host only: allowed {list(ALLOWED_PLACEMENTS)})",
        )

    runs = _validate_runs(body.get("runs"), source)
    vocab = _validate_vocab(body.get("vocab"), source)
    needs = _validate_needs(body.get("needs", {}), source)

    workspace_switch = body.get("workspace_switch")
    if workspace_switch is not None and not isinstance(workspace_switch, bool):
        raise _fail(
            source,
            "workspace_switch",
            f"{workspace_switch!r} must be a boolean (true when this resource "
            "requires the workspace-level allow_host_resources switch)",
        )

    default_policy = _validate_default_policy(body.get("default_policy", {}), source)

    return {
        "schema_version": USER_RESOURCES_SCHEMA_VERSION,
        "name": name,
        "title": body.get("title", ""),
        "description": body.get("description", ""),
        "placement": placement,
        "runs": runs,
        "vocab": vocab,
        "needs": needs,
        "workspace_switch": workspace_switch,
        "default_policy": default_policy,
    }


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _fail(path.name, "<file>", f"not valid JSON: {exc}") from exc
    except OSError as exc:  # pragma: no cover - unreadable file
        raise _fail(path.name, "<file>", f"unreadable: {exc}") from exc


def load_user_resources(
    directory: Optional[Path] = None,
    *,
    builtin_names: Optional[Iterable[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read, validate and return ``{name: definition}`` for the vault directory.

    *directory* defaults to :func:`user_resources_dir`.  Every definition is
    validated by :func:`validate_definition` and gains its computed
    ``revision``.  A missing or EMPTY directory is REFUSED -- never an empty
    registry (the shipped loader's rule, ``loader.py``).  The result is ordered
    by name.  ``builtin_names`` defaults to :func:`builtin_resource_names`, so
    the no-shadowing rule is on unless a caller narrows it.
    """
    root = Path(directory) if directory is not None else user_resources_dir()
    if not root.is_dir():
        raise UserResourceInvalid(
            f"{root}: directory: no user resource definitions directory "
            "(refusing an empty registry)"
        )
    paths = sorted(root.glob("*.json"))
    if not paths:
        raise UserResourceInvalid(
            f"{root}: directory: no *.json user resource definition found "
            "(refusing an empty registry)"
        )

    shadows = builtin_resource_names() if builtin_names is None else tuple(builtin_names)
    loaded: Dict[str, Dict[str, Any]] = {}
    for path in paths:
        definition = validate_definition(
            _read_json(path), source=path.name, builtin_names=shadows
        )
        if definition["name"] != path.stem:
            raise _fail(
                path.name,
                "name",
                f"the file name stem {path.stem!r} must equal the declared name "
                f"{definition['name']!r} (one file per resource, named "
                "<name>.json)",
            )
        if definition["name"] in loaded:
            raise _fail(
                path.name,
                "name",
                f"duplicate user resource name {definition['name']!r}",
            )
        definition["revision"] = definition_revision(definition)
        loaded[definition["name"]] = definition
    return {name: loaded[name] for name in sorted(loaded)}
