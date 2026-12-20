"""
Workspace purpose presets.

A workspace purpose (``coding`` | ``research`` | ``general``) selects a
default permission map for the workspace resource catalog.  Custom
permission overrides (user-provided) are merged on top of the preset so an
explicit choice always wins.

The ``general`` preset mirrors the catalog defaults, so it stays in sync
with ``agent/config/resource_catalog.json`` automatically.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from agent.config.resource_catalog import catalog_default_permissions

#: Canonical workspace purposes (validated by POST /api/workspace).
WORKSPACE_PURPOSES = ["coding", "research", "general"]

#: Per-purpose preset definitions.  Each preset provides default_permissions
#: (only overrides of the BINARY ceiling base need to be spelled out) and
#: risk_settings (feature switches that shape the workspace risk score).
#:
#: DEFAULT_PERMISSIONS IS THE WORKSPACE CEILING, AND THE CEILING IS BINARY
#: (design §4): ``True`` permits the whole grain, ``False`` denies it.
#: There are no ceiling LEVELS any more, so the legacy read-only / prompted
#: spellings the presets used to carry (``"git": "ask"``, ``"git": "read"``,
#: ``"network": "ask"``, ``"filesystem": "write"``) would now be read as an
#: inexpressible BOUND and would silently DENY the grain.  Every value below
#: is therefore a real bool that ``validate_workspace_permissions`` accepts
#: verbatim.  The read-only DEFAULT of a fresh session is unchanged -- it
#: lives in the SESSION grant (``thoughtmachine.security.SAFE_DEFAULTS``
#: pins ``git``/``filesystem`` to ``"read"``), which is what limits what a
#: session may do inside a permitted grain.
PURPOSE_PRESETS: Dict[str, Dict[str, Any]] = {
    "coding": {
        "default_permissions": {
            # coding PERMITS the grains a coding session needs (git,
            # filesystem, network) and denies the rest.  The legacy intent
            # (git_read: read, git_write: ask, network: ask) cannot be
            # spelled at the ceiling any more: a binary ceiling grants or
            # denies the whole grain, and the interactive ``ask`` policy is
            # a SESSION-level fact that still prompts when a session asks
            # for it.
            "git": True,
            "host_bash": False,
            "container": False,
            "network": True,
            "filesystem": True,
            "mcp": False,
        },
        "risk_settings": {
            "allow_host_resources": False,
        },
    },
    "research": {
        "default_permissions": {
            # research PERMITS git / filesystem / network and denies the
            # rest.  The legacy read-only ceiling (git: read, filesystem:
            # read) is no longer expressible -- the binary ceiling cannot
            # cap a session write grant to the read tier -- so the
            # read-only default is carried by the SESSION grant
            # (``SAFE_DEFAULTS`` pins git/filesystem to ``"read"``).
            "git": True,
            "host_bash": False,
            "container": False,
            "network": True,
            "filesystem": True,
            "mcp": False,
        },
        "risk_settings": {
            "allow_host_resources": False,
        },
    },
    "general": {
        # general keeps the binary ceiling base: git and filesystem are
        # permitted, every other grain is denied.
        "default_permissions": {},  # _BINARY_CEILING_DEFAULTS
        "risk_settings": {
            "allow_host_resources": False,
        },
    },
}


#: The BINARY workspace-ceiling base every preset resolves from (design
#: §4).  ``True`` permits the grain, ``False`` denies it.  The
#: SESSION-grant defaults (``catalog_default_permissions`` / ``SAFE_DEFAULTS``)
#: are levels, NOT ceilings -- feeding them in here would spell ``git: read``
#: and ``filesystem: read``, which the binary ceiling reads as an
#: inexpressible BOUND and DENIES.  git and filesystem are therefore
#: permitted here (their read-only default lives on the session axis).
_BINARY_CEILING_DEFAULTS: Dict[str, Any] = {
    "git": True,
    "filesystem": True,
    "container": False,
    "network": False,
    "mcp": False,
    "host_bash": False,
    "ci": False,
    "credential": False,
    "visual": False,
}


def get_purpose_preset(purpose: str) -> Dict[str, Any]:
    """Return the raw preset dict for *purpose* (empty dict if unknown)."""
    return dict(PURPOSE_PRESETS.get(purpose, {}))


def preset_default_permissions(purpose: str) -> Dict[str, Any]:
    """Return the fully-resolved default CEILING map for *purpose*.

    The base is the BINARY ceiling map (``_BINARY_CEILING_DEFAULTS``); any
    resource the catalog names but the base does not is DENIED
    (fail-closed) rather than silently absent, and the preset's own
    overrides are layered on top.  Every emitted value is a real bool, so
    the workspace-creation path persists a ceiling the binary validator
    accepts verbatim.
    """
    merged: Dict[str, Any] = dict(_BINARY_CEILING_DEFAULTS)
    for name in catalog_default_permissions():
        merged.setdefault(name, False)
    preset = PURPOSE_PRESETS.get(purpose, {})
    merged.update(preset.get("default_permissions", {}))
    return merged


def apply_purpose_preset(
    purpose: str,
    custom_permissions: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve a permission map for *purpose*, merging custom overrides.

    ``custom_permissions`` entries win over the preset defaults.  Unknown
    purposes fall back to the ``general`` preset.
    """
    if purpose not in PURPOSE_PRESETS:
        purpose = "general"
    merged = preset_default_permissions(purpose)
    if custom_permissions:
        merged.update(custom_permissions)
    return merged
