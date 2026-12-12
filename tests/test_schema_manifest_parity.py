"""Manifest <-> model parity: every field the code owns must be declared.

WHY THIS IS NOT A STYLE TEST
----------------------------
``agent/config/schema_manifest.json`` drives a repair engine that *deletes*:

1. ``agent/config/vault_drift.py:343-360`` -- for a dict-shaped vault file with
   a declared schema, every top-level key absent from ``fields`` is reported as
   drift ``{"issue": "undeclared field"}``.
2. ``thoughtmachine/vault_repair.py:450-453`` -- that issue maps to category
   ``unknown_top_key`` with ``classification: "machine_apply"``.
3. ``thoughtmachine/vault_repair.py:1153-1174`` -- ``--apply`` quarantines the
   value and REMOVES the key from the file (``_remove_node`` then
   ``_atomic_write_json_file``), i.e. "repair" == "delete".

The only guard is ``_ENGINE_READ_KEYS`` (``thoughtmachine/vault_repair.py:97``),
a three-name safety net consulted at ``vault_repair.py:1160`` / ``:1178``.

So a pydantic/dataclass field the engine reads, but the manifest does not
declare, is one ``vault_repair --apply`` away from being deleted from a real
vault.  The reverse direction matters too: a declared field with no model
counterpart is validated by the drift checker against a schema nothing can
satisfy (and ``missing_field`` backfill would inject a key the model forbids).

FILE <-> OWNER MAP (measured; see the accompanying report for the full table)
----------------------------------------------------------------------------
``agent_config.json``              -> ``AgentConfig``            agent/config/models.py:237
``sessions/*/config.json``         -> ``SessionConfig``         agent/config/session_config.py:72
``workspaces/*/capabilities.json`` -> ``WorkspaceCapabilities``  thoughtmachine/workspace_capabilities.py:60
``workspaces/*/config.json``       -> NO MODEL.  Read as plain dicts by
                                      tools/host_resource_policy.py:23,
                                      thoughtmachine/host_port.py:718,
                                      infra/container_env.py:68.
``user/defaults.json``,
``workspaces/*/defaults.json``,
``system/factory_defaults.json``   -> NO MODEL.  Dict-merged for display by
                                      agent/config/config_manager.py:37-88.
``providers.json``,
``system/providers.json``          -> ``ProviderProfile`` agent/config/provider_profile.py,
                                      but only the ``profiles`` LIST is declared;
                                      the per-profile dicts are opaque to the
                                      drift checker (no deletion risk).
``vault_version.json``, ``system/checksystem_allowlist.json``, ``state/*``,
``logs/*``, ``*.txt``, ``global/*.md``, ``workspaces/*/Dockerfile``,
``workspaces/*/domain_allowlist.json`` -> NO MODEL (scalar/list files).
"""

import json
from pathlib import Path

from pydantic import ValidationError

from agent.config.models import AgentConfig
from agent.config.session_config import SessionConfig
from security.resource_catalog import RESOURCE_CATALOG
from thoughtmachine import vault_repair
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "agent" / "config" / "schema_manifest.json"


# ── Engine-read exemptions: the ONE place an undeclared key is tolerable ──────
#
# These names encode ``thoughtmachine/vault_repair.py:97``
# (``_ENGINE_READ_KEYS``) verbatim, each with the reason it must never be
# machine-removed.  A value the engine itself consumes is not a tool-facing
# grant: deleting it does not tidy a config file, it disables working
# behaviour.  ``_ENGINE_READ_KEYS`` is the independent safety net for exactly
# that; this dict is its parity pin.
ENGINE_READ_EXEMPTIONS = {
    # WHY: ``True`` folds to ``git: write`` at load --
    # agent/config/models.py (migrate_git_allow_worktree_commits) and
    # agent/config/session_config.py:104-116 (migrate_legacy_git_fields).
    # There is NO manifest entry that declares it (it survives only inside the
    # ``git_write`` description, schema_manifest.json:1001), so without this
    # exemption ``--apply`` would delete an active git-write grant.
    "git_allow_worktree_commits": "legacy engine-read flag folded to git 'write' at load",
    # WHY: the host_bash cwd-containment anchor, read by
    # thoughtmachine/host_port.py (_workspace_root) and gated at :718.
    # Deleting it breaks every supervised host-shell command.
    "root": "host_bash cwd-containment anchor (thoughtmachine/host_port.py)",
    # WHY: the commit author pin, read by
    # tools/git_write_tool.py (_workspace_git_identity) and exported by
    # infra/container_env.py:68.  Deleting it breaks commits.
    "git_identity": "commit author pin (tools/git_write_tool.py)",
}

# The engine-read keys that the manifest DOES declare (both on
# ``workspaces/*/config.json``), i.e. double-protected: declared AND exempt.
DECLARED_ENGINE_READ_KEYS = ("root", "git_identity")
_DECLARING_ENTRY = "workspaces/*/config.json"


# ── Load-time legacy aliases: declared, still ACCEPTED, no longer model fields ──
#
# The reverse leg of the parity check ("declared but not on the model") is a real
# hazard: a declared key the model cannot accept makes the drift checker
# validate/backfill a schema nothing can satisfy.  These keys are the ONE
# tolerable shape of that, and each needs its own WHY here:
#
# They must stay DECLARED (real vaults still carry them, and an undeclared
# top-level key is ``unknown_top_key`` + ``machine_apply``, i.e. quarantined and
# deleted by ``--apply`` -- thoughtmachine/vault_repair.py:1153-1174), but they
# are no longer ``model_fields`` because a ``mode='before'`` validator pops them
# at load.  This is NOT a licence to forget them:
# ``test_legacy_tolerated_keys_are_still_accepted_by_their_model`` re-checks
# that every tolerated key is still accepted by its model, so the day a folding
# validator is removed the manifest cannot keep advertising a rejected key.
LEGACY_TOLERATED_DECLARATIONS = {
    # WHY: legacy alias for ``timeout_seconds``, folded at load --
    # agent/config/models.py:458-472 (``map_agent_soft_budget_seconds``), and
    # re-injected on the way out by agent/config/loader.py:332-337 so a legacy
    # file keeps its budget instead of silently reverting to the default.
    "agent_config.json": frozenset({"agent_soft_budget_seconds"}),
    # WHY: session-side legacy git grains and the retired host-shell flag --
    # agent/config/session_config.py:87-118 (``migrate_legacy_git_fields``:
    # ``git_read`` dropped, ``git_write == 'write'`` folded into
    # ``session_permissions['git'] = 'write'``) and :120-125
    # (``drop_legacy_allow_host_resources``).
    "sessions/*/config.json": frozenset({"allow_host_resources", "git_read", "git_write"}),
}

# Probe value per tolerated key: a VALID value on that key's own axis, so the
# acceptance test cannot pass on a validator that silently swallows garbage.
_LEGACY_KEY_PROBE_VALUES = {
    "agent_soft_budget_seconds": 300,
    "allow_host_resources": True,
    "git_read": "read",
    "git_write": "write",
}

# The model that owns each entry's keys: a tolerated key must be accepted by
# exactly the model its manifest entry documents.
_MODEL_BY_ENTRY = {
    "agent_config.json": AgentConfig,
    "sessions/*/config.json": SessionConfig,
}


def _manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _declared_fields(entry_key):
    """Top-level declared field names of one manifest entry (order preserved)."""
    files = _manifest()["files"]
    assert entry_key in files, (
        "schema_manifest.json has no %r entry; the parity table is stale" % entry_key
    )
    entry = files[entry_key]
    assert entry.get("root_type") == "dict", (
        "%r is root_type=%r, not 'dict' -- _declared_fields() cannot diff it"
        % (entry_key, entry.get("root_type"))
    )
    return list(entry.get("fields") or {})


_UNDECLARED_TEMPLATE = (
    "{n} field(s) owned by {owner} ({ref}) are NOT declared in "
    "schema_manifest.json['files'][{entry!r}]:\n"
    "    {fields}\n"
    "  -> VaultDriftChecker reports each as 'undeclared field' "
    "(agent/config/vault_drift.py:343-360)\n"
    "  -> vault_repair maps that to category 'unknown_top_key' with "
    "classification 'machine_apply'\n"
    "     (thoughtmachine/vault_repair.py:450-453)\n"
    "  -> vault_repair --apply QUARANTINES AND DELETES the key "
    "(thoughtmachine/vault_repair.py:1153-1174)\n"
    "  FIX: declare each field on that manifest entry."
)

_STALE_TEMPLATE = (
    "{n} field(s) are declared in schema_manifest.json['files'][{entry!r}] "
    "but do not exist on {owner} ({ref}):\n"
    "    {fields}\n"
    "  -> the drift checker validates/backfills a schema the model cannot "
    "accept (declared-but-gone fields are never repaired correctly)\n"
    "  FIX: remove them from the manifest, or restore the model field.  The only "
    "tolerated exception is a load-time legacy alias its model still ACCEPTS: "
    "pin it in LEGACY_TOLERATED_DECLARATIONS (the filter in _assert_parity)."
)


def _assert_parity(entry_key, owner_fields, owner_name, owner_ref):
    declared = _declared_fields(entry_key)
    declared_set = set(declared)
    owner_set = set(owner_fields)
    undeclared = [f for f in owner_fields if f not in declared_set]
    tolerated = LEGACY_TOLERATED_DECLARATIONS.get(entry_key, frozenset())
    stale = [f for f in declared if f not in owner_set and f not in tolerated]

    problems = []
    if undeclared:
        problems.append(_UNDECLARED_TEMPLATE.format(
            n=len(undeclared), owner=owner_name, ref=owner_ref,
            entry=entry_key, fields=", ".join(undeclared),
        ))
    if stale:
        problems.append(_STALE_TEMPLATE.format(
            n=len(stale), entry=entry_key, owner=owner_name, ref=owner_ref,
            fields=", ".join(stale),
        ))
    assert not problems, "\n\n".join(problems)


# ── Declared-model parity ────────────────────────────────────────────────────


def test_agent_config_manifest_parity():
    """``agent_config.json`` must declare exactly ``AgentConfig``'s 52 fields."""
    _assert_parity(
        "agent_config.json",
        list(AgentConfig.model_fields),
        "AgentConfig",
        "agent/config/models.py:237 (extra='forbid' at :717)",
    )


def test_session_config_manifest_parity():
    """``sessions/*/config.json`` must declare exactly ``SessionConfig``'s fields."""
    _assert_parity(
        "sessions/*/config.json",
        list(SessionConfig.model_fields),
        "SessionConfig",
        "agent/config/session_config.py:72 (extra='forbid')",
    )


def test_workspace_capabilities_manifest_parity():
    """``workspaces/*/capabilities.json`` must declare every dataclass field."""
    _assert_parity(
        "workspaces/*/capabilities.json",
        list(WorkspaceCapabilities.__dataclass_fields__),
        "WorkspaceCapabilities",
        "thoughtmachine/workspace_capabilities.py:60",
    )


# ── session_permissions: an opaque dict hides the whole grant vocabulary ─────


def test_session_permissions_model_matches_catalog():
    """``SessionPermissions`` keys are exactly ``RESOURCE_CATALOG`` keys.

    Key SETS are compared, not order: the model groups the grains differently
    (container first, ``thoughtmachine/security.py:137``) than the catalog
    (git first, ``security/resource_catalog.py:141``), and ordering carries no
    contract.
    """
    model_keys = set(SessionPermissions.model_fields)
    catalog_keys = set(RESOURCE_CATALOG)
    assert model_keys == catalog_keys, (
        "SessionPermissions (thoughtmachine/security.py:107) and "
        "RESOURCE_CATALOG (security/resource_catalog.py:141) disagree:\n"
        "  model only  : %s\n  catalog only: %s"
        % (sorted(model_keys - catalog_keys), sorted(catalog_keys - model_keys))
    )


def test_session_permissions_declares_every_catalog_grain():
    """Each of the 9 catalog grains must be a DECLARED sub-field, not prose.

    Both manifest entries declare ``session_permissions`` as an opaque
    ``{"type": "dict"}`` with no ``fields``, so the drift checker can never
    validate a grain name or level -- and the entry descriptions still list
    only the six pre-unification grains.
    """
    manifest = _manifest()["files"]
    grains = list(RESOURCE_CATALOG)
    problems = []

    for entry_key in ("agent_config.json", "sessions/*/config.json"):
        spec = manifest[entry_key]["fields"]["session_permissions"]
        declared = list(spec.get("fields") or {})
        missing = [g for g in grains if g not in declared]
        if missing:
            problems.append(
                "%s: session_permissions declares type=%r with %d sub-field(s); "
                "%d authoritative grain(s) are undeclared: %s\n"
                "  (authoritative list: security/resource_catalog.py:141 "
                "RESOURCE_CATALOG == thoughtmachine/security.py:107 "
                "SessionPermissions)"
                % (entry_key, spec.get("type"), len(declared), len(missing),
                   ", ".join(missing))
            )
        unmentioned = [g for g in grains if g not in (spec.get("description") or "")]
        if unmentioned:
            problems.append(
                "%s: the session_permissions description never names %d grain(s): %s\n"
                "  description=%r"
                % (entry_key, len(unmentioned), ", ".join(unmentioned),
                   spec.get("description"))
            )

    assert not problems, "\n\n".join(problems)


def test_repair_engine_session_vocab_covers_catalog_grains():
    """ADJACENT GUARD: ``vault_repair``'s session vocab must cover every grain.

    ``thoughtmachine/vault_repair.py:71`` pins
    ``SESSION_VOCAB = ("git", "filesystem", "container", "network", "mcp",
    "host_bash")`` -- six of the nine catalog grains.  Any other key in a
    session/agent permission dict falls into
    ``vault_repair.py:696-699``:

        elif k not in SESSION_VOCAB_SET:
            category="unknown_nested_key", classification="machine_apply",
            message='Unknown permission key ... cleanup would drop it'

    which ``--apply`` then deletes (``vault_repair.py:1153-1174``); only
    ``_ENGINE_READ_KEYS`` (:97) is exempt.  A valid ``credential: use``,
    ``ci: read`` or ``visual: view`` grant is therefore *dropped as "unknown"*.
    """
    missing = [g for g in RESOURCE_CATALOG if g not in set(vault_repair.SESSION_VOCAB)]
    assert not missing, (
        "%d authoritative permission grain(s) are absent from "
        "thoughtmachine/vault_repair.py:71 SESSION_VOCAB=%r: %s\n"
        "  -> vault_repair.py:696-699 flags them as 'unknown_nested_key' with "
        "classification 'machine_apply'\n"
        "     ('Unknown permission key ... cleanup would drop it')\n"
        "  -> vault_repair.py:1153-1174 then removes them under --apply, so a "
        "VALID grant is deleted.\n"
        "  CEILING_VOCAB (:74) is likewise missing: %s"
        % (len(missing), tuple(vault_repair.SESSION_VOCAB), ", ".join(missing),
           ", ".join(g for g in RESOURCE_CATALOG if g not in set(vault_repair.CEILING_VOCAB)))
    )


# ── The exemption list itself ───────────────────────────────────────────────


def test_engine_read_exemptions_match_repair_engine():
    """This file's documented exemptions must equal ``_ENGINE_READ_KEYS``."""
    engine = set(vault_repair._ENGINE_READ_KEYS)
    documented = set(ENGINE_READ_EXEMPTIONS)
    assert engine == documented, (
        "engine-read exemptions drifted from thoughtmachine/vault_repair.py:97:\n"
        "  repair engine only : %s\n  documented here    : %s\n"
        "Every exemption needs a WHY comment here before it may be added there "
        "(and vice versa): an unexempted engine-read key is deleted by --apply."
        % (sorted(engine - documented), sorted(documented - engine))
    )


def test_declared_engine_read_keys_are_declared_and_exempt():
    """``root`` / ``git_identity`` must stay declared on every loop of the net."""
    declared = set(_declared_fields(_DECLARING_ENTRY))
    lost = [k for k in DECLARED_ENGINE_READ_KEYS if k not in declared]
    assert not lost, (
        "%s no longer declares engine-read key(s) %s; they would re-enter the "
        "'undeclared field' -> machine_apply -> delete path "
        "(vault_repair.py:1153-1174) and rely solely on _ENGINE_READ_KEYS "
        "(vault_repair.py:97)."
        % (_DECLARING_ENTRY, ", ".join(lost))
    )
    unexempt = [k for k in DECLARED_ENGINE_READ_KEYS if k not in ENGINE_READ_EXEMPTIONS]
    assert not unexempt, (
        "%s are declared but missing from ENGINE_READ_EXEMPTIONS; the manifest "
        "declaration and the repair safety net must both hold."
        % ", ".join(unexempt)
    )


# ── The tolerated legacy aliases must still LOAD ──────────────────────────────


def test_legacy_tolerated_keys_are_still_accepted_by_their_model():
    """Tolerating a *declaration* must never tolerate a key the model REJECTS.

    ``LEGACY_TOLERATED_DECLARATIONS`` relaxes only the manifest leg.  Both
    models are ``extra='forbid'`` (agent/config/models.py:717,
    agent/config/session_config.py:85), so a tolerated key survives the load
    solely because a ``mode='before'`` validator pops it first.  Remove that
    validator and the manifest would keep declaring a key pydantic refuses: the
    drift checker would call the file valid and the load would then fail.  So
    every tolerated key must still be (a) declared on its entry and (b)
    ACCEPTED by its model with a valid probe value.
    """
    declared_by_entry = {
        entry_key: set(_declared_fields(entry_key))
        for entry_key in LEGACY_TOLERATED_DECLARATIONS
    }
    problems = []
    for entry_key, keys in sorted(LEGACY_TOLERATED_DECLARATIONS.items()):
        model = _MODEL_BY_ENTRY[entry_key]
        for key in sorted(keys):
            if key not in declared_by_entry[entry_key]:
                problems.append(
                    "%s: %r is listed in LEGACY_TOLERATED_DECLARATIONS but the "
                    "manifest no longer declares it -- drop the stale exemption "
                    "(a tolerance with nothing to tolerate hides a real drift)."
                    % (entry_key, key)
                )
                continue
            probe = _LEGACY_KEY_PROBE_VALUES.get(key)
            if probe is None:
                problems.append(
                    "%s: %r has no probe value in _LEGACY_KEY_PROBE_VALUES, so "
                    "its acceptance cannot be checked." % (entry_key, key)
                )
                continue
            try:
                model(**{key: probe})
            except ValidationError as exc:
                problems.append(
                    "%s: %r is declared and tolerated here, but %s (extra='forbid') "
                    "rejects it with probe value %r:\n    %s\n"
                    "  -> the drift checker would call such a file valid and the "
                    "load would then fail.\n"
                    "  FIX: drop the manifest declaration and this exemption, or "
                    "restore the folding validator."
                    % (entry_key, key, model.__name__, probe,
                       str(exc).splitlines()[0])
                )

    assert not problems, "\n\n".join(problems)

