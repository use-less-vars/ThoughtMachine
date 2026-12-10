"""
Pydantic V2 model for worker definitions.

A WorkerDefinition describes a reusable worker configuration that
can be spawned as a background agent. Optional fields default to
``None`` and inherit session-level values at spawn time.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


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
    permission_footprint: dict[str, str] = Field(
        alias="worker_permissions",
        description=(
            'Permission categories required by this worker, e.g. '
            '``{"filesystem": "read"}``.'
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
