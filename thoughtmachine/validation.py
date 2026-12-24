"""
validation.py — Shared validators for vault-scoped path segments.

Vault-scoped names -- credential names, workspace ids -- become a single path
segment under the vault root (``<vault>/credentials/global/<name>``,
``<vault>/workspaces/<id>``).  A name that is not one segment escapes the
namespace it was scoped to: ``..`` lands on the vault root, ``a/b`` lands two
levels out, and on Windows a backslash does the same.

This module is the one authority for that rule (Inv.6).  It lives in
``thoughtmachine/`` rather than in ``web_ui/backend/global_routes.py``, where
the credential check started, because ``thoughtmachine/`` must not depend on
the HTTP layer: ``global_routes`` imports ``fastapi``, ``pydantic``,
``session``, ``agent`` and ``tools``, while ``workspace_capabilities`` is
imported by the bootstrap path before any of those exist.

Both call sites get an error *message* or ``None`` from here and choose their
own failure mode: the credential routes return the message to the caller,
``workspace_capabilities._workspace_dir`` raises ``ValueError``.

The credential-name SHAPE lives here too (``CREDENTIAL_NAME_RE`` /
``validate_credential_name``): the host port hands a credential name to the
child verbatim as the env KEY, so a name that is not a usable env key can
never be consumed.  One pattern, imported by both the creator
(``web_ui/backend/global_routes.py``) and the consumer
(``thoughtmachine/host_port.py``), so the two can never drift apart.
"""

from __future__ import annotations

import re
from typing import Optional

#: Longest identifier accepted for a vault-scoped path segment.
MAX_SEGMENT_LENGTH = 128


def validate_single_path_segment(
    name: str,
    *,
    kind: str,
    max_length: int = MAX_SEGMENT_LENGTH,
) -> Optional[str]:
    """Return an error message if *name* is not a single safe path segment.

    ``kind`` names the thing being validated and is interpolated into the
    message verbatim, so each caller keeps its existing wording
    ("credential name must not be empty").  ``None`` means acceptable.
    """
    if not name:
        return f"{kind} must not be empty"
    if name == "." or ".." in name or "/" in name or "\\" in name:
        return f"{kind} must be a single path segment"
    if len(name) > max_length:
        return f"{kind} must be at most {max_length} characters"
    return None


#: The ONE credential-name shape.  A credential name is handed to a child
#: process verbatim as its environment KEY (``thoughtmachine/host_port.py``
#: ``_credential_env``), so it has to be a usable env key: a leading upper-case
#: letter, then upper-case letters, digits or underscores.
CREDENTIAL_NAME_PATTERN = r"^[A-Z][A-Z0-9_]*$"

#: Compiled form of :data:`CREDENTIAL_NAME_PATTERN`; the single object both the
#: creator and the consumer match against.
CREDENTIAL_NAME_RE = re.compile(CREDENTIAL_NAME_PATTERN)


def validate_credential_name(
    name: str,
    *,
    kind: str = "credential name",
    max_length: int = MAX_SEGMENT_LENGTH,
) -> Optional[str]:
    """Return an error message if *name* is not a usable credential name.

    Two rules, in this order: it must be a single safe path segment (it becomes
    ``<vault>/credentials/<scope>/<name>``), and it must match
    :data:`CREDENTIAL_NAME_RE` (it becomes the child env KEY verbatim).  ``None``
    means acceptable.
    """
    problem = validate_single_path_segment(name, kind=kind, max_length=max_length)
    if problem is not None:
        return problem
    if not CREDENTIAL_NAME_RE.fullmatch(name):
        return (
            f"{kind} must match {CREDENTIAL_NAME_PATTERN} "
            "(a usable environment variable name: it becomes the child env key "
            "verbatim)"
        )
    return None
