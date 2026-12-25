"""Load and validate the one-file-per-resource definitions (design §1.2/§1.6).

This module is the single reader of ``thoughtmachine/resource_definitions/*.json``.
It is **fail-closed**: :func:`load_definitions` raises :class:`DefinitionInvalid`
(naming the definition FILE and the offending FIELD) on the first violation, and
it refuses a missing or empty directory rather than returning an empty registry
-- an empty registry would mean "no resource is known", i.e. every grant dead
(design Part 3, R1 "second risk").

The nine import rules of design §1.6 are enforced here:

1. ``schema_version`` known, and an explicit integer ``order`` (unique in the
   directory) sorts the registry and every generated view;
2. ``name`` unique, lowercase ``[a-z0-9_]``;
3. ``display_only`` exclusivity, and a non-display-only definition carries
   ``entries`` (non-empty) and a ``placement``;
4. ``operations[].tool`` exists in ``tools.TOOL_CLASSES`` and declares that
   resource:entry, both directions (via *tool_declarations*; see below);
5. ``default_policy`` values come from :data:`ENTRY_POLICIES`, the key must be
   an entry, and ``ask`` on an ``ask_meaningful: false`` entry is an error;
6. ``needs.credentials`` names match ``^[A-Z][A-Z0-9_]*$``, are duplicate-free
   and name only known ``needs`` keys -- an IMPORT-TIME REGEX rule and nothing
   more: this loader never reads the vault and never resolves a credential, so
   whether a declared NAME exists in the vault is settled at CALL time by the
   port (``host_port``'s ``CredentialError`` refusal), not here;
7. a non-empty ``needs`` on a ``display_only`` or no-process ``builtin``
   definition is an error;
8. ``workspace_switch`` is ``null``, ``allow_docker`` or ``allow_host_resources``;
9. a definition may not widen a ceiling -- satisfied by construction here: the
   ceiling views (:func:`workspace_ceiling_vocab_view`,
   :func:`workspace_ceiling_allow_tokens_view`) are generated from the same
   definitions, so a definition without a ceiling row is visible in the view.

Plus the ORDER rule: every definition carries an integer ``order``, unique
across the directory, and :func:`load_definitions` returns ``{name: defn}``
IN THAT ORDER (never filesystem/glob order, never alphabetical).  The views
inherit it, so the display order of the resource keys is data, declared once
in the definition files, and a missing/duplicated/non-integer ``order`` is a
refusal rather than a silent alphabetical fallback.

One of the rules needs data this package does not own, so it takes it as an
argument instead of importing it (importing ``tools`` from here would close an
import cycle the moment ``security.resource_catalog`` imports this loader):

* rule 4 -- *tool_declarations*: ``{tool class name: ("resource:entry", ...)}``.
  Absent (the default) the cross-check is skipped; R2 passes
  ``tools.TOOL_CLASSES``.

Rule 6 deliberately takes NO vault data: a name that matches the regex but has
no vault entry is a CALL-TIME refusal (the port's), never an import failure.

The views are pure functions of the loaded definitions and are **content-neutral**
with respect to the literals they replace: same keys, same value types (lists for
``RESOURCE_CATALOG``, tuples for the ceiling views), same order inside a value,
and the resource-key order of the definition's ``order`` field.  (The one
reported difference: ``security.resource_catalog.RESOURCE_CATALOG`` is written
in its own historical insertion order -- ``mcp`` before ``host_bash`` and
``ee_solver`` last -- which no consumer orders on; the definitions carry the
RULED display order pinned by ``tests/test_entry_policy_vocab_n1.py``'s
``RESOURCE_ORDER``.)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

#: Directory holding one ``<name>.json`` per resource (this package).
DEFINITIONS_DIR: Path = Path(__file__).resolve().parent

#: The only definition schema revision this loader understands.
SCHEMA_VERSION: int = 1

#: Closed set of legal definition kinds (design §1.2: only ``resource`` for now).
KINDS: Tuple[str, ...] = ("resource",)

#: Closed set of legal placements (design §1.2: ``docker`` is never emitted).
PLACEMENTS: Tuple[str, ...] = ("container", "host", "sandbox")

#: Closed set of legal per-entry policies -- the same three tokens as
#: ``security.resource_catalog.ENTRY_POLICIES`` (pinned by the parity test).
ENTRY_POLICIES: Tuple[str, ...] = ("deny", "ask", "allow")

#: Closed set of legal workspace switches (design §1.6 rule 8).
WORKSPACE_SWITCHES: Tuple[Optional[str], ...] = (
    None, "allow_docker", "allow_host_resources",
)

#: ``needs.credentials`` names are env var names on the port, never values.
CREDENTIAL_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

_NAME_RE = re.compile(r"^[a-z0-9_]+$")

#: Closed set of keys a grantable definition's ``needs`` block may carry.
_NEEDS_KEYS: Tuple[str, ...] = ("credentials",)

#: Keys a ``display_only`` definition may NOT carry (rule 3 / ruling Q7).
_DISPLAY_ONLY_FORBIDDEN: Tuple[str, ...] = (
    "entries", "placement", "runs", "operations", "needs", "workspace_switch",
    "default_policy", "legacy",
)

#: Closed set of keys a grantable definition's ``legacy`` block may carry.
_LEGACY_KEYS: Tuple[str, ...] = ("session_values", "ceiling")

#: Closed set of keys ``legacy.ceiling`` may carry (``vocab`` is nullable).
_LEGACY_CEILING_KEYS: Tuple[str, ...] = ("vocab", "allow_tokens")


class DefinitionInvalid(ValueError):
    """A resource definition violated the §1.6 import rules.

    Subclasses :class:`ValueError`; the message names the definition FILE and
    the FIELD.  It is the only exception :func:`load_definitions` raises for a
    bad definition.
    """


def _fail(source: str, field: str, message: str) -> "DefinitionInvalid":
    return DefinitionInvalid(f"{source}: {field}: {message}")


def load_definitions(
    directory: Optional[Path] = None,
    *,
    tool_declarations: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read, validate and return ``{name: definition}`` for the directory.

    *directory* defaults to :data:`DEFINITIONS_DIR`; it is read once.  Raises
    :class:`DefinitionInvalid` on the first violation.  A missing or empty
    directory raises too -- never an empty registry.
    """
    root = Path(directory) if directory is not None else DEFINITIONS_DIR
    if not root.is_dir():
        raise DefinitionInvalid(
            f"{root}: directory: no resource definitions directory "
            "(refusing an empty registry)"
        )
    paths = sorted(root.glob("*.json"))
    if not paths:
        raise DefinitionInvalid(
            f"{root}: directory: no *.json resource definition found "
            "(refusing an empty registry)"
        )

    defs: Dict[str, Dict[str, Any]] = {}
    orders: Dict[int, str] = {}
    for path in paths:
        defn = _read_json(path)
        order = _validate_order(path.name, defn)
        if order in orders:
            raise _fail(path.name, "order",
                        f"duplicate order {order} (also used by {orders[order]})")
        orders[order] = path.name
        _validate(defn, path.name, defs, tool_declarations)
        defs[defn["name"]] = defn
    # DISPLAY ORDER IS THE DECLARED ``order``, never the alphabetical glob
    # order the files were read in.
    return {name: defs[name] for name in sorted(defs, key=lambda n: defs[n]["order"])}


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _fail(path.name, "<file>", f"not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise _fail(path.name, "<file>", "a definition must be a JSON object")
    return raw


def _validate_order(source: str, defn: Mapping[str, Any]) -> int:
    """The declared display position: a real int, never a bool, never absent."""
    order = defn.get("order")
    if isinstance(order, bool) or not isinstance(order, int):
        raise _fail(source, "order", f"{order!r} must be an integer")
    return order


def _validate(
    defn: Mapping[str, Any],
    source: str,
    seen: Mapping[str, Any],
    tool_declarations: Optional[Mapping[str, Sequence[str]]],
) -> None:
    # -- rule 1: schema_version ------------------------------------------
    version = defn.get("schema_version")
    if version != SCHEMA_VERSION:
        raise _fail(source, "schema_version",
                    f"unknown schema_version {version!r} (this loader reads {SCHEMA_VERSION})")

    # -- rule 2: name -----------------------------------------------------
    name = defn.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise _fail(source, "name", f"{name!r} is not a lowercase [a-z0-9_] identifier")
    if name in seen:
        raise _fail(source, "name", f"duplicate resource name {name!r} (also defined elsewhere)")

    # -- the schema's required scalar fields ------------------------------
    if defn.get("kind") not in KINDS:
        raise _fail(source, "kind", f"{defn.get('kind')!r} is not one of {KINDS}")
    for field in ("label", "description"):
        if not isinstance(defn.get(field), str) or not defn[field].strip():
            raise _fail(source, field, "a non-empty string is required")
    if not isinstance(defn.get("builtin"), bool):
        raise _fail(source, "builtin", "must be a real boolean")

    display_only = defn.get("display_only", False)
    if not isinstance(display_only, bool):
        raise _fail(source, "display_only", "must be a real boolean (default false)")

    # -- rule 3: display_only exclusivity ---------------------------------
    if display_only:
        for field in _DISPLAY_ONLY_FORBIDDEN:
            if field in defn:
                raise _fail(source, field, "a display_only definition may not carry this field")
        return

    entries = defn.get("entries")
    if not isinstance(entries, list) or not entries:
        raise _fail(source, "entries", "a grantable definition needs at least one entry")
    _entry_meta = _validate_entries(source, entries)

    placement = defn.get("placement")
    if placement is None:
        raise _fail(source, "placement", "required unless display_only")
    if placement not in PLACEMENTS:
        raise _fail(source, "placement", f"{placement!r} is not one of {PLACEMENTS}")

    # -- rule 8: workspace_switch -----------------------------------------
    switch = defn.get("workspace_switch", None)
    if switch not in WORKSPACE_SWITCHES:
        raise _fail(source, "workspace_switch",
                    f"{switch!r} is not one of {WORKSPACE_SWITCHES}")

    # -- rule 5: default_policy -------------------------------------------
    _validate_default_policy(source, defn.get("default_policy", {}), _entry_meta)

    # -- runs ---------------------------------------------------------------
    runs = defn.get("runs")
    if not isinstance(runs, dict) or runs.get("mode") not in ("tool", "builtin"):
        raise _fail(source, "runs", "needs {\"mode\": \"tool\"|\"builtin\"}")
    if runs["mode"] == "tool" and not isinstance(runs.get("tool"), str):
        raise _fail(source, "runs.tool", "a tool-mode definition must name its tool class")
    if runs["mode"] == "builtin" and not isinstance(runs.get("builtin"), str):
        raise _fail(source, "runs.builtin", "a builtin-mode definition must name its builtin")

    # -- rule 7: needs ------------------------------------------------------
    needs = defn.get("needs")
    if needs is None:
        raise _fail(source, "needs", "required unless display_only")
    if not isinstance(needs, dict) or any(
        not isinstance(k, str) for k in needs
    ):
        raise _fail(source, "needs", "must be an object")
    if needs and runs["mode"] == "builtin":
        raise _fail(source, "needs", "a no-process builtin definition may not declare needs")
    _validate_credentials(source, needs)

    # -- rule 4: the tool census -------------------------------------------
    _validate_operations(source, defn.get("operations", []), _entry_meta, tool_declarations)

    # -- the legacy level/ceiling surface ----------------------------------
    _validate_legacy(source, defn)


def _validate_legacy(source: str, defn: Mapping[str, Any]) -> None:
    """Validate the ``legacy`` block the four generated views read.

    A grantable definition MUST carry it: :func:`resource_catalog_view`,
    :func:`workspace_ceiling_vocab_view` and
    :func:`workspace_ceiling_allow_tokens_view` index ``defn["legacy"]``, so a
    missing block would surface as a ``KeyError`` at import instead of a named
    refusal.  ``legacy`` carries the RETIRED level / ceiling-token surface that
    ``security.resource_catalog`` still reads for stored legacy grants:

    * ``session_values`` -- the retired per-session LEVEL vocabulary of
      :data:`security.resource_catalog.RESOURCE_CATALOG`; strings, or REAL
      booleans on the boolean ``container`` grain (``1``/``0``/``"true"`` are
      refused, as ``_value_is_valid`` insists);
    * ``ceiling.vocab`` -- the legacy ceiling token whitelist, or ``null`` for a
      ceiling that was always boolean-only (``container``, ``ee_solver``);
    * ``ceiling.allow_tokens`` -- the legacy spellings that mean ALLOWED.
    """
    legacy = defn.get("legacy")
    if not isinstance(legacy, dict):
        raise _fail(source, "legacy",
                    "a grantable definition needs a ``legacy`` object carrying "
                    "session_values and ceiling (the generated views read it)")
    unknown = sorted(set(legacy) - set(_LEGACY_KEYS))
    if unknown:
        raise _fail(source, "legacy",
                    f"unknown key(s) {unknown} (only {_LEGACY_KEYS} are read)")

    session_values = legacy.get("session_values")
    if not isinstance(session_values, list) or not session_values:
        raise _fail(source, "legacy.session_values",
                    "a non-empty list of legacy level values is required")
    seen: List[Tuple[bool, Any]] = []
    for index, value in enumerate(session_values):
        if isinstance(value, str):
            if not value.strip():
                raise _fail(source, f"legacy.session_values[{index}]",
                            "a non-empty string is required")
        elif not isinstance(value, bool):
            raise _fail(source, f"legacy.session_values[{index}]",
                        f"{value!r} must be a string or a real boolean")
        key = (isinstance(value, bool), value)
        if key in seen:
            raise _fail(source, f"legacy.session_values[{index}]",
                        f"duplicate legacy level value {value!r}")
        seen.append(key)

    ceiling = legacy.get("ceiling")
    if not isinstance(ceiling, dict):
        raise _fail(source, "legacy.ceiling",
                    "must be an object with vocab and allow_tokens")
    unknown = sorted(set(ceiling) - set(_LEGACY_CEILING_KEYS))
    if unknown:
        raise _fail(source, "legacy.ceiling",
                    f"unknown key(s) {unknown} (only {_LEGACY_CEILING_KEYS} are read)")
    if "vocab" not in ceiling:
        raise _fail(source, "legacy.ceiling.vocab",
                    "required: the legacy ceiling token whitelist, or null for a "
                    "boolean-only ceiling")
    vocab = ceiling["vocab"]
    if vocab is not None:
        _validate_legacy_tokens(source, "legacy.ceiling.vocab", vocab)
    _validate_legacy_tokens(source, "legacy.ceiling.allow_tokens",
                            ceiling.get("allow_tokens"))


def _validate_legacy_tokens(source: str, field: str, tokens: Any) -> None:
    """A non-empty, duplicate-free list of non-empty STRING tokens."""
    if not isinstance(tokens, list) or not tokens:
        raise _fail(source, field, "a non-empty list of token strings is required")
    seen: List[str] = []
    for index, token in enumerate(tokens):
        if not isinstance(token, str) or not token.strip():
            raise _fail(source, f"{field}[{index}]",
                        f"{token!r} must be a non-empty string token")
        if token in seen:
            raise _fail(source, f"{field}[{index}]", f"duplicate token {token!r}")
        seen.append(token)


def _validate_entries(source: str, entries: Sequence[Any]) -> Dict[str, bool]:
    """Validate ``entries``; return ``{entry name: ask_meaningful}``."""
    meta: Dict[str, bool] = {}
    for index, entry in enumerate(entries):
        field = f"entries[{index}]"
        if not isinstance(entry, dict):
            raise _fail(source, field, "must be an object")
        ename = entry.get("name")
        if not isinstance(ename, str) or not _NAME_RE.match(ename):
            raise _fail(source, f"{field}.name", f"{ename!r} is not a lowercase [a-z0-9_] identifier")
        if ename in meta:
            raise _fail(source, f"{field}.name", f"duplicate entry {ename!r}")
        if not isinstance(entry.get("label"), str) or not entry["label"].strip():
            raise _fail(source, f"{field}.label", "a non-empty string is required")
        ask_meaningful = entry.get("ask_meaningful", True)
        if not isinstance(ask_meaningful, bool):
            raise _fail(source, f"{field}.ask_meaningful", "must be a real boolean")
        meta[ename] = ask_meaningful
    return meta


def _validate_default_policy(
    source: str, policy: Any, entry_meta: Mapping[str, bool],
) -> None:
    if not isinstance(policy, dict):
        raise _fail(source, "default_policy", "must be an object")
    for entry, value in policy.items():
        if entry not in entry_meta:
            raise _fail(source, f"default_policy.{entry}",
                        f"{entry!r} is not an entry of this definition")
        if value not in ENTRY_POLICIES:
            raise _fail(source, f"default_policy.{entry}",
                        f"{value!r} is not one of {ENTRY_POLICIES}")
        if value == "ask" and not entry_meta[entry]:
            raise _fail(source, f"default_policy.{entry}",
                        "'ask' is not meaningful for this entry (ask_meaningful: false)")


def _validate_credentials(source: str, needs: Mapping[str, Any]) -> None:
    """Validate ``needs``: closed key set, then the credential NAME list.

    IMPORT-TIME REGEX ONLY.  This loader never imports the vault reader, never
    lists a vault directory and never resolves a credential value, so a name
    that matches ``^[A-Z][A-Z0-9_]*$`` but has no vault entry is admitted here
    and REFUSED AT CALL TIME by the port (``host_port``'s ``CredentialError``
    refusal, which writes a ``refused`` audit line and spawns no child).  The
    names are the port's child env KEYS, never values.
    """
    unknown = sorted(set(needs) - set(_NEEDS_KEYS))
    if unknown:
        raise _fail(source, "needs",
                    f"unknown key(s) {unknown} (only {_NEEDS_KEYS} are read)")
    if "credentials" not in needs:
        return
    names = needs["credentials"]
    # No ``or []``: a falsy non-list ({}, "", 0) is a MALFORMED declaration,
    # not an empty one.
    if not isinstance(names, list):
        raise _fail(source, "needs.credentials", "must be a list of credential NAMES")
    seen: List[str] = []
    for cred in names:
        if not isinstance(cred, str) or not CREDENTIAL_NAME_RE.match(cred):
            raise _fail(source, "needs.credentials",
                        f"{cred!r} does not match ^[A-Z][A-Z0-9_]*$")
        if cred in seen:
            raise _fail(source, "needs.credentials",
                        f"duplicate credential name {cred!r}")
        seen.append(cred)


def _validate_operations(
    source: str,
    operations: Any,
    entry_meta: Mapping[str, bool],
    tool_declarations: Optional[Mapping[str, Sequence[str]]],
) -> None:
    if not isinstance(operations, list):
        raise _fail(source, "operations", "must be a list of {tool, op, entry} rows")
    for index, row in enumerate(operations):
        field = f"operations[{index}]"
        if not isinstance(row, dict):
            raise _fail(source, field, "must be an object")
        entry = row.get("entry")
        if entry not in entry_meta:
            raise _fail(source, f"{field}.entry",
                        f"{entry!r} is not an entry of this definition")
        if not isinstance(row.get("tool"), str) or not row["tool"]:
            raise _fail(source, f"{field}.tool", "must name a tool class")
        if not isinstance(row.get("op"), str) or not row["op"]:
            raise _fail(source, f"{field}.op", "must name an operation ('*' for any)")
        if tool_declarations is None:
            continue  # rule 4 needs tools.TOOL_CLASSES; supplied by R2
        declared = tool_declarations.get(row["tool"])
        if declared is None:
            raise _fail(source, f"{field}.tool",
                        f"{row['tool']!r} is not in tools.TOOL_CLASSES")
        if f"{source_ns(source)}:{entry}" not in set(declared):
            raise _fail(source, f"{field}.tool",
                        f"{row['tool']!r} does not declare {source_ns(source)}:{entry}")


def source_ns(source: str) -> str:
    """The resource name a definition file declares (rule 4 helper)."""
    return Path(source).stem


# ──────────────────────────────────────────────────────────────────────────
# Generated views (design §1.6).  Plain, module-level constants once
# security/resource_catalog.py imports them (slice 1b); here they are pure
# functions of the loaded definitions, so the parity test can compare.
# ──────────────────────────────────────────────────────────────────────────


def resource_catalog_view(defs: Mapping[str, Mapping[str, Any]]) -> Dict[str, List[Any]]:
    """``RESOURCE_CATALOG``: resource -> the legacy per-session scalar values."""
    return {
        name: list(defn["legacy"]["session_values"])
        for name, defn in defs.items()
        if not defn.get("display_only", False)
    }


def entry_vocab_view(
    defs: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """``ENTRY_VOCAB``: resource -> ordered ``entry -> {label, ask_meaningful}``."""
    return {
        name: {
            entry["name"]: {
                "label": entry["label"],
                "ask_meaningful": entry.get("ask_meaningful", True),
            }
            for entry in defn["entries"]
        }
        for name, defn in defs.items()
        if not defn.get("display_only", False)
    }


def workspace_ceiling_vocab_view(
    defs: Mapping[str, Mapping[str, Any]],
) -> Dict[str, tuple]:
    """``WORKSPACE_CEILING_VOCAB``: only resources carrying a ceiling vocabulary."""
    view: Dict[str, tuple] = {}
    for name, defn in defs.items():
        if defn.get("display_only", False):
            continue
        vocab = (defn.get("legacy") or {}).get("ceiling", {}).get("vocab")
        if vocab is not None:
            view[name] = tuple(vocab)
    return view


def workspace_ceiling_allow_tokens_view(
    defs: Mapping[str, Mapping[str, Any]],
) -> Dict[str, tuple]:
    """``WORKSPACE_CEILING_ALLOW_TOKENS``: resource -> legacy ALLOW tokens."""
    return {
        name: tuple((defn.get("legacy") or {}).get("ceiling", {}).get("allow_tokens", ()))
        for name, defn in defs.items()
        if not defn.get("display_only", False)
    }


def deny_entries_view(defs: Mapping[str, Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    """``_deny_entries``: every entry of every resource, policy ``deny``.

    A PURE deny map -- the declared ``default_policy`` is deliberately NOT
    merged in.  This view is the explicit fail-closed fallback
    (``security.resource_catalog._deny_entries``), reached precisely when a
    grant is unreadable; folding a ``default_policy`` of ``allow`` (or
    ``ask``) into it would turn the fallback into a WIDENING table.
    """
    return {
        resource: {entry: "deny" for entry in vocab}
        for resource, vocab in entry_vocab_view(defs).items()
    }
