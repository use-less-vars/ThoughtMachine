"""One fact, one declaration: what forces a respawn.

``RESPAWN_BLOCKING_FIELDS`` used to be spelled out three times -- as the
comparison chain in ``agent.core.agent.config_requires_respawn``, as
``RESTART_BLOCKING_FIELDS`` in ``agent.config.audit``, and (differently, as UI
metadata) in ``AgentConfig.FIELD_CATEGORIES``.  The second copy had already
drifted.  It now lives once, in ``agent.config.models``.

These tests are written so they FAIL if a copy reappears:

* identity -- ``agent.config.audit.RESTART_BLOCKING_FIELDS`` must be the same
  object as the canonical tuple, so it cannot be re-hardcoded;
* behaviour -- every declared field must really flip the verdict, and the
  fields deliberately NOT declared (``auth``, ``mode``, the ``rag_*`` group,
  ``temperature`` ...) must not, so a re-inlined chain with different content
  is caught even if it has no list literal;
* source -- the authority must contain no field-name literals at all, and no
  module may carry a near-complete second copy of the list.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from agent.config import AgentConfig
from agent.config.models import RESPAWN_BLOCKING_FIELDS, respawn_fields_differ
from agent.core.agent import config_requires_respawn

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Spelled out HERE on purpose: this is the spec, not a second declaration.
EXPECTED_RESPAWN_FIELDS = {
    'provider_type',
    'model',
    'api_key',
    'base_url',
    'system_prompt',
    'system_prompt_addendum',
    'workspace_path',
    'worktree_root',
    'provider_config',
}

#: Config fields that must stay hot-swappable. ``auth``/``mode``/the rag group
#: are ``RESTART_REQUIRED`` in ``FIELD_CATEGORIES`` (UI metadata) yet no
#: hot-swap decision reads them -- which is exactly why the categories cannot
#: be used as the declaration.
HOT_SWAP_ONLY_FIELDS = (
    'temperature',
    'max_turns',
    'token_limit',
    'log_level',
    'detail',
    'auth',
    'mode',
    'rag_enabled',
    'provider_id',
    'session_permissions',
)


def _probe(value):
    """A value guaranteed to differ from *value* under ``!=``."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, str):
        return value + '-respawn-probe'
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, dict):
        return {**value, '_respawn_probe': True}
    if isinstance(value, (list, tuple)):
        return [*value, '_respawn_probe']
    if value is None:
        return '-respawn-probe'
    return object()


def _canonical_string_literals(node) -> set:
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if sub.value in EXPECTED_RESPAWN_FIELDS:
                names.add(sub.value)
    return names


def _python_files(*dirs):
    for name in dirs:
        root = REPO_ROOT / name
        if not root.is_dir():
            continue
        for path in root.rglob('*.py'):
            if 'node_modules' in path.parts or '.scratch' in path.parts:
                continue
            yield path


def test_the_declaration_is_the_expected_set():
    assert set(RESPAWN_BLOCKING_FIELDS) == EXPECTED_RESPAWN_FIELDS
    assert len(RESPAWN_BLOCKING_FIELDS) == len(EXPECTED_RESPAWN_FIELDS)


def test_field_categories_are_not_the_declaration():
    """The category map answers a different question and must not be reused.

    ``auth`` is declared RESTART_REQUIRED in the categories because it is new
    on this branch; if that map ever became the respawn authority, this test
    would catch the extra fields (``mode``, ``rag_*`` ...) it would drag in.
    """
    categories = AgentConfig.FIELD_CATEGORIES
    restart_required = {
        name for name, category in categories.items() if category == 'restart_required'
    }
    assert 'auth' in restart_required
    assert restart_required != EXPECTED_RESPAWN_FIELDS
    assert EXPECTED_RESPAWN_FIELDS < restart_required


def test_audit_consumes_the_same_object():
    import agent.config.audit as audit

    assert audit.RESTART_BLOCKING_FIELDS is RESPAWN_BLOCKING_FIELDS
    assert audit._restart_blocking_fields() is RESPAWN_BLOCKING_FIELDS


def test_the_authority_consumes_the_same_object():
    assert inspect.getsource(config_requires_respawn).find('respawn_fields_differ') != -1
    source = inspect.getsource(config_requires_respawn)
    literals = _canonical_string_literals(ast.parse(source))
    assert literals == set(), (
        'config_requires_respawn spells field names out again: %s' % sorted(literals)
    )


@pytest.mark.parametrize('field_name', sorted(EXPECTED_RESPAWN_FIELDS))
def test_every_declared_field_actually_respawns(field_name):
    base = AgentConfig()
    candidate = base.model_copy(update={field_name: _probe(getattr(base, field_name))})
    assert respawn_fields_differ(base, candidate) is True
    assert config_requires_respawn(base, candidate) is True


@pytest.mark.parametrize('field_name', HOT_SWAP_ONLY_FIELDS)
def test_fields_outside_the_declaration_stay_hot_swappable(field_name):
    base = AgentConfig()
    candidate = base.model_copy(update={field_name: _probe(getattr(base, field_name))})
    assert respawn_fields_differ(base, candidate) is False
    assert config_requires_respawn(base, candidate) is False


def test_base_url_and_addendum_keep_their_comparison_rule():
    base = AgentConfig()
    # A trailing slash / host case is not a configuration change.
    assert config_requires_respawn(
        base, base.model_copy(update={'base_url': base.base_url + '/'})
    ) is False
    # None and '' mean the same "no addendum".
    with_none = base.model_copy(update={'system_prompt_addendum': None})
    with_empty = base.model_copy(update={'system_prompt_addendum': ''})
    assert config_requires_respawn(with_none, with_empty) is False
    # A real change still respawns.
    assert config_requires_respawn(
        base, base.model_copy(update={'system_prompt_addendum': 'be terse'})
    ) is True


TIER_FILES = (
    REPO_ROOT / 'agent' / 'core' / 'agent.py',
    REPO_ROOT / 'agent' / 'config' / 'audit.py',
)


@pytest.mark.parametrize('path', TIER_FILES, ids=lambda p: p.name)
def test_no_second_list_in_the_tier_files(path):
    """The two files that used to carry their own list must not carry one."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
            names = _canonical_string_literals(node)
            if len(names) >= 2:
                offenders.append((node.lineno, sorted(names)))
    assert offenders == [], f'{path.name} declares restart fields again: {offenders}'


def test_no_near_complete_copy_of_the_list_anywhere():
    """No module outside ``models.py`` may hold a re-declaration of the set.

    The bar is 6 of the 9 names in ONE literal.  Unrelated lists of config
    keys exist and legitimately name several of these fields (``agent/presenter
    /state_bridge.py`` maps 5 of them key-for-key, presets/projections name two
    or three), but a copy of *this* list has always named most of them -- the
    audit copy carried 7 of 9.  The precise bites are the identity, authority
    and behavioural tests above; this one only catches a wholesale re-paste.
    """
    offenders = []
    for path in _python_files('agent', 'web_ui', 'tools', 'llm_providers', 'session'):
        if path == REPO_ROOT / 'agent' / 'config' / 'models.py':
            continue
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except SyntaxError:  # pragma: no cover - not expected
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
                names = _canonical_string_literals(node)
                if len(names) >= 6:
                    offenders.append(
                        f'{path.relative_to(REPO_ROOT)}:{node.lineno} -> {sorted(names)}'
                    )
    assert offenders == [], 'a second restart-field declaration reappeared: %s' % offenders
