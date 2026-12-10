"""
Abstract base classes for LLM providers.
Implements the Adapter pattern for provider abstraction.
"""
from abc import ABC, abstractmethod
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass
import re
import time

from .model_catalogue import get_model, get_vendor

#: Replacement text for redacted header values.
REDACTED_HEADER_VALUE = '<redacted>'

#: Header values that carry credentials verbatim.
_SECRET_HEADER_VALUE_PATTERNS = (
    re.compile(r'^(?:Bearer|Basic)\s+\S+$'),
    re.compile(r'^sk-[A-Za-z0-9_-]+$'),
)


def _redact_headers(headers: Optional[Dict[str, str]]) -> Dict[str, str]:
    """Return a copy of *headers* with credential-shaped values redacted.

    Applied wherever headers (``extra_headers`` / ``default_headers``) are
    interpolated into a log line.  Values matching ``Bearer <token>`` /
    ``Basic <token>`` or a bare ``sk-...`` API key are replaced with
    ``<redacted>``; every other value is passed through unchanged so the log
    line stays debuggable.

    Never raises: a non-dict / ``None`` input comes back as ``{}``.
    """
    if not headers:
        return {}
    try:
        redacted: Dict[str, str] = {}
        for name, value in dict(headers).items():
            text = value if isinstance(value, str) else str(value)
            if any(p.match(text) for p in _SECRET_HEADER_VALUE_PATTERNS):
                text = REDACTED_HEADER_VALUE
            redacted[name] = text
        return redacted
    except Exception:
        # Redaction must never break provider construction.
        return dict(headers) if isinstance(headers, dict) else {}


#: Model-name substrings that USED to be the vision authority.
#:
#: FALLBACK ONLY, awaiting removal.  ``model_supports_images`` now asks the
#: model catalogue first; this tuple is consulted only for a model the
#: catalogue does not know (unknown vendor, or a model id the snapshot does
#: not carry), where a name heuristic beats sending image blocks to a model
#: that would reject - or silently ignore - them.  Because it is a name
#: heuristic it goes stale in both directions, so nothing new may be added
#: here: extend the catalogue snapshot (``data/model_catalogue.json``) instead,
#: or let the operator pin ``supports_images`` in the provider config.
VISION_MODEL_HINTS = (
    'gpt-4o',
    'gpt-4.1',
    'gpt-4-turbo',
    'gpt-4-vision',
    'chatgpt-4o',
    'claude-3',
    'claude-4',
    'claude-sonnet-4',
    'claude-opus-4',
    'claude-haiku-4',
    'gemini',
    'pixtral',
    'llava',
    'internvl',
    'qwen-vl',
    'qwen2-vl',
    'qwen2.5-vl',
    'deepseek-vl',
    # DeepSeek's API is multimodal on the Flash model only: `deepseek-flash`
    # accepts image content parts, and the retired names `deepseek-v4-flash` /
    # `deepseek-v4-flash-vision-exp` are still accepted and served by that same
    # model.  `deepseek-v4-pro` explicitly does NOT accept images, so nothing
    # generic such as 'deepseek-v4' may be added here - it would wrongly enable
    # the pro model.  Substring matching means 'deepseek-v4-flash' also covers
    # the '-vision-exp' alias.
    'deepseek-flash',
    'deepseek-v4-flash',
    'glm-4v',
    'vision',
)


def catalogue_vendor(provider_type: Optional[str]) -> Optional[str]:
    """Return the model-catalogue vendor id implied by *provider_type*, or None.

    A provider profile names its wire adapter in ``provider_type``
    (``openai``, ``deepseek``, ``anthropic``, ``openai_compatible``, ...).  The
    catalogue has its own vendor vocabulary and the two overlap only where the
    name really is the vendor: ``openai``/``deepseek``/``anthropic``/``google``/
    ``groq``/``mistral`` are both.  So the rule is a probe, not a translation:
    the string is used as a vendor id **only when the catalogue already knows
    it**.

    There is deliberately no mapping table from protocol to vendor.  One would
    have to guess (``openai_compatible`` names a protocol spoken by dozens of
    vendors; ``local`` names none of them), and a guessed vendor would attach
    another vendor's capability flags and prices to this model.  ``None`` means
    "vendor unknown": callers fall back to their own configured behaviour and
    never borrow a catalogue entry.
    """
    if not provider_type or not isinstance(provider_type, str):
        return None
    return provider_type if get_vendor(provider_type) is not None else None


def model_supports_images(
    model: Optional[str],
    explicit: Optional[bool] = None,
    *,
    vendor: Optional[str] = None,
) -> bool:
    """Decide whether *model* can be sent image content.

    Precedence, highest first:

    1. ``explicit`` -- the user's own word, from the profile's
       ``supports_images``.  It exists precisely so a self-hosted or opaque
       model name can be opted in or a catalogue entry overridden.
    2. The model catalogue's ``supports_vision`` for (``vendor``, *model*),
       when it states one.  This is DATA, not a guess, and it is the reason
       this function no longer has to inspect the model name.
    3. ``VISION_MODEL_HINTS`` -- the name heuristic, kept only as a fallback
       for a model the catalogue does not know (see that constant).

    Args:
        model: The provider's model identifier (may be empty/None).
        explicit: A configured capability flag; wins over everything else.
        vendor: The catalogue vendor id (see :func:`catalogue_vendor`).  ``None``
            or an unknown model under it means "consult the name heuristic".

    Returns:
        True when images may be sent to this model.
    """
    if explicit is not None:
        return bool(explicit)
    if not model:
        return False
    info = get_model(vendor, model) if vendor else None
    if info is not None and info.supports_vision is not None:
        return info.supports_vision
    # FALLBACK, awaiting removal: the catalogue does not know this model, so
    # the 26-substring name heuristic decides.  Nothing may be added to that
    # tuple - the catalogue (or an explicit ``supports_images``) is the way to
    # teach the app about a model.
    lowered = str(model).lower()
    return any(hint in lowered for hint in VISION_MODEL_HINTS)


#: Outcome kinds of :func:`reasoning_effort_applicability`.
#:
#: ``not_requested``        - nothing configured, nothing to send.
#: ``applicable``           - the catalogue advertises exactly this effort.
#: ``not_advertised``       - the model reasons, but not with this effort.
#: ``reasons_but_unmodelled`` - the model reasons, the accepted effort
#:                              vocabulary is not in the catalogue.
#: ``no_catalogue_entry``   - the vendor or model is unknown, so the answer
#:                              is unknown.
#: ``no_reasoning``         - the catalogue states the model cannot reason.
REASONING_EFFORT_NOT_REQUESTED = 'not_requested'
REASONING_EFFORT_APPLICABLE = 'applicable'
REASONING_EFFORT_NOT_ADVERTISED = 'not_advertised'
REASONING_EFFORT_UNMODELLED = 'reasons_but_unmodelled'
REASONING_EFFORT_UNKNOWN = 'no_catalogue_entry'
REASONING_EFFORT_NO_REASONING = 'no_reasoning'

#: Kinds for which the parameter goes on the wire: ONLY ``applicable``, i.e.
#: only when the catalogue positively advertises this exact effort for this
#: model.
#:
#: ``no_catalogue_entry`` is deliberately EXCLUDED even though it is the common
#: case for self-hosted and brand-new models.  "We do not know" is not "it
#: advertises support": sending an unsupported parameter is a vendor 400 that
#: fails the user's whole request, while withholding it makes one setting inert
#: -- visibly, with a reason, in the effective-config payload.  The fix for a
#: model we cannot confirm is better catalogue coverage (``vendor`` is populated
#: by the picker and inferred from legacy provider strings), not a guess at the
#: wire.
_SEND_KINDS = (REASONING_EFFORT_APPLICABLE,)

#: Kinds decided by a catalogue entry (as opposed to unknown/not requested).
_CATALOGUE_BACKED_KINDS = (
    REASONING_EFFORT_APPLICABLE,
    REASONING_EFFORT_NOT_ADVERTISED,
    REASONING_EFFORT_UNMODELLED,
    REASONING_EFFORT_NO_REASONING,
)


@dataclass(frozen=True)
class ReasoningEffortApplicability:
    """Verdict of :func:`reasoning_effort_applicability`.

    Frozen because it is a pure answer about (effort, model) that callers
    report and act on; nothing downstream may rewrite a verdict.

    Attributes:
        effort: The configured effort as given (``None``/empty means none).
        kind: One of the ``REASONING_EFFORT_*`` kind constants.
        model: The model id the verdict was computed for.
        vendor: The catalogue vendor id used, or ``None`` when unknown.
        advertised_efforts: The efforts the catalogue advertises for the
            model, in catalogue order; empty when it advertises none or the
            model is unknown.
        reason: One-sentence, user-facing explanation of the verdict.
    """

    effort: Optional[str]
    kind: str
    model: Optional[str] = None
    vendor: Optional[str] = None
    advertised_efforts: Tuple[str, ...] = ()
    reason: str = ''

    @property
    def send(self) -> bool:
        """Whether ``reasoning_effort`` may be put on the wire."""
        return self.kind in _SEND_KINDS

    @property
    def applicable(self) -> bool:
        """Whether the catalogue advertises this exact effort for the model."""
        return self.kind == REASONING_EFFORT_APPLICABLE

    @property
    def inert(self) -> bool:
        """Whether an effort was configured but will not be sent.

        False when nothing was configured: there is no setting in play to be
        inert.
        """
        if self.kind == REASONING_EFFORT_NOT_REQUESTED:
            return False
        return not self.send

    @property
    def catalogue_backed(self) -> bool:
        """Whether the verdict rests on a catalogue entry (not on ignorance)."""
        return self.kind in _CATALOGUE_BACKED_KINDS

    def as_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable form, for status/effective-config APIs."""
        return {
            'effort': self.effort,
            'kind': self.kind,
            'send': self.send,
            'applicable': self.applicable,
            'inert': self.inert,
            'catalogue_backed': self.catalogue_backed,
            'model': self.model,
            'vendor': self.vendor,
            'advertised_efforts': list(self.advertised_efforts),
            'reason': self.reason,
        }


def reasoning_effort_applicability(
    effort: Optional[str],
    model: Optional[str],
    *,
    vendor: Optional[str] = None,
    provider_type: Optional[str] = None,
) -> ReasoningEffortApplicability:
    """Decide whether a configured reasoning effort can be sent to *model*.

    This is the single place that answers the question; providers ask it
    instead of inventing their own rules, and the effective-config API asks it
    to tell the operator whether the setting is doing anything.

    The catalogue is DATA, so the decision is a lookup, never a guess:

    1. No ``effort`` at all -> ``not_requested`` (nothing to send).
    2. The catalogue does not know the vendor or the model ->
       ``no_catalogue_entry``: the effort cannot be confirmed, so it is NOT
       sent (see :data:`_SEND_KINDS`).  The reason names the uncertainty
       rather than a refusal.
    3. The effort is in ``reasoning_efforts`` -> ``applicable``.
    4. The catalogue says the model cannot reason -> ``no_reasoning``.
    5. The model reasons but the catalogue does not enumerate the efforts
       (``has_unmodelled_reasoning_options``, or no ``reasoning_efforts``
       listed at all) -> ``reasons_but_unmodelled``: the model may well honour
       the effort, but there is no data mapping our effort vocabulary to its
       wire form, so sending would be a guess.
    6. The catalogue enumerates efforts and this is not one of them ->
       ``not_advertised``.

    Only kinds whose :attr:`ReasoningEffortApplicability.send` is True may be
    put on the wire; the rest are inert for this model and the verdict's
    ``reason`` says why.

    Args:
        effort: The configured effort (e.g. ``'high'``), or ``None``/empty.
        model: The provider's model identifier.
        vendor: The catalogue vendor id (see :func:`catalogue_vendor`).
        provider_type: The provider profile's adapter name, used to resolve
            ``vendor`` when that is not given.

    Returns:
        A :class:`ReasoningEffortApplicability` verdict.  Never raises.
    """
    vendor = vendor or catalogue_vendor(provider_type)
    effort_text = effort.strip() if isinstance(effort, str) else None
    if not effort_text:
        return ReasoningEffortApplicability(
            effort=effort if isinstance(effort, str) else None,
            kind=REASONING_EFFORT_NOT_REQUESTED,
            model=model,
            vendor=vendor,
            reason='no reasoning effort configured',
        )

    info = get_model(vendor, model) if (vendor and model) else None
    if info is None:
        if vendor:
            unknown = f'the model catalogue has no entry for {vendor}/{model}'
        else:
            unknown = (
                'the model catalogue cannot tell which vendor this model '
                'belongs to'
            )
        return ReasoningEffortApplicability(
            effort=effort_text,
            kind=REASONING_EFFORT_UNKNOWN,
            model=model,
            vendor=vendor,
            reason=(
                f"{unknown}, so it could not be confirmed that reasoning "
                f"effort '{effort_text}' is supported, and it is not sent"
            ),
        )

    advertised: Tuple[str, ...] = tuple(info.reasoning_efforts or ())
    label = f'{info.vendor}/{info.model}'

    if effort_text in advertised:
        return ReasoningEffortApplicability(
            effort=effort_text,
            kind=REASONING_EFFORT_APPLICABLE,
            model=model,
            vendor=vendor,
            advertised_efforts=advertised,
            reason=(
                f"{label} advertises reasoning effort '{effort_text}'"
            ),
        )

    if info.supports_reasoning is False:
        return ReasoningEffortApplicability(
            effort=effort_text,
            kind=REASONING_EFFORT_NO_REASONING,
            model=model,
            vendor=vendor,
            advertised_efforts=advertised,
            reason=(
                f'{label} does not support reasoning, so reasoning effort '
                f"'{effort_text}' has no effect"
            ),
        )

    if info.has_unmodelled_reasoning_options or not advertised:
        return ReasoningEffortApplicability(
            effort=effort_text,
            kind=REASONING_EFFORT_UNMODELLED,
            model=model,
            vendor=vendor,
            advertised_efforts=advertised,
            reason=(
                f'{label} reasons, but the catalogue does not model which '
                f"reasoning efforts it accepts, so '{effort_text}' is not "
                'sent'
            ),
        )

    return ReasoningEffortApplicability(
        effort=effort_text,
        kind=REASONING_EFFORT_NOT_ADVERTISED,
        model=model,
        vendor=vendor,
        advertised_efforts=advertised,
        reason=(
            f"{label} advertises reasoning efforts "
            f"{list(advertised)}, not '{effort_text}', so it is not sent"
        ),
    )


@dataclass
class LLMResponse:
    """Normalized response from any LLM provider"""
    content: str
    reasoning: Optional[str] = None
    tool_calls: Optional[List[Dict]] = None
    usage: Dict[str, int] = None  # {"prompt_tokens": x, "completion_tokens": y}
    raw_response: Any = None
    provider: str = "unknown"
    model: str = "unknown"
    latency_ms: float = 0.0
    
    def __post_init__(self):
        if self.usage is None:
            self.usage = {}

@dataclass
class ProviderConfig:
    """Configuration for a specific provider instance"""
    api_key: str
    base_url: Optional[str] = None
    model: str = ""
    temperature: float = 0.7
    top_p: Optional[float] = None
    timeout: int = 120
    max_retries: int = 3
    extra_headers: Dict[str, str] = None
    #: Whether this model accepts image input. ``None`` means "ask the model
    #: catalogue, then the model name" (see model_supports_images); True/False
    #: pins the answer for self-hosted or opaque model names.
    supports_images: Optional[bool] = None
    #: Optional request-payload sink (``payload_dump.PayloadDump``).  Never
    #: ``None`` after __post_init__: it defaults to the shared disabled sink,
    #: whose ``dump()`` returns on its first line, so leaving the dump off costs
    #: one attribute dereference per provider call and nothing else.
    payload_dump: Optional[Any] = None
    #: The profile's ``provider_type`` (protocol name or legacy alias), kept
    #: verbatim so catalogue lookups can name a vendor: the model catalogue is
    #: keyed by (vendor, model), and a provider profile is the only place that
    #: says which vendor this model belongs to.  ``None`` when the provider was
    #: built without a profile.  Never translated into a vendor id here - see
    #: :func:`catalogue_vendor`, which refuses to guess.
    provider_type: Optional[str] = None
    #: The profile's model-catalogue ``vendor`` id, carried verbatim.  ``None``
    #: means "not known": callers fall back to probing ``provider_type`` through
    #: :func:`catalogue_vendor`.  An explicit vendor WINS over that probe -- the
    #: profile is the only thing that says which vendor a model behind
    #: ``openai_compatible`` belongs to, and the probe cannot guess it.
    vendor: Optional[str] = None

    def __post_init__(self):
        if self.extra_headers is None:
            self.extra_headers = {}
        if self.payload_dump is None:
            from thoughtmachine.payload_dump import DISABLED
            self.payload_dump = DISABLED
        # A plain str api_key handed to the provider directly (provider built
        # without going through AgentConfig) is upgraded to Secret so the
        # class-level redaction applies to this layer's log lines too.
        try:
            from agent.config.secret import Secret
            if isinstance(self.api_key, str) and not isinstance(self.api_key, Secret) and self.api_key:
                self.api_key = Secret(self.api_key)
        except Exception:
            pass
        # Normalise explicit None back to the dataclass defaults so factory
        # callers (e.g. ``config.get("timeout", 120)``) that pass None through
        # never end up with a None timeout/max_retries on the provider.
        # 0 is preserved (0 max_retries == no retries).
        if self.timeout is None:
            self.timeout = 120
        if self.max_retries is None:
            self.max_retries = 3

class LLMProvider(ABC):
    """
    Abstract base class for all LLM providers.
    Uses Adapter pattern to normalize different provider APIs.
    """
    
    def __init__(self, config: ProviderConfig):
        self.config = config
        self.provider_name = self.__class__.__name__.replace("Provider", "").lower()
        self._usage_stats = {
            "total_prompt_tokens": 0,
            "total_completion_tokens": 0,
            "total_cost": 0.0,
            "calls": 0
        }
    
    @abstractmethod
    def chat_completion(
        self, 
        messages: List[Dict[str, str]], 
        tools: Optional[List[Dict]] = None,
        **kwargs
    ) -> LLMResponse:
        """
        Main completion method - all providers must implement.
        Returns normalized LLMResponse.
        """
        pass
    
    @abstractmethod
    def count_tokens(self, messages: List[Dict], tools: Optional[List] = None) -> int:
        """Token counting for cost tracking"""
        pass
    
    def format_tools(self, tools: List[Dict]) -> Any:
        """
        Convert internal tool format to provider format.
        Override if provider uses different schema.
        """
        return tools
    
    def parse_response(self, raw_response: Any, start_time: float) -> LLMResponse:
        """
        Parse provider-specific response into normalized format.
        Override for provider-specific response structures.
        """
        latency = (time.time() - start_time) * 1000
        return LLMResponse(
            content="",
            raw_response=raw_response,
            provider=self.provider_name,
            model=self.config.model,
            latency_ms=latency
        )
    
    def track_usage(self, response: LLMResponse):
        """Track token usage and costs"""
        if response.usage:
            self._usage_stats["total_prompt_tokens"] += response.usage.get("prompt_tokens", 0)
            self._usage_stats["total_completion_tokens"] += response.usage.get("completion_tokens", 0)
            self._usage_stats["calls"] += 1
            # Calculate cost based on provider pricing
            self._usage_stats["total_cost"] += self._calculate_cost(response)
    
    def _calculate_cost(self, response: LLMResponse) -> float:
        """Calculate cost based on provider pricing - override in subclasses"""
        return 0.0
    
    def get_usage_stats(self) -> Dict:
        """Return current usage statistics"""
        return self._usage_stats.copy()
    
    def reset_usage_stats(self):
        """Reset usage statistics"""
        self._usage_stats = {
            "total_prompt_tokens": 0,
            "total_completion_tokens": 0,
            "total_cost": 0.0,
            "calls": 0
        }