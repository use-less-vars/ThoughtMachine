"""Mode -> filesystem-grain table tests.
Every ``KnowledgeBaseTool.mode`` must have a table entry; unknown modes fail closed.
"""

import tools.knowledge_base as kb

MODES = kb._declared_kb_modes()


def test_every_literal_mode_has_a_table_entry():
    assert set(MODES) <= set(kb._MODE_PERMISSION_CATEGORIES)


def test_no_table_key_outside_the_literal():
    assert set(kb._MODE_PERMISSION_CATEGORIES) <= set(MODES)


def test_unknown_mode_falls_back_to_write():
    assert kb.KnowledgeBaseTool.get_required_categories(
        {"mode": "definitely-not-a-mode"}
    ) == ["filesystem:write"]


def test_missing_mode_falls_back_to_write():
    assert kb.KnowledgeBaseTool.get_required_categories(None) == ["filesystem:write"]
    assert kb.KnowledgeBaseTool.get_required_categories({}) == ["filesystem:write"]


def test_permissionless_modes_stay_empty():
    for mode in ("status", "summary", "health"):
        assert kb.KnowledgeBaseTool.get_required_categories({"mode": mode}) == []
