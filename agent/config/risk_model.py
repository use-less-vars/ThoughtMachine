"""
Workspace risk model.

Computes a numeric risk score and a human-readable level for a workspace
permission map (see ``agent/config/resource_catalog.py`` for the resource
grains — the six canonical workspace resources) combined with the workspace
feature switches (``allow_host_resources``).

Scoring rules (deterministic, additive):

The workspace ceiling is BINARY: a resource is granted only when its value
is truthy (``True``).  A denied ceiling (``False``) and the legacy deny token
``"banned"`` are both "not granted" and contribute nothing.

- a granted catalog resource with ``risk_level == "high"`` adds +25;
- a granted catalog resource with ``risk_level == "medium"`` adds +8;
- the ``git`` resource granted at the legacy level ``write`` or
  ``write_on_feature_branch`` adds +10 (repo mutation).  A binary ``git:
  True`` ceiling permits the git grain but names no level, so the level --
  and the +10 -- is decided by the SESSION grant, not by the ceiling;
- ``allow_host_resources=True`` adds +20;
- every granted permission adds +1.

Levels: score < 20 → ``low``; < 45 → ``medium``; otherwise ``high``.

Sanity: all-banned → 0 → low; catalog defaults → 11 → low; full grants +
host resources → high.
"""

from typing import Any, Dict, List, Optional

from agent.config.resource_catalog import (
    catalog_default_permissions,
    catalog_entry,
)
from agent.config.workspace_purpose import apply_purpose_preset


def _entry_granted(name: str, level: Any) -> bool:
    """True when the workspace permission *level* for *name* GRANTS it.

    Two NON-vocabulary shapes are answered first, both unchanged: ``False``
    and the retired ``"banned"`` token grant nothing, and a binary ceiling
    ``True`` grants the resource.

    A resource declared in ``security.resource_catalog.ENTRY_VOCAB`` is read
    through ``normalize_session_grant`` -- THE single session-grant reader --
    so a retired scalar (``"write"``, ``"allow"`` ...) and the canonical ENTRY
    MAP score the same way: the resource counts as granted when ANY of its
    entries carries an ``allow`` or ``ask`` policy.  An unreadable value
    normalizes to an explicit ``deny`` on every entry and therefore grants
    nothing (fail closed).

    A name outside that vocabulary keeps the legacy predicate: granted unless
    it is ``False`` or the retired ``"banned"`` token.
    """
    from security.resource_catalog import ENTRY_VOCAB, normalize_session_grant

    if level is False or level == "banned":
        return False
    if name not in ENTRY_VOCAB:
        # Outside the canonical vocabulary: granted unless the legacy deny
        # above named it.
        return True
    if level is True:
        # The workspace ceiling is BINARY per resource: ``True`` permits the
        # resource without naming an entry, and grants it here too.
        return True
    entries = normalize_session_grant(name, level)
    return any(policy in ("allow", "ask") for policy in entries.values())


def _resolve_permissions(
    permissions: Optional[Dict[str, str]],
    purpose: Optional[str],
) -> Dict[str, str]:
    """Fill an empty permission map from the purpose preset / catalog defaults."""
    if permissions:
        return dict(permissions)
    if purpose:
        return apply_purpose_preset(purpose)
    return catalog_default_permissions()


def compute_workspace_risk(
    permissions: Optional[Dict[str, str]] = None,
    allow_host_resources: bool = False,
    purpose: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute ``{level, score, factors, granted_count}`` for a workspace.

    ``permissions`` is a ``{resource_name: level}`` map.  When it is empty
    or None, the *purpose* preset (or catalog defaults) supplies the map.
    """
    perms = _resolve_permissions(permissions, purpose)

    score = 0
    granted_count = 0
    factors: List[Dict[str, Any]] = []

    for name, level in perms.items():
        if not _entry_granted(name, level):
            continue
        granted_count += 1
        score += 1
        entry = catalog_entry(name)
        risk = (entry or {}).get("risk_level", "low")
        if risk == "high":
            score += 25
            factors.append(
                {
                    "resource": name,
                    "level": level,
                    "weight": 25,
                    "reason": f"high-risk resource '{name}' granted ({level})",
                }
            )
        elif risk == "medium":
            score += 8
            factors.append(
                {
                    "resource": name,
                    "level": level,
                    "weight": 8,
                    "reason": f"medium-risk resource '{name}' granted ({level})",
                }
            )
        if name == "git" and level in ("write", "write_on_feature_branch"):
            score += 10
            factors.append(
                {
                    "resource": name,
                    "level": level,
                    "weight": 10,
                    "reason": "git write grants repository mutation",
                }
            )
    if allow_host_resources:
        score += 20
        factors.append(
            {
                "resource": "allow_host_resources",
                "level": "true",
                "weight": 20,
                "reason": "host resource access enabled",
            }
        )

    if score < 20:
        level = "low"
    elif score < 45:
        level = "medium"
    else:
        level = "high"

    return {
        "level": level,
        "score": score,
        "factors": factors,
        "granted_count": granted_count,
    }


def risk_level_for_permissions(
    permissions: Optional[Dict[str, str]] = None,
    allow_host_resources: bool = False,
    purpose: Optional[str] = None,
) -> str:
    """Return just the risk level string (``low`` | ``medium`` | ``high``)."""
    return compute_workspace_risk(
        permissions=permissions,
        allow_host_resources=allow_host_resources,
        purpose=purpose,
    )["level"]
