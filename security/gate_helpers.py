"""
gate_helpers.py -- Import-free permission helpers for the security gate.

``resolve_network_mode`` lives here -- and nothing else -- because
``security.security_gate`` and its transitive imports
(``tools.git_info_tool`` -> ``security.sandboxed_execution``) both need it
while forming an import cycle:

    security.security_gate -> (transitively) tools -> tools.git_info_tool
    -> security.sandboxed_execution -> security.security_gate  (cycle!)

This module is a LEAF: it must never import ``security_gate``, ``agent.*``,
``tools.*``, ``thoughtmachine.*`` or any other project module.  That keeps
every importer of it free of a partially-initialized-module ImportError.

The grant comparison that used to live here (``_value_satisfies`` and its
``_ASK_SILENT_MAX_RANK`` boundary) is GONE: it compared every level token of
every grain on one flat rank ladder.  A required level is now satisfied by an
allowed level of the SAME grain only, on that grain's own ordered tier list --
see ``security.permission_axis.level_satisfies`` (a leaf over
``security.resource_catalog``, safe to import from here for the same reason).
"""

from __future__ import annotations


def resolve_network_mode(network_level) -> str:
    """
    Map a session/permission network grant to a Docker ``network_mode``.

    ``True`` and the strings ``"write"`` / ``"outbound"`` (case-insensitive)
    map to ``"bridge"``; everything else (``False``, ``"banned"``, ``"read"``,
    ``"ask"``, ``None``, empty, unknown values) maps to ``"none"``.

    Single source of truth for the network-grant -> ``network_mode`` mapping,
    consumed by ``security.security_gate.resolve_container_config``.
    """
    if network_level is True:
        return "bridge"
    if isinstance(network_level, str) and network_level.lower() in ("write", "outbound"):
        return "bridge"
    return "none"
