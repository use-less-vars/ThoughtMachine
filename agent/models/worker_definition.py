"""
Pydantic V2 model for worker definitions.

A WorkerDefinition describes a reusable worker configuration that
can be spawned as a background agent. Optional fields default to
``None`` and inherit session-level values at spawn time.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


#: The single definition of the ``permission_footprint`` deprecation message.
_PERMISSION_FOOTPRINT_DEPRECATION = (
    "Worker definition field 'permission_footprint' (on-disk alias "
    "'worker_permissions')=%r is DEPRECATED and will be removed: workers "
    "inherit the session grant, so a worker definition must not declare "
    "permissions of its own.  The declared value is still honoured for now."
)

_logger = logging.getLogger(__name__)


def warn_permission_footprint_deprecated(data: Any, *keys: str) -> None:
    """Log the one deprecation warning for a load that SUPPLIED the field.

    Presence is decided on the RAW input, never on the resolved value: the
    field now defaults to an empty dict, so a value test cannot tell a
    defaulted ``{}`` from an explicitly supplied ``{}`` and would warn on every
    worker in the system forever -- noise that trains people to ignore it.  An
    explicitly supplied empty footprint IS a declaration and warns; a ``null``
    is the serialised form of "not declared" and does not.

    Every model that still tolerates the deprecated field routes through this
    helper, once per load (never once per key), so both the message and the
    presence rule have exactly one definition.
    """
    if not isinstance(data, dict):
        return
    for key in keys:
        if key in data and data[key] is not None:
            _logger.warning(_PERMISSION_FOOTPRINT_DEPRECATION, data[key])
            return


class WorkerDefinition(BaseModel):
    """
    Reusable worker configuration.

    All fields are flat (no nesting).  Optional fields (``timeout_seconds``,
    ``max_turns``, etc.) default to ``None``, meaning the value is inherited
    from the spawning session at spawn time.  ``system_prompt`` is required
    and is never inherited from the main agent (workers always get their own
    prompt).
    """

    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(
        description="Unique name for this worker definition."
    )
    description: str = Field(
        description="Human-readable description of what this worker does."
    )
    system_prompt: str = Field(
        description="System prompt used to initialise the worker agent."
    )
    tools: list[str] = Field(
        description="List of tool names this worker is allowed to call."
    )
    permission_footprint: Optional[dict[str, str]] = Field(
        default_factory=dict,
        alias="worker_permissions",
        description=(
            'DEPRECATED -- will be removed.  The permission categories this '
            'worker was allowed to use, e.g. ``{"filesystem": "read"}``.  '
            'Workers inherit the session grant, so a worker definition must '
            'not declare permissions of its own; the value is still honoured '
            'for now so that existing data keeps loading.'
        )
    )
    timeout_seconds: Optional[int] = Field(
        default=None,
        description="Maximum wall-clock time for a single worker turn."
    )
    max_retries: Optional[int] = Field(
        default=None,
        description=(
            'Per-worker retry limit for a single worker turn. '
            'None means the value is inherited from the spawning session '
            '(session_config.worker_max_retries, default WORKER_MAX_RETRIES).'
        )
    )
    max_turns: Optional[int] = Field(
        default=None,
        description="Maximum number of turns before the worker stops."
    )
    temperature: Optional[float] = Field(
        default=None,
        description="LLM temperature override for this worker."
    )
    max_tokens: Optional[int] = Field(
        default=None,
        description=(
            'Maximum number of tokens for worker LLM responses. '
            'None means the worker default (no explicit cap).'
        )
    )
    truncation_limit: Optional[int] = Field(
        default=None,
        description=(
            'Token truncation limit for worker conversations. '
            'None means the worker default.'
        )
    )
    token_limit: Optional[int] = Field(
        default=None,
        description=(
            'Context token budget for this worker: how much the USER wants '
            'to spend on context per call -- NOT the model\'s physical '
            'context window. Used as ``token_limit`` in this worker\'s '
            'AgentConfig, from which the critical (prune) threshold (the '
            'budget itself) and the warning threshold (15,000 tokens below '
            'it) are DERIVED. None (the default) means the value is '
            'inherited from the spawning session '
            '(session_config.token_limit); when neither declares one, '
            'AgentConfig applies DEFAULT_TOKEN_LIMIT (80,000).'
        )
    )
    tool_output_token_limit: Optional[int] = Field(
        default=None,
        description=(
            'Maximum number of tokens kept from a single tool output. '
            'Used as ``tool_output_token_limit`` in this worker\'s '
            'AgentConfig. None (the default) means the value is inherited '
            'from the spawning session (default 10000).'
        )
    )
    reasoning_effort: Optional[str] = Field(
        default=None,
        description=(
            'Reasoning effort requested for this worker, e.g. "low", '
            '"medium", "high". Used as ``reasoning_effort`` in this '
            'worker\'s AgentConfig. None (the default) means the value is '
            'inherited from the spawning session.'
        )
    )
    warning_threshold_tokens: Optional[int] = Field(
        default=None,
        description=(
            'Token count threshold for warning state. '
            'Used as ``token_monitor_warning_threshold`` in this '
            'worker\'s AgentConfig. None (the default) means the value is '
            'DERIVED from the worker\'s ``token_limit`` budget as '
            'token_limit - 15,000 (an inherited default budget of 80,000 '
            'warns at 65,000). An explicit value here always wins.'
        )
    )
    critical_threshold_tokens: Optional[int] = Field(
        default=None,
        description=(
            'Token count threshold for critical warning. '
            'Used as ``token_monitor_critical_threshold`` in this '
            'worker\'s AgentConfig. None (the default) means the value is '
            'DERIVED from the worker\'s ``token_limit`` budget -- the budget '
            'itself. An explicit value here always wins.'
        )
    )

    @model_validator(mode='before')
    @classmethod
    def _deprecate_permission_footprint(cls, data: Any) -> Any:
        """Warn once when the RAW input still SUPPLIES the deprecated field.

        ``permission_footprint`` is the Python name, ``worker_permissions`` the
        on-disk alias; whichever is present, the load is tolerated (the value
        is kept on the model) and exactly one deprecation warning is logged.
        The defaulted empty dict is not a declaration, so it logs nothing.
        """
        warn_permission_footprint_deprecated(
            data, 'permission_footprint', 'worker_permissions'
        )
        return data
