# DIRECTION - 2026-12-01

Dated rulings. A ruling here is true as of its date. It is superseded by a later dated
document, never by editing this one.

## 1. The Tima rename is a control-removal test, not a cosmetic chore

**Ruling.** The naming migration to Tima (W14) does not start until the vault root is
resolved in exactly one place and every module that hard-codes it reads that resolver. It
is blocked, not scheduled.

**Why.** The vault root is relocatable today: `thoughtmachine/vault.py:36` honours
`THOUGHTMACHINE_VAULT_ROOT` and falls back to `Path.home() / '.thoughtmachine'` at `:39`.
But the literal is frozen at import time in eight places across seven modules, and most of them
therefore ignore the override:

| Module | Line | What it freezes |
|---|---|---|
| `agent/config/loader.py` | `:15`, `:200` | `USER_DIR`, `VAULT_BACKUP_DIR` |
| `agent/config/audit.py` | `:27` | `AUDIT_LOG_PATH` |
| `agent/config/provider_profile.py` | `:14`, `:66` | `THOUGHTMACHINE_DIR`, and recreates it |
| `agent/config/models.py` | `:275` | the custom system prompt path |
| `agent/_log_root.py` | `:32` | the log root fallback |
| `thoughtmachine/security.py` | `:65` | `VAULT_ROOT` |
| `thoughtmachine/vault_repair.py` | `:64` | `DEFAULT_VAULT_ROOT` |

The `_log_root.py` row is the mildest: it honours the override and freezes the literal only as its
fallback, which is exactly the shape a rename would leave behind. The other five do not read the
override at all, except `vault_repair.py`'s CLI resolver (`:236-239`), which has the same
override-then-fallback shape.

The last one matters most. `thoughtmachine/security.py:65` is not a convenience path: it is
used as the vault-block boundary (`:404-408`, `:481`). A rename that moves the vault while
that literal stays put leaves the guard covering a directory the application no longer uses
- a control that cannot do its job and does not refuse. By our own rule, a control in that
state must REFUSE, never quietly become a different control.

There is also no migration. `thoughtmachine/bootstrap.py:171` calls
`ensure_vault_structure()`, which creates directories and never moves or adopts an existing
store. A rename would therefore strand every existing installation's authority - permissions,
knowledge, session history - behind a path the new build no longer reads, with nothing in
the system able to detect it.

**Therefore.** Tima is the worked example of the standing invariant: a snapshot of authority
may not outlive the moment it was true. The vault path is a snapshot of where the authority
lives. Renaming the product does not move the authority, and must not pretend to.

**Done means.** One resolver; no module holds the literal; a test sets
`THOUGHTMACHINE_VAULT_ROOT` to a temporary directory and asserts that the block boundary,
the audit log, the backup directory and the logs all follow it; and a second test asserts
that a pre-existing `~/.thoughtmachine` is either adopted by a named migration or refused
with a message that names the layer.

**Falsifier.** Set the env var, start the app, and find any state written under
`~/.thoughtmachine`: the resolver is not universal. Or remove the literal at
`security.py:65` and find a block-boundary test that still passes without touching the new
root: the boundary is not tied to the root it claims to protect.
