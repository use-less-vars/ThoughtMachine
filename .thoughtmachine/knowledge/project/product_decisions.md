---
tier: 2
title: Product decisions (running list)
owner: housekeeping
last_verified: 2026-12-27
last_verified_at: 2026-12-27T19:55:16Z
verified_against: [agent/config/models.py, agent/config/presets.py, session/tool_presets.py, resources/engineer_system_prompt.txt, tools/kb_schema.py]
verified_blobs: [agent/config/models.py=cef35e1239ca08c40224defa439e2a6095fb6d67, agent/config/presets.py=e6bfd3c70c4d6854357e2cb91cdbb84b24ed67c0, session/tool_presets.py=66ba4e34430393ce45b79d51faa1058733975a0a, resources/engineer_system_prompt.txt=ff0434c0fa777280578b97dd654070e2ef8940ef, tools/kb_schema.py=f284be22593dea08236f0f7c2532e6e140792e73]
expires_when: never
---

# Product decisions

A running list of product decisions: one section per decision, each paragraph
tagged with its evidence class and dated when the entry was written. Entries are
appended, not rewritten; a decision the operator reverses gets a new dated entry
below the old one, never an edit to it.

## Decision: Engineer mode and the tool set (2026-12-17)

[MEASURED] Engineer mode is currently a session mode that OWNS tool selection:
`agent/config/models.py:553-558` ("Enforce mode-specific tool presets")
overwrites `enabled_tools` with `AGENT_TOOLS` for mode "agent" and with
`ENGINEER_TOOLS` for mode "engineer", leaving it untouched only for "custom".
The sets live in `session/tool_presets.py` and are re-exported by
`agent/config/presets.py`. The same after-validator replaces the system prompt
with `resources/engineer_system_prompt.txt` for "engineer" and
`resources/default_system_prompt.txt` for "agent" (`agent/config/models.py`). So
in Engineer mode the user does not pick the tools, and the mode is shown in the
UI as a distinct mode rather than as a choice of tools.

[INFERRED] The operator reports that the mode also surfaces in the UI as a
badge. No badge citation was located in `agent/`: the only grep match for "badge"
there is the config-tier badge at `agent/core/agent.py:141`, which is about the
hot-swap/respawn verdict and not about the mode. The frontend was not searched in
this pass, so the badge is reported here as the operator's description and not as
a measured artefact.

[MEASURED] That coupling was the earlier design idea: a set of tools and a
system prompt belong together, so one mode selects both, and Engineer mode got
its own tool preset alongside its own prompt. The operator now DOUBTS this
idea - the pairing is what is being questioned, not the mode's existence.

[PLAN] The direction the operator is considering: ONE general system-prompt
family rather than a per-mode prompt, with Engineer mode differing by RANGE
rather than by TOOLS - Engineer mode means longer-range work, the operator not
doing the legwork, so the mode buys autonomy, not a different tool set. Tool
choice then belongs to the user, toggled freely in either mode, and a mode may
not silently overwrite it. Under this direction `ENGINEER_TOOLS` stops being a
mode boundary and the mode-specific prompt resource stops being the mode's main
expression.

[UNVERIFIED] Nothing in this direction is implemented: no code is written, no
ticket exists, and the current behaviour above is what the code still does.
Whether the UI badge and the tool lock are removed together, and by whom, is
undecided. Read this entry as the operator's stated doubt plus a direction, not
as a specification.

## Decision: the mode lock is removed — a mode supplies defaults, not a lock (2026-12-26)

[MEASURED] The reversal shipped in #774 (`115f21f1`, 2026-12-18, "feat(permissions):
two-axis policy (deny) + remove the mode lock"). `agent/config/models.py::_apply_mode_system_prompt`
now fills a field only when the caller left it unset: the mode's system-prompt
resource is applied only when `(self.system_prompt or '').strip()` is empty, so a
custom system prompt survives; `enabled_tools` is replaced with `AGENT_TOOLS` /
`ENGINEER_TOOLS` only when `'enabled_tools' not in self.model_fields_set`, so a
caller-supplied list (including `[]`) survives. Mode "custom" gets no mode
default and the worker mode is untouched. The `session/tool_presets.py` docstring
now calls the sets "applied as the DEFAULT tool list ... defaults, not a lock".

[MEASURED] `agent/config/presets.py` (the re-export) changed in the same commit,
and `session/tool_presets.py` gained `ViewImageTool` in #849 (2026-12-25);
`resources/engineer_system_prompt.txt` has not changed since the 2026-12-17 entry.

[MEASURED] Superseded, not edited: the 2026-12-17 entry's [MEASURED] line that the
after-validator "Enforce mode-specific tool presets" OVERWRITES `enabled_tools`
(at `agent/config/models.py:553-558`) and its closing [UNVERIFIED] line that
"nothing in this direction is implemented ... the current behaviour above is what
the code still does" are both false after #774. The 2026-12-17 text stays above as
the record of what was believed that day.

[INFERRED] What #774 delivered is the tool-choice half of the 2026-12-17 [PLAN]:
tool choice now belongs to the caller in every mode. Whether the Engineer-mode UI
badge was removed in the same wave was not checked in this pass.
