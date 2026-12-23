import pytest
from security.security_gate import check_atomic_operation


class TestCheckAtomicOperation:
    def test_allowed_filesystem_write(self):
        assert check_atomic_operation("filesystem:write", {"filesystem": "write"}, "test") is True

    def test_denied_filesystem_read_only(self):
        assert check_atomic_operation("filesystem:write", {"filesystem": "read"}, "test") is False

    def test_ask_treated_as_false(self):
        assert check_atomic_operation("filesystem:write", {"filesystem": "ask"}, "test") is False

    def test_unknown_category_returns_false(self):
        assert check_atomic_operation("unknown:read", {"filesystem": "write"}, "test") is False

    def test_malformed_string_returns_false(self):
        assert check_atomic_operation("no-colon", {}, "test") is False

    def test_empty_permissions_denies(self):
        assert check_atomic_operation("filesystem:write", {}, "test") is False

    def test_bool_permission_true(self):
        assert check_atomic_operation("container:true", {"container": True}, "test") is True

    def test_bool_permission_false(self):
        assert check_atomic_operation("container:true", {"container": False}, "test") is False

    def test_full_is_not_a_filesystem_level_and_fails_closed(self):
        # ``full`` is mcp's top tier under per-grain ordering, NOT a filesystem
        # level: a token that is no tier of the filesystem ladder satisfies
        # nothing, so the requirement fails closed.
        assert check_atomic_operation("filesystem:write", {"filesystem": "full"}, "test") is False

    def test_network_outbound_denied_with_write_grant(self):
        # 'outbound' ranks above plain 'write' (3.5 > 3) on the shared grant
        # scale: a bare write grant no longer satisfies an outbound-only
        # network requirement.
        assert check_atomic_operation("network:outbound", {"network": "write"}, "test") is False

    def test_network_outbound_allowed_with_outbound_grant(self):
        assert check_atomic_operation("network:outbound", {"network": "outbound"}, "test") is True

    def test_outbound_grant_satisfies_network_write(self):
        # outbound is a strict superset of write on network's scale.
        assert check_atomic_operation("network:write", {"network": "outbound"}, "test") is True

    def test_write_grant_satisfies_network_write(self):
        assert check_atomic_operation("network:write", {"network": "write"}, "test") is True

    def test_network_outbound_denied(self):
        assert check_atomic_operation("network:outbound", {"network": "banned"}, "test") is False

    # ── entry maps (design §4/§5b): the ENTRY's own policy decides ──────────

    def test_entry_map_filesystem_write_allowed(self):
        assert check_atomic_operation(
            "filesystem:write",
            {"filesystem": {"read": "allow", "write": "allow"}},
            "test",
        ) is True

    def test_entry_map_filesystem_write_denied(self):
        assert check_atomic_operation(
            "filesystem:write",
            {"filesystem": {"read": "allow", "write": "deny"}},
            "test",
        ) is False

    def test_entry_map_ask_is_not_preapproved(self):
        # an atomic pre-flight check runs in the worker context: it cannot
        # prompt, so an entry policy of 'ask' is NOT pre-approved.
        assert check_atomic_operation(
            "filesystem:write",
            {"filesystem": {"read": "allow", "write": "ask"}},
            "test",
        ) is False

    def test_entry_map_network_outbound_allowed(self):
        assert check_atomic_operation(
            "network:outbound", {"network": {"use": "allow"}}, "test"
        ) is True

    def test_entry_map_container_true_reads_the_use_entry(self):
        assert check_atomic_operation(
            "container:true", {"container": {"use": "allow"}}, "test"
        ) is True

    def test_entry_map_container_true_denied(self):
        assert check_atomic_operation(
            "container:true", {"container": {"use": "deny"}}, "test"
        ) is False
