"""The model catalogue is the authority for vision capability and for price.

Two consumption points are pinned here, both fed from
``data/model_catalogue.json`` (via ``llm_providers.model_catalogue``):

* **vision** -- ``base.model_supports_images`` asks the catalogue's
  ``supports_vision`` first, keeps the ``VISION_MODEL_HINTS`` name heuristic
  only as a fallback for a model the catalogue does not know, and still lets an
  explicit ``supports_images`` config value override both.  The vendor is
  resolved as ``provider_type`` *only when that string is already a catalogue
  vendor id* -- there is no protocol-to-vendor mapping table.
* **price** -- both ``_calculate_cost`` implementations resolve, in order, a
  catalogue entry (vendor resolved from ``provider_type``) carrying BOTH
  ``cost_input_per_million`` and ``cost_output_per_million``; then the
  deprecated hand-maintained ``PRICING`` table; then 0.0 with exactly one
  warning per model.  The order is lossless -- the catalogue may refine a price
  but can never void one, because the snapshot is forward-dated and knows
  nothing of historical ids such as ``deepseek-reasoner`` or the Claude 3
  family.  Absent data degrades, it never becomes a plausible number.

Most tests install a small fake catalogue (``fake_catalogue``) so the answers
do not depend on what the committed snapshot happens to contain today; the two
``real_snapshot`` tests then prove the same wiring against the shipped data.
"""

import logging
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import pytest

import llm_providers.model_catalogue as mc
from agent.core import image_store
from agent.core.image_store import IMAGE_UNSUPPORTED_PLACEHOLDER
from llm_providers import anthropic_provider, openai_compatible
from llm_providers.anthropic_provider import AnthropicProvider
from llm_providers.base import (
    ProviderConfig,
    catalogue_vendor,
    model_supports_images,
)
from llm_providers.factory import ProviderFactory
from llm_providers.model_catalogue import get_model, models_for
from llm_providers.openai_compatible import OpenAICompatibleProvider, build_wire_messages

_PNG_BYTES = b'\x89PNG\r\n\x1a\nfake-body'

#: A provider_type string that is NOT a catalogue vendor id.
_NOT_A_VENDOR = 'openai_compatible'


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_catalogue(monkeypatch):
    """Install a two-vendor catalogue in place of the real snapshot.

    Deliberately adversarial: ``acme/gpt-4o`` contradicts the name heuristic in
    both directions, some entries carry no price, and one carries only half of
    the price pair.
    """

    def model(vendor, model_id, *, vision=None, cin=None, cout=None):
        return mc.ModelInfo(
            vendor=vendor,
            model=model_id,
            supports_vision=vision,
            cost_input_per_million=cin,
            cost_output_per_million=cout,
        )

    catalogue = mc._Catalogue(
        vendors={
            'acme': mc.VendorInfo(id='acme', name='Acme'),
            'visionless': mc.VendorInfo(id='visionless', name='Visionless'),
        },
        models={
            'acme': {
                # The heuristic says True (substring 'gpt-4o'); the data says no.
                'gpt-4o': model('acme', 'gpt-4o', vision=False),
                # The heuristic says False; the data says yes.
                'acme-opaque': model('acme', 'acme-opaque', vision=True),
                # Two priced models: 1.5/6.0 per million, and a free one.
                'priced': model('acme', 'priced', vision=False, cin=1.5, cout=6.0),
                'free': model('acme', 'free', vision=False, cin=0.0, cout=0.0),
                # Half a price is not a price.
                'half-priced': model('acme', 'half-priced', vision=False, cin=2.0),
                # Vision is not stated: the heuristic must still decide.
                'silent-gpt-4o': model('acme', 'silent-gpt-4o', vision=None),
            },
            'visionless': {
                'gpt-4o': model('visionless', 'gpt-4o', vision=True),
            },
        },
    )
    monkeypatch.setattr(mc, '_CATALOGUE', catalogue)
    return catalogue


@pytest.fixture
def image_id():
    image_store.reset()
    yield image_store.put(_PNG_BYTES, 'image/png')
    image_store.reset()


@pytest.fixture(autouse=True)
def _clean_warnings():
    """The warn-once memories are module state; the counts must not drift."""
    openai_compatible._warned_unpriced_models.clear()
    anthropic_provider._warned_unpriced_models.clear()
    openai_compatible._warned_unsupported_images.clear()
    yield
    openai_compatible._warned_unpriced_models.clear()
    anthropic_provider._warned_unpriced_models.clear()
    openai_compatible._warned_unsupported_images.clear()


def _catalogue_cost(model, prompt_tokens, completion_tokens):
    return (
        prompt_tokens * model.cost_input_per_million
        + completion_tokens * model.cost_output_per_million
    ) / 1_000_000


# ---------------------------------------------------------------------------
# DELIVERABLE 1: vision from data
# ---------------------------------------------------------------------------


def test_catalogue_vision_beats_the_name_heuristic(fake_catalogue):
    """The data wins in both directions, not just where it agrees."""
    # Name says 'this is a gpt-4o, so it takes images'; the catalogue says no.
    assert model_supports_images('gpt-4o', vendor='acme') is False
    # Name says nothing recognisable; the catalogue says it does take images.
    assert model_supports_images('acme-opaque', vendor='acme') is True


def test_a_catalogue_model_without_a_vision_flag_falls_back_to_the_heuristic(fake_catalogue):
    # supports_vision is None for 'silent-gpt-4o': unknown, so the heuristic runs.
    assert model_supports_images('silent-gpt-4o', vendor='acme') is True


def test_heuristic_still_applies_to_a_catalogue_unknown_model(fake_catalogue):
    # Neither id is in the fake catalogue at all.
    assert model_supports_images('gpt-4o-unknown-to-the-catalogue', vendor='acme') is True
    assert model_supports_images('deepseek-chat', vendor='acme') is False
    # ... and with no vendor at all, every model is catalogue-unknown.
    assert model_supports_images('gpt-4o') is True
    assert model_supports_images('opaque-house-model') is False


def test_explicit_config_beats_catalogue_and_heuristic(fake_catalogue):
    # Catalogue says False and the name says True: the operator's True wins.
    assert model_supports_images('gpt-4o', explicit=True, vendor='acme') is True
    # Catalogue says True and the name says False: the operator's False wins.
    assert model_supports_images('acme-opaque', explicit=False, vendor='acme') is False


def test_catalogue_vendor_only_accepts_a_known_vendor_id(fake_catalogue):
    assert catalogue_vendor('acme') == 'acme'
    assert catalogue_vendor('visionless') == 'visionless'
    # A protocol name is not a vendor: no mapping table, no borrowing.
    assert catalogue_vendor(_NOT_A_VENDOR) is None
    assert catalogue_vendor('local') is None
    assert catalogue_vendor('') is None
    assert catalogue_vendor(None) is None


def test_an_unknown_vendor_never_borrows_another_vendors_capability(fake_catalogue):
    """``gpt-4o`` is vision-True under 'visionless' and vision-False under 'acme'.

    With no vendor the catalogue must not be consulted at all - picking one of
    those two answers would be a guess presented as data.
    """
    assert model_supports_images('gpt-4o', vendor='acme') is False
    assert model_supports_images('gpt-4o', vendor='visionless') is True
    assert model_supports_images('gpt-4o', vendor=None) is True  # heuristic only
    assert model_supports_images('gpt-4o', vendor='not-a-catalogue-vendor') is True


def test_wire_messages_withhold_an_image_the_catalogue_rules_out(fake_catalogue, image_id):
    """The decision reaches the wire, not just the helper."""
    withheld = build_wire_messages(
        [{'role': 'user', 'content': 'look', 'images': [image_id]}],
        model='gpt-4o',
        vendor='acme',
    )
    assert [block['type'] for block in withheld[0]['content']] == ['text', 'text']
    assert withheld[0]['content'][1]['text'] == IMAGE_UNSUPPORTED_PLACEHOLDER

    # Same model, no vendor: the heuristic decides, so the image is sent.
    sent = build_wire_messages(
        [{'role': 'user', 'content': 'look', 'images': [image_id]}],
        model='gpt-4o',
    )
    assert [block['type'] for block in sent[0]['content']] == ['text', 'image_url']


def test_the_factory_hands_the_provider_type_to_the_catalogue_lookup():
    """factory -> ProviderConfig.provider_type -> catalogue_vendor."""
    provider = ProviderFactory.create_provider(
        'deepseek', api_key='test-key', model='deepseek-v4-flash'
    )
    assert provider.config.provider_type == 'deepseek'
    assert catalogue_vendor(provider.config.provider_type) == 'deepseek'

    protocol_named = ProviderFactory.create_provider(
        _NOT_A_VENDOR, api_key='test-key', model='deepseek-v4-flash'
    )
    assert protocol_named.config.provider_type == _NOT_A_VENDOR
    assert catalogue_vendor(protocol_named.config.provider_type) is None


def test_real_snapshot_vision_is_per_vendor_not_per_name():
    """Against the shipped snapshot: the same id resolves differently per vendor.

    ``deepseek-v4-flash`` carries the heuristic substring, and the snapshot
    agrees under ``deepseek`` but not under ``opencode`` - which is exactly the
    case a name heuristic cannot express.
    """
    assert model_supports_images('deepseek-v4-flash', vendor='deepseek') is True
    assert model_supports_images('deepseek-v4-flash', vendor='opencode') is False
    assert model_supports_images('deepseek-v4-flash') is True  # heuristic fallback


# ---------------------------------------------------------------------------
# DELIVERABLE 2: price from data
# ---------------------------------------------------------------------------


def _response(prompt_tokens, completion_tokens):
    from llm_providers.base import LLMResponse

    return LLMResponse(
        content='ok',
        usage={'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens},
    )


def _openai_provider(model, provider_type='acme'):
    return OpenAICompatibleProvider(
        ProviderConfig(api_key='test-key', model=model, provider_type=provider_type)
    )


def _anthropic_provider(model):
    return AnthropicProvider(ProviderConfig(api_key='test-key', model=model))


def test_a_priced_model_costs_exactly_what_the_catalogue_says(fake_catalogue):
    """Asymmetric token counts, so a swapped or re-divided rate cannot pass."""
    info = get_model('acme', 'priced')
    cost = _openai_provider('priced')._calculate_cost(_response(1_000_000, 100_000))
    assert cost == pytest.approx(_catalogue_cost(info, 1_000_000, 100_000))
    assert cost == pytest.approx(1.5 + 0.6)


def test_a_free_model_costs_nothing_without_a_warning(fake_catalogue, caplog):
    with caplog.at_level(logging.WARNING, logger='llm_providers.openai_compatible'):
        cost = _openai_provider('free')._calculate_cost(_response(1_000_000, 1_000_000))
    assert cost == 0.0
    assert 'no pricing' not in caplog.text


@pytest.mark.parametrize('model', ['priced-unknown', 'half-priced'])
def test_an_unpriced_model_costs_nothing_and_warns_once(fake_catalogue, caplog, model):
    """No price entry, or half of one, is not a price: 0.0, warned once."""
    provider = _openai_provider(model)
    with caplog.at_level(logging.WARNING, logger='llm_providers.openai_compatible'):
        assert provider._calculate_cost(_response(1_000_000, 1_000_000)) == 0.0
        assert provider._calculate_cost(_response(1_000_000, 1_000_000)) == 0.0
    assert len(caplog.records) == 1
    assert 'no pricing' in caplog.text
    assert repr(model) in caplog.text


def test_an_unknown_vendor_is_unpriced_not_guessed(fake_catalogue, caplog):
    """'priced' is a priced *acme* model; with no vendor there is no price."""
    provider = _openai_provider('priced', provider_type=_NOT_A_VENDOR)
    with caplog.at_level(logging.WARNING, logger='llm_providers.openai_compatible'):
        assert provider._calculate_cost(_response(1_000_000, 1_000_000)) == 0.0
    assert 'no pricing' in caplog.text


def test_the_anthropic_adapter_prices_from_the_anthropic_vendor(fake_catalogue, caplog):
    """Anthropic has no provider_type to consult: the vendor is fixed."""
    info = mc.ModelInfo(
        vendor='anthropic', model='claude-priced', cost_input_per_million=3.0, cost_output_per_million=15.0
    )
    fake_catalogue.models['anthropic'] = {'claude-priced': info}
    fake_catalogue.vendors['anthropic'] = mc.VendorInfo(id='anthropic', name='Anthropic')

    cost = _anthropic_provider('claude-priced')._calculate_cost(_response(1_000_000, 100_000))
    assert cost == pytest.approx(_catalogue_cost(info, 1_000_000, 100_000))
    assert cost == pytest.approx(3.0 + 1.5)

    # An aggregator spelling is a bare-id miss, not a prefix strip.
    with caplog.at_level(logging.WARNING, logger='llm_providers.anthropic_provider'):
        assert _anthropic_provider('anthropic/claude-priced')._calculate_cost(
            _response(1_000_000, 1_000_000)
        ) == 0.0
    assert 'no pricing' in caplog.text


def test_the_catalogue_beats_the_table_when_a_vendor_resolves(fake_catalogue):
    """Tier 1 wins: a complete catalogue price overrides the table.

    ``gpt-4`` is priced in BOTH places, with different rates (the restored table
    says 30/60 per million), so this test can tell the tiers apart.  The
    asymmetric counts also rule out a mixed formula.
    """
    fake_catalogue.models['acme']['gpt-4'] = mc.ModelInfo(
        vendor='acme', model='gpt-4', cost_input_per_million=2.0, cost_output_per_million=8.0
    )
    cost = _openai_provider('gpt-4', provider_type='acme')._calculate_cost(
        _response(1_000_000, 100_000)
    )
    assert cost == pytest.approx(2.0 + 0.8)


def test_the_table_prices_a_model_no_vendor_can_reach(fake_catalogue):
    """Tier 2: the OpenAI-compatible family has no vendor, so the table prices.

    ``openai_compatible`` is a protocol id, not a catalogue vendor id, so tier 1
    is skipped and the hand-maintained rate is the only thing standing between
    ``gpt-4`` and a silent 0.0.
    """
    provider = _openai_provider('gpt-4', provider_type=_NOT_A_VENDOR)
    # 30.0/M in, 60.0/M out, asymmetric counts so a swap cannot pass.
    assert provider._calculate_cost(_response(1_000_000, 100_000)) == pytest.approx(30.0 + 6.0)


def test_half_a_catalogue_price_falls_through_to_the_table(fake_catalogue):
    """Half a price is not a price: tier 1 declines and tier 2 answers."""
    fake_catalogue.models['acme']['gpt-4'] = mc.ModelInfo(
        vendor='acme', model='gpt-4', cost_input_per_million=2.0
    )
    provider = _openai_provider('gpt-4', provider_type='acme')
    assert provider._calculate_cost(_response(1_000_000, 100_000)) == pytest.approx(30.0 + 6.0)


def test_the_price_tables_are_back_verbatim_as_a_deprecated_fallback():
    """The hand-maintained rates are restored, unchanged, behind the catalogue.

    They were deleted once on the strength of "the catalogue prices everything".
    It does not: the snapshot is forward-dated, so it has no entry for
    ``deepseek-reasoner`` or the Claude 3 ids, and deleting the tables silently
    zeroed real spend.  These are the exact values, so a re-rounding fails here.
    """
    assert OpenAICompatibleProvider.PRICING == {
        'gpt-4': {'input': 30.0, 'output': 60.0},
        'gpt-4-turbo': {'input': 10.0, 'output': 30.0},
        'gpt-3.5-turbo': {'input': 0.5, 'output': 1.5},
        'deepseek-reasoner': {'input': 0.14, 'output': 0.28},
        'opencode/big-pickle': {'input': 0.0, 'output': 0.0},
    }
    assert AnthropicProvider.PRICING == {
        'claude-3-opus-20240229': {'input': 15.0, 'output': 75.0},
        'claude-3-sonnet-20240229': {'input': 3.0, 'output': 15.0},
        'claude-3-haiku-20240307': {'input': 0.25, 'output': 1.25},
        'claude-3.5-sonnet-20240620': {'input': 3.0, 'output': 15.0},
    }
    for module in (openai_compatible, anthropic_provider):
        assert 'PRICING' in Path(module.__file__).read_text()


def test_every_table_entry_still_costs_exactly_what_it_used_to(fake_catalogue):
    """PROOF the restored tables were not gutted, re-keyed, swapped or rounded.

    Each entry is recomputed with the pre-catalogue formula
    (``prompt * input / 1e6 + completion * output / 1e6``) on asymmetric token
    counts and compared with what ``_calculate_cost`` returns.  ``fake_catalogue``
    knows neither vendor, so both adapters take the table path deterministically
    -- dropping an entry, rounding a rate or swapping input/output fails here.
    """
    prompt_tokens, completion_tokens = 1_000_000, 100_000

    assert OpenAICompatibleProvider.PRICING, 'the table must not be empty'
    for model, rates in OpenAICompatibleProvider.PRICING.items():
        expected = (
            prompt_tokens * rates['input'] / 1_000_000
            + completion_tokens * rates['output'] / 1_000_000
        )
        provider = _openai_provider(model, provider_type=_NOT_A_VENDOR)
        cost = provider._calculate_cost(_response(prompt_tokens, completion_tokens))
        assert cost == pytest.approx(expected), model

    assert AnthropicProvider.PRICING, 'the table must not be empty'
    for model, rates in AnthropicProvider.PRICING.items():
        expected = (
            prompt_tokens * rates['input'] / 1_000_000
            + completion_tokens * rates['output'] / 1_000_000
        )
        cost = _anthropic_provider(model)._calculate_cost(
            _response(prompt_tokens, completion_tokens)
        )
        assert cost == pytest.approx(expected), model


def test_the_shipped_default_model_is_priced_again():
    """``presets/default.yaml`` ships ``deepseek-reasoner`` with no provider_type.

    It therefore lands on the OpenAI-compatible protocol, no vendor resolves, and
    the catalogue -- being forward-dated -- does not know the id.  The restored
    table is the only reason the shipped default reports a non-zero cost.
    """
    provider = _openai_provider('deepseek-reasoner', provider_type=_NOT_A_VENDOR)
    assert provider._calculate_cost(_response(1_000_000, 100_000)) == pytest.approx(0.14 + 0.028)


def test_real_snapshot_price_matches_the_catalogue():
    """Against the shipped snapshot, both adapters agree with the data."""
    openai_info = get_model('openai', 'gpt-4o')
    assert openai_info.cost_input_per_million is not None
    provider = _openai_provider('gpt-4o', provider_type='openai')
    assert provider._calculate_cost(_response(2_000_000, 500_000)) == pytest.approx(
        _catalogue_cost(openai_info, 2_000_000, 500_000)
    )

    anthropic_info = get_model('anthropic', 'claude-haiku-4-5')
    assert anthropic_info.cost_input_per_million is not None
    claude = _anthropic_provider('claude-haiku-4-5')
    assert claude._calculate_cost(_response(2_000_000, 500_000)) == pytest.approx(
        _catalogue_cost(anthropic_info, 2_000_000, 500_000)
    )
