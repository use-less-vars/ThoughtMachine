---
title: Master Onboarding Snapshot 2026-12-28
status: FROZEN SNAPSHOT
frozen_at_base: 31fe43fc54b546e4acf657d45f56140cbf279ea1
maintenance: none
evidence_classes: MEASURED, INFERRED, PLAN, REFUTED, UNVERIFIED
---

# Master Onboarding Snapshot 2026-12-28

## 0. How to read this snapshot

[PLAN] Adaptation note: this section adapts the generation 71 heading "How to read this document". From here on each section opens with one line naming the generation 71 heading it was derived from, so a reader holding both outlines can map them by eye rather than by guessing.
[MEASURED] The front matter above fixes the four framing facts: the title "Master Onboarding Snapshot 2026-12-28", the status FROZEN SNAPSHOT, a frozen_at_base of 31fe43fc54b546e4acf657d45f56140cbf279ea1, and maintenance: none, which means no later commit is expected to refresh any number in this file.
[MEASURED] Because maintenance is none, every byte count, line count and citation below is a fact about the frozen base and not about whatever branch a reader happens to be standing on; a reader who needs current numbers must re-measure their own base instead of editing this file.
[MEASURED] The five evidence tags are a tooling contract and not an editorial habit: `tools/kb_schema.py:96` declares the closed five-name EVIDENCE_CLASSES tuple that the front matter's evidence_classes line mirrors in display order.
[MEASURED] The tag must open the line, so `tools/kb_schema.py:108` compiles a pattern that anchors at the start, matches exactly one of the five names in square brackets, and then requires at least one space or tab followed by at least one non-space character.
[MEASURED] That pattern is consumed at `tools/kb_schema.py:363`, `tools/kb_schema.py:377` and `tools/kb_schema.py:381`, so a line that opens with an invented tag, a lowercase tag, or a tag followed by nothing fails the seam rather than passing silently.
[MEASURED] Line-number drift is live in the material this snapshot replaces: generation 71's onboarding document cites the class tuple at lines 80-86 and 78-86, the surrounding block at 78-95 and the regex at 92-95 of the same file, and at this base those constructs sit at line 96 and line 108 - about eighteen lines lower than generation 71 recorded them.
[REFUTED] The reading that a generation's line citations stay valid on a later base is refuted by that measurement: the two constructs were not rewritten, the file simply grew above them, and every citation shifted with it.
[MEASURED] The mechanical check behind this file is the same discipline: every backticked path in this document was tested for existence under the snapshot worktree, and every cited line number was tested against the real length of the file it names.
[PLAN] Scope of this slice: it covers sections 0 to 3 only. Later sections of the outline are written against the same frozen base and must not rewrite these bytes, so a correction belongs in a later generation snapshot rather than in an edit here.
[INFERRED] A reader who doubts any MEASURED line can repeat the check cheaply: extract every backticked span from the file, strip a trailing line citation if present, and test existence plus line bounds against the snapshot worktree - which is what the writer did before this file existed.

| Tag | What a reader may assume about a line carrying it |
| --- | --- |
| MEASURED | the fact was read or run inside this worktree at this base during the writing session |
| INFERRED | the claim is reasoning over MEASURED lines, which are quoted alongside it so the reasoning can be audited |
| PLAN | an editorial or forward-looking decision about this document or the work it schedules |
| REFUTED | a claim found in an existing artefact of this repository that measurement contradicts |
| UNVERIFIED | a claim carried forward that could not be checked here, with the reason stated on the same line |

[PLAN] How REFUTED is used here: it is not a verdict on a colleague's work, it is how a stale artefact of this repository is quoted accurately - the artefact is named, the contradicting measurement is given on the same line, and the reader is left with both.
[MEASURED] The tag distribution of this slice is deliberately lopsided toward MEASURED: the REFUTED lines exist only where a repository artefact contradicts a measurement, and the four UNVERIFIED lines each carry, on the line itself, the reason the claim could not be checked here.
[PLAN] Reading order for a first pass: section 1 for what this repository is and which three documents form the onboarding trio, section 2 for what moved in the commit window, section 3 for the architecture, boundary and invariant vocabulary at this base, then the remaining sections in later slices.
[INFERRED] If a reader has time for one section only, section 3 is the load-bearing one: it is the only section of this slice whose citations point at executable seams rather than at prose about them.
[UNVERIFIED] Two pull requests were reported open at the frozen base - one described as a phase 2 job-keyed join, numbered 896, and one described as bounded shutdown, numbered 900. Neither the number nor the subject of either appears anywhere in the window log used for section 2, so their state at the base is carried as told to the writer and is not confirmed from this worktree.
[UNVERIFIED] The exact ancestry of the frozen base commit inside the window log cannot be established from here: the worker container has no working git binary, and the checkout's .git entry is a zero-byte file, a limitation the handbook states in its own text about itself.
[MEASURED] That limit is why section 2 describes a window by reading a prepared log rather than by walking history, and why two of section 0's own lines carry UNVERIFIED rather than MEASURED.

## 1. What this repo is and the three-file onboarding trio

[PLAN] Adaptation note: this section adapts the generation 71 heading "The router: what to read first". Where generation 71 opened with a router table alone, this section first names the three documents the router is routing into.
[MEASURED] The repository is ThoughtMachine, a Python application (requires-python 3.11 or newer per `pyproject.toml`) whose onboarding corpus is three documents in docs/onboarding, each generation carrying one master snapshot plus a durable handbook.
[MEASURED] Measured at this base, the trio is: `docs/onboarding/GEN70_MASTER_ONBOARDING.md` at 102637 bytes and 534 lines, `docs/onboarding/GEN71_MASTER_ONBOARDING.md` at 110240 bytes and 704 lines, and `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` at 98375 bytes and 1602 lines.

| Document | Bytes | Lines | Role in the trio |
| --- | --- | --- | --- |
| `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` | 98375 | 1602 | durable handbook; longest, prose-first, not generation stamped |
| `docs/onboarding/GEN70_MASTER_ONBOARDING.md` | 102637 | 534 | generation 70 snapshot, one generation behind |
| `docs/onboarding/GEN71_MASTER_ONBOARDING.md` | 110240 | 704 | generation 71 snapshot, superseded by this file |

[MEASURED] The handbook states its own audience and its own currency at `docs/onboarding/NEW_ENGINEER_HANDBOOK.md:3-6`, including a last source sweep of 2026-11-16, which is older than both generation snapshots and older than every commit in the window described in section 2.
[MEASURED] The router that indexes the rest of docs/ is the table at `docs/ARCHITECTURE_SPINE.md:17-29`, eleven rows long, and the line above it at `docs/ARCHITECTURE_SPINE.md:15` says plainly that its byte counts are wc -c output taken on a dev tip commit 0210bb60, which is not this base.
[REFUTED] Three router rows are wrong against this base: `docs/host-port.md` is listed at 29422 bytes and measures 34405, `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` is listed at 97843 bytes and measures 98375, and `.thoughtmachine/knowledge/project/KB_MAP.md` is listed at 3601 bytes and measures 4616.
[REFUTED] The router's own rule is what makes those three rows matter rather than being trivia: `docs/ARCHITECTURE_SPINE.md:7` states that a claim without a cite is a hypothesis, and a byte count taken on another tip is exactly such a claim once the tip moves.
[MEASURED] The spine also fixes two conventions this snapshot respects: `docs/ARCHITECTURE_SPINE.md:37` puts generation numbers in commit messages rather than in filenames, and `docs/ARCHITECTURE_SPINE.md:35` maintains the list of documents that are candidates for archiving.
[MEASURED] Repository shape, per the same spine: the agent core is the agent/core package described at `docs/ARCHITECTURE_SPINE.md:45`, there is a security package noted at `docs/ARCHITECTURE_SPINE.md:47`, the tools tree holds 39 modules per `docs/ARCHITECTURE_SPINE.md:49`, the backend is the server, bridge and event-forwarder trio named at `docs/ARCHITECTURE_SPINE.md:51`, and the frontend is described as a W12 batch at `docs/ARCHITECTURE_SPINE.md:53`.
[MEASURED] Knowledge is three-tier by policy: `docs/KB_POLICY.md` is titled "KB Policy - three tiers, one rule", says at `docs/KB_POLICY.md:4` that it was written in generation 46 on 2026-10-20 against dev 44a638b8, and lays the Public, Internal and Diary tiers out in the table at `docs/KB_POLICY.md:9-13`.
[MEASURED] The internal tier is the machine's own project knowledge base under .thoughtmachine/knowledge/project, which at this base holds the schema `.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md` (39267 bytes, 248 lines), the map `.thoughtmachine/knowledge/project/KB_MAP.md` (4616 bytes, 68 lines) and the legacy index `.thoughtmachine/knowledge/project/KB_LEGACY_INDEX.md` (7731 bytes, 107 lines).
[MEASURED] The internal tier is not only those three index documents: it also holds the generation 71 handoff `.thoughtmachine/knowledge/project/ARCHITECTURE_HANDOFF_GEN71.md`, the orientation pair `.thoughtmachine/knowledge/project/MAIN_ONBOARDING.md` and `.thoughtmachine/knowledge/project/ORIENTATION.md`, the security pair `.thoughtmachine/knowledge/project/security_architecture.md` and `.thoughtmachine/knowledge/project/architecture_invariants.md`, the roadmap `.thoughtmachine/knowledge/project/v3_roadmap.md`, and the resource contract `.thoughtmachine/knowledge/project/resource_arc_contract.md`.
[MEASURED] Two bare names in that tier are traps for a careless cite: `.thoughtmachine/knowledge/project/CONTRACTS.md` is a second contract document living beside the public `docs/CONTRACTS.md`, and `.thoughtmachine/knowledge/project/design_container_lifecycle_and_reclamation.md` is the design behind the container seams cited in section 3.
[MEASURED] The same tier covers process and limits, at `.thoughtmachine/knowledge/project/CI_PROCESS.md` and `.thoughtmachine/knowledge/project/execution_tooling_limitations.md`, the second of which is the document a reader should open after hitting the missing-git-binary limit noted in section 0.
[MEASURED] The diary tier is the personal directory, holding `.thoughtmachine/knowledge/personal/lessons_learned.md`, `.thoughtmachine/knowledge/personal/bugs_and_fixes.md`, `.thoughtmachine/knowledge/personal/task_tracker.md`, `.thoughtmachine/knowledge/personal/handoffs.md` and `.thoughtmachine/knowledge/personal/agent_lane_notes.md`, with older material rotated under `.thoughtmachine/knowledge/_archive/`.
[MEASURED] Outside the three tiers but inside .thoughtmachine sit the working documents, including `.thoughtmachine/working_docs/backlog-triage.md`, `.thoughtmachine/working_docs/AUDIT_TRUTH_THINGS_SECURITY.md` and the design record `.thoughtmachine/working_docs/design-worker-capability-registry.md`, plus `.thoughtmachine/proposals/pause-observation.md` and a small pull-request body cluster in .thoughtmachine/pr-bodies.
[MEASURED] `.thoughtmachine/line_number_report.md` also sits at that level; it is a report about line numbering and not a policy document, so it is not a fourth tier.
[MEASURED] The schema document's front matter declares tier 2, last_verified 2026-12-27, last_verified_at 2026-12-27T23:45:45Z and expires_when 2027-03-12, and binds itself to content digests through a verified_blobs list naming tools/knowledge_base.py at 55713b81, tools/kb_schema.py at f284be22 and tools/kb_size_ratchet.py at bfa734d9.
[MEASURED] Top-level runtime and setup entry points, all measured this session: `README.md` (8398 bytes, 147 lines), `thoughtmachine_entry.py` (2710 bytes, 60 lines), `setup_workspace.py` (3326 bytes, 100 lines), `install.sh` (15386 bytes, 377 lines), `start_thoughtmachine.sh` (36443 bytes, 861 lines), `start_thoughtmachine.bat` (14625 bytes, 396 lines), `start_windows.py` (15634 bytes, 464 lines), `live_smoke_docker.py` (43207 bytes, 930 lines) and `conftest.py` (12875 bytes, 291 lines).
[MEASURED] `pyproject.toml` (1924 bytes, 62 lines) classifies Python 3.11 through 3.14, declares one console script named tm-logs pointing at agent.cli.logs:main, and sets pytest testpaths to tests plus web_ui/backend/tests.
[MEASURED] Packaging and policy files sit at the root beside the launchers: `PACKAGING.md`, `SECURITY.md` and `check_tm.bat`, along with system_prompt.txt and thoughtmachine.spec.
[MEASURED] Continuous integration at this base is six workflow files: `.github/workflows/contract-gate.yml`, `.github/workflows/cross-platform-smoke.yml`, `.github/workflows/first_start_ci.yml`, `.github/workflows/platform-matrix.yml`, `.github/workflows/platform-matrix-macos.yml` and `.github/workflows/python-version-matrix.yml`.
[MEASURED] Those six workflows are the machine-readable half of the question the contract ledger asks in its closing sections, "what CI actually runs" at `docs/CONTRACTS.md:654` beside "how this document stays honest" at `docs/CONTRACTS.md:645`.
[MEASURED] Two things a reader may look for are absent from this worktree and are therefore never cited as a path here: the .thoughtmachine/design directory, whose design notes exist only in the main checkout, and any Makefile or CLAUDE.md at the root.
[INFERRED] So a path that a generation 71 note cites under .thoughtmachine/design will not resolve inside this snapshot worktree, and a reader chasing one must treat the main checkout as its home rather than assuming the citation is broken.
[MEASURED] The older governance and architecture documents a reader will also be sent to, measured: `docs/ARCHITECTURE_SPINE.md` (19888 bytes, 177 lines), `docs/CONTRACTS.md` (59534 bytes, 764 lines), `docs/SECURITY_BOUNDARY.md` (6812 bytes, 97 lines), `docs/host-port.md` (34405 bytes, 534 lines), `docs/KB_POLICY.md` (7994 bytes, 160 lines), `docs/ARCHITECTURE_MACHINE_MODEL.md` (23172 bytes, 360 lines), `docs/CONTROL_PLANE.md` (52818 bytes, 914 lines) and `docs/DESIGN_RESOURCES.md` (40821 bytes, 203 lines).

## 2. What changed in the window 2860dad4..dev@31fe43fc

[PLAN] Adaptation note: this section adapts the generation 71 heading "What changed since generation 70". It replaces a generation delta with a commit window, because the artefact actually available this session is a prepared commit log for a range, and no git history is readable.
[MEASURED] That log lives outside this worktree, read-only, under .thoughtmachine/design in the main checkout; it is 34996 bytes and 494 lines, formatted as short hash, ISO date and subject, with 99 subject lines, a diffstat separator at line 100, and a final line 494 reading 393 files changed, 50255 insertions(+), 7439 deletions(-).

| Theme in the window | Representative subjects | Where to read next |
| --- | --- | --- |
| Knowledge-base and evidence gate | 905, 904, 903, 902, 828 | `.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md` |
| User-declared resources and credentials | 839, 858, 852, 854, 873 | `docs/CONTRACTS.md` |
| Permission and security vocabulary | 818, 819, 820, 833, 848 | `docs/SECURITY_BOUNDARY.md` |
| Stopping and waits | 800, 801, 802, 805, 809, 813, 880, 890 | the stop seams cited in section 3 |
| Interface | 826, 847, 877, 885, 891 | `web_ui/frontend/src/globalApi.js` |
| First-run and platform | 829, 835, 836, 844, 859 | `PACKAGING.md` |

[MEASURED] Its range is not this section's range: the oldest subject in the log is 51e67b15 dated 2026-12-19 and the newest is 2a84cf83 dated 2026-12-28, and a substring search over the whole file finds no occurrence of 896, 900, 31fe43fc or 2860dad4.
[REFUTED] The assumption that this log enumerates exactly the commits between 2860dad4 and 31fe43fc is refuted by that search: neither endpoint hash appears anywhere in the file, so the log is evidence about a neighbouring range and not a complete inventory of the window in this heading.
[INFERRED] The window is therefore described below as approximately a ten day range ending 2026-12-28, which is consistent with two further pull requests being open at the base and absent from the log.
[MEASURED] The largest theme by subject count is knowledge-base verification and the evidence gate: the subjects name pull requests 905 for content-addressed verified_blobs, 904 for failing only on growth against a base revision in `scripts/verify_kb_alive.py`, 903 for a register with due dates and a no-growth rule, 902 for an ISO-8601 staleness bound, and 828 for a verification mode plus a twenty-three document register; further subjects in the theme name 827, 830, 831, 845, 851, 853, 856, 857, 865, 869, 875, 878, 883, 884 and 895.
[MEASURED] The second theme is user-declared resources and credentials: the log names 839 and 858 for two R1 slices (one definition per resource, and the needs.credentials boundary), 837 for catalog placement and needs, 840 for credential name shape, 852 for three credential-contract holes, 854 for Contract 9 raised to partial and Contract 10 recorded as a gap in the docs, 868 and 870 for credential row shape, 873 for the gate running tests/test_solver_needs_credentials.py, and 834, 866 and 881 for three R3 slices.
[MEASURED] The third theme is permission and security vocabulary: the log names 818 for per-grain level ordering, 819 for a policy axis in storage and the gate, 820 for a binary workspace ceiling, 822 for entry-policy vocabulary entries, 804 for an unusable stored grant landing on the deny token, 807 for the legacy ask prompt refusing, 833 for a per-operation git write gate and a container start tool that refuses resource-class starts, 846 for worktree add pinned to the feature-branch write entry, 848 for a spawn filter that keeps a params-dependent tool if any call shape is grantable, 849 for a view-image tool, and 867 for an orphaned connect tool deleted.
[MEASURED] The fourth theme is stopping, and it is unusually coherent: the log names 800 for waits mirroring the interrupt predicate, 801 for a process-mode reply wait, 802 for a stop reason consistent across join, sleep and container mirrors, 805 for an approval prompt observing stop, 809 for the join-budget wait observing stop, 813 for the worker-query wait observing stop, 880 for a session stop winding down live workers, and 890 for a stop-interrupted wait saying so at its own layer.
[MEASURED] The fifth theme is the interface: the log names 796 for an import surface, 808 for session resource rows, 826 for the permission vocabulary being served, 832 for a permission chip, 847 for the served permission label winning, 855 for tool result images, 861 and 864 for a setup doctor panel, 874 for credentials panel use and rotate, 876 for worker tool images, 877 for resource cards declaring credentials, 879 for a doctor panel showing auth posture, 885 for a credentials tab listing real references, 887 for renaming a workspace, 889 for an MCP servers tab and 891 for a workspace providers tab.
[MEASURED] The sixth theme is first-run and platform work: the log names 829 for Windows first-run launchers, a WinError 193 path, clean stop, a home resolver, Docker being optional and setup status, 835 for installer logs under logs/ with a doctor shim and a rebuilt `PACKAGING.md`, 836 and 859 for an advisory check that never fails an install and a per-check advisory flag on the setup status route, 844 for macOS being informational on pull requests and nightly on dev, and 803 for an unread host-port pipe.
[MEASURED] The document-citation gate has its own run of subjects: 817 for a green citation gate, 815 for a per-touched-document citation gate, 825 for a checkout-local receipt citations bucket, and 892 for a knowledge-base split under the size ratchet; the remaining subjects, which are hygiene and tests, name 794, 795, 797, 798 for the generation 71 snapshot itself, 799, 806, 810, 811, 812, 814, 816, 821, 823, 824, 838, 843 and 888.
[MEASURED] Two of the gates those subjects describe are measurable in the tree: `scripts/verify_kb_alive.py` is 28183 bytes and 623 lines and `scripts/verify_doc_citations.py` is 57227 bytes and 1215 lines, so both exist as code at this base and not only as commit subjects.
[MEASURED] `tests/test_solver_needs_credentials.py` likewise exists at this base, which is consistent with the subject naming pull request 873 that makes the gate run it.
[INFERRED] Because each of those descriptions is taken from a subject line and never from a diff, section 2 is a map of what was attempted in the range and not a verified inventory of what landed; the diffstat line gives scale only, at 393 files and roughly fifty thousand inserted lines.
[PLAN] How to use the theme list: treat it as a map for finding a commit by number, not as a changelog to quote; where a subject matters to a reader, that reader should open the code anchor the subject implies.
[MEASURED] The scale itself is a fact worth carrying: 393 files changed with 50255 insertions and 7439 deletions is five times the size of the largest document the trio contains, which is why no generation snapshot can be a diff and must stay a map.
[UNVERIFIED] Whether the two pull requests reported open at the base, 896 and 900, touch any of the themes above is not determinable here: both are absent from the log, and there is no readable git history to walk.

## 3. The architecture as of the base

[PLAN] Adaptation note: this section adapts the generation 71 heading "Threat model, security boundary, invariants". It keeps the boundary and invariant content and puts the architecture census in front of it, because the boundary statement is only meaningful once the surfaces it bounds are named.
[MEASURED] The threat model is written down as a contract ledger: `docs/CONTRACTS.md` is 59534 bytes and 764 lines at this base, its verdict vocabulary is defined at `docs/CONTRACTS.md:23-27` as enforced, partial and gap, and the section that collects gaps is at `docs/CONTRACTS.md:593`.
[MEASURED] The contract headings in that file sit at `docs/CONTRACTS.md:29`, `docs/CONTRACTS.md:69`, `docs/CONTRACTS.md:161`, `docs/CONTRACTS.md:226`, `docs/CONTRACTS.md:283`, `docs/CONTRACTS.md:311`, `docs/CONTRACTS.md:347`, `docs/CONTRACTS.md:394` and `docs/CONTRACTS.md:519`, and they are numbered 1, 2, 3, 5, 6, 7, 8, 9 and 10 - no contract 4 heading appears in the file.
[MEASURED] Their verdict lines sit at `docs/CONTRACTS.md:63`, `docs/CONTRACTS.md:154`, `docs/CONTRACTS.md:215`, `docs/CONTRACTS.md:256`, `docs/CONTRACTS.md:307`, `docs/CONTRACTS.md:340`, `docs/CONTRACTS.md:386`, `docs/CONTRACTS.md:487` and `docs/CONTRACTS.md:570`, which is nine verdicts for nine contract headings.
[MEASURED] Contract 9 is stated at `docs/CONTRACTS.md:394` as "A credential value reaches a child process only through a grant-checked, name-audited resolution", and its verdict at `docs/CONTRACTS.md:487` reads enforced for the narrowed claim, the narrowing being that no credential value reaches a child's argv.
[MEASURED] Contract 10 is stated at `docs/CONTRACTS.md:519` as "A user-declared resource can only name authority the vocabulary already has", and its verdict at `docs/CONTRACTS.md:570` is a gap: nothing in the tree can make a definition outside the shipped set into authority.
[MEASURED] The ledger closes with two more sections a reader should not skip, "How this document stays honest" at `docs/CONTRACTS.md:645` and "What CI actually runs, and what this document does not claim" at `docs/CONTRACTS.md:654`.
[MEASURED] The boundary document `docs/SECURITY_BOUNDARY.md` is 6812 bytes and 97 lines, is titled "The security boundary", and states at `docs/SECURITY_BOUNDARY.md:5` that it was last reconciled 2026-12-01 against dev c1d30960.
[REFUTED] Reading `docs/SECURITY_BOUNDARY.md` as reconciled against the frozen base is refuted by its own line 5: 2026-12-01 predates every commit named in the window log, so the document is deliberately older than the base.
[MEASURED] What the boundary is, per `docs/SECURITY_BOUNDARY.md:9-12`, is a container envelope plus a per-call gate: two concentric constraints, one on what a container may be, one on whether this particular call is allowed at all.
[MEASURED] Host access is funnelled through one chokepoint: `docs/host-port.md` is 34405 bytes and 534 lines, titled "Host Port: the single chokepoint for host access", marked at `docs/host-port.md:3` as "Status: shipped, with one deferral.".
[MEASURED] The port's export surface at `docs/host-port.md:4-5` is a synchronous run, an asynchronous run, a result type, a handle type, an authorized-values set and a credential-shaped set, and the document states that this is the only module in thoughtmachine and tools that may import subprocess without exception.
[MEASURED] The port's own implementation is 78587 bytes and 1834 lines in `thoughtmachine/host_port.py`, where `thoughtmachine/host_port.py:947` is the credential declaration check and `thoughtmachine/host_port.py:1134` is the preflight.
[MEASURED] The module that enforces the evidence tags of section 0 is a small peer of the port: `tools/kb_schema.py` is 40926 bytes and 1165 lines, so the rule this document obeys can be read end to end in one sitting.
[MEASURED] The core execution path is the largest thing in the tree: `agent/core/agent.py` is 196955 bytes and 3412 lines, `agent/core/tool_executor.py` is 83688 bytes and 1584 lines, and the backend `web_ui/backend/server.py` is 387666 bytes and 7539 lines, beside `web_ui/backend/bridge.py` (232071 bytes, 4571 lines) and `web_ui/backend/workspace_routes.py` (178513 bytes, 4288 lines).
[MEASURED] Stopping is wired at four named seams a reader can open directly: `tools/workspace/worker_manager.py:601` defines stop worker, `tools/workspace/worker_thread.py:3629` defines the cooperative stop request, `web_ui/backend/bridge.py:2618` defines request stop, and `web_ui/backend/workspace_routes.py:1630` defines the single-worker stop-instance helper.
[MEASURED] Inside the worker the stop path is guarded by a stop-already-pending predicate at `tools/workspace/worker_thread.py:212`, and the stop action itself is handled at `tools/workspace/worker_thread.py:12403`; the worker body file is 649148 bytes and 12803 lines, and `tools/workspace/worker_manager.py` is 46817 bytes and 1148 lines.
[MEASURED] The worker's offered tool list is derived by the worker and not by the gate: `tools/workspace/worker_thread.py:1205` is the tool universe, `tools/workspace/worker_thread.py:1237` canonicalises a tool name, `tools/workspace/worker_thread.py:1245` yields the granted tool names, and `tools/workspace/worker_thread.py:8378` builds the tool registry.
[INFERRED] The spawn-filter subject of section 2 - pull request 848 keeping a params-dependent tool when any of its call shapes is grantable - asks the same question the granted-tool-names helper answers at worker start: whether a tool is offered at all, given what the grants allow.
[INFERRED] Those four functions are the nearest landed analogue of a gate-derived offered toolset, and they are an analogue only: what they derive is the list the worker offers, and each call it makes is still checked at the gate afterwards.
[MEASURED] Declared resources are loaded and validated in `thoughtmachine/resource_definitions/loader.py` (24435 bytes, 526 lines), with `thoughtmachine/resource_definitions/loader.py:125` loading definitions, `thoughtmachine/resource_definitions/loader.py:183` validating them, `thoughtmachine/resource_definitions/loader.py:388` validating credentials specifically, and `thoughtmachine/resource_definitions/loader.py:463` producing the catalog view that the interface is served.
[MEASURED] Container reuse is decided at `infra/container_manager.py:5489`, announced once at `infra/container_manager.py:3604`, and backed by a name index whose entry points sit at `infra/container_manager.py:1405` for ensure, `infra/container_manager.py:1436` for register, and `infra/container_manager.py:416` plus `infra/container_manager.py:1455` for forget; the file is 351486 bytes and 7401 lines.
[MEASURED] The prose behind those seams is the internal design record `.thoughtmachine/knowledge/project/design_container_lifecycle_and_reclamation.md`, which is the document to open before treating a reuse path as a create path.
[MEASURED] Git write identity and worktrees live in `tools/git_write_tool.py` (126991 bytes, 2503 lines), at `tools/git_write_tool.py:985` for the primary worktree probe, `tools/git_write_tool.py:1707` for the commit identity pins, `tools/git_write_tool.py:2101` for the resolved worktree path and `tools/git_write_tool.py:2108` for the worktree add itself.
[MEASURED] The credential surface on the frontend is `web_ui/frontend/src/components/GlobalCredentials.jsx` (9081 bytes, 262 lines), with the workspace page at `web_ui/frontend/src/components/workspace/WorkspaceDetailPage.jsx` (69987 bytes, 1954 lines) and the API client at `web_ui/frontend/src/globalApi.js` (10830 bytes, 288 lines).
[MEASURED] Two dated design notes sit inside this worktree and are citable here: `docs/design/async-control-2026-12-26.md` at 16523 bytes and `docs/design/contract10-user-resources-2026-12-26.md` at 17949 bytes, the second being the note behind the gap recorded for Contract 10.
[INFERRED] The invariant a reader should carry out of this section is the shape the citations describe: authority is granted per call at a gate, then constrained again by the container envelope and by the audited host port, so a capability offered by a tool, a resource definition or the interface is never by itself authority.
[INFERRED] A second invariant follows from the ledger rather than from the prose: a verdict is a measurement with a date, not a promise, which is why nine contracts carry nine verdicts and why the boundary document names the dev commit it was reconciled against.
[INFERRED] The practical consequence of the gap verdict on Contract 10 is that a reader should not build a threat model on user-declared resources beyond the vocabulary the code already ships: the ledger states out loud that nothing in the tree can widen it.
[MEASURED] Internal invariants are written down outside the public docs as well, at `.thoughtmachine/knowledge/project/architecture_invariants.md` and `.thoughtmachine/knowledge/project/security_architecture.md`, so a reader comparing an internal claim with a public verdict has both texts to hand.
[UNVERIFIED] Four topics named in the outline for this generation have no landed artefact this session could find and are carried as open rather than described: the stop propagation and stop-wait re-query design, the gate-derived offered toolset of phase 1, a credential panel shape fix, and a design note referred to as SL0. For the first, the code anchors cited above are the closest measurable target.

## 4. The worker lifecycle and control

[PLAN] Adaptation note: this section adapts the generation 71 heading "The state machines and the signal bus". It keeps the control-plane subject and drops the signal-bus census, because what the outline anchors for worker control is code and one dated design note, not a bus inventory.

[MEASURED] The outline commissioned this section against three topics with real anchors - stop propagation and busy re-query, the P2 job-keyed join, and the worker spawn filter - and named a fourth with no anchor at all (a design note referred to as SL0, which a case-insensitive search of this worktree finds nowhere).
[MEASURED] Most of the control surface is one module: `tools/workspace/worker_thread.py` is 12803 lines at this base, so every claim below names a symbol and gives a line only where this session measured one.
[MEASURED] The worker-side stop request is `tools/workspace/worker_thread.py::request_cooperative_stop` (line 3629): a caller asks a running worker to stop cooperatively rather than killing it.
[MEASURED] The module-level helper other modules import is `tools/workspace/worker_thread.py::request_worker_cooperative_stop` (line 8404), and `docs/design/async-control-2026-12-26.md` records it as the only wire today from a session-level STOP to a cooperating worker.
[MEASURED] A second stop is suppressed by `tools/workspace/worker_thread.py::_stop_already_pending` (line 212), which lets the tree report that a stop is already pending instead of re-sending one.
[MEASURED] The edge into that wire is `web_ui/backend/bridge.py::_stop_session_workers` (line 2534), reached from the session-stop path, and the request entry a client uses is `web_ui/backend/bridge.py::request_stop` (line 2618).
[MEASURED] One instance is stopped through `web_ui/backend/workspace_routes.py::_stop_worker_instance` (line 1630) and a whole registry through `tools/workspace/worker_manager.py::stop_worker` (line 601).
[MEASURED] The bulk form is a first-class control action rather than an ad-hoc signal: `tools/workspace/worker_thread.py::_action_stop` (line 12403) takes a list of workers and returns a result object.
[MEASURED] The stop theme is visible in the window commits as a series of separate fixes, from the STOP reason being made consistent across join, sleep and the container mirrors to later propagation work; the outline's theme list groups those subjects together.
[REFUTED] The design note's own line numbers have drifted from this base: it places `tools/workspace/worker_thread.py::request_worker_cooperative_stop` at about 8259 where the definition now measures at 8404, and it places `tools/workspace/worker_query.py::WorkerBusyError` at 226 where the class now measures at 265; the symbols are right, the numbers are not.
[MEASURED] The wait loop is sliced rather than blocking: `tools/workspace/worker_thread.py::send_query` (line 3320) re-reads the interruption signals on each slice, and the precedence lives in exactly one function, `tools/workspace/worker_thread.py::_wait_interrupt_reason` (line 3255).
[MEASURED] That precedence is stop, then paused, then turn cancel, and the design note records the operator ruling that confirmed it tree-wide and asked the duplicated slice loops to call the one function instead of copying it.
[MEASURED] The reason becomes a reply in `tools/workspace/worker_thread.py::_interrupted_reply`, and the note records the same precedence mirrored in `tools/container_control.py`, `tools/sleep_tool.py` and `tools/workspace/worker_runtime_process.py`.
[MEASURED] Caller-side blocking is `tools/workspace/worker_query.py::strict_wait_for_reply` (line 193), with the send half `tools/workspace/worker_query.py::deliver_query_and_block` (line 418).
[MEASURED] Busy re-query is refused before any wait starts: `tools/workspace/worker_query.py::WorkerBusyError` (line 265) is raised ahead of the wait, and the refusal is pinned by `tests/test_worker_busy_requery_refuses.py`.
[INFERRED] Because the exception is raised before the wait begins, a refused re-query never reaches the worker and leaves no trace in its history; the design note states that as the landed behaviour and the class's position in the module is consistent with it.
[PLAN] A queue variant is planned and NOT ruled in: the note lists four conditions a queue would have to meet - explicit opt-in, at most one pending query per worker, a readable queued state, and a stop-observable wait that removes the pending entry - and the operator ruling says the refusal stays the default.
[MEASURED] The interruption signals are process- and task-scoped bindings in `tools/cancellation.py`: `tools/cancellation.py::bind_stop_event` (line 100), `tools/cancellation.py::active_stop_event` (line 118) and `tools/cancellation.py::pause_requested` (line 130) are what a wait reads instead of inventing its own cancel source.
[MEASURED] The job registry is `tools/workspace/job_registry.py::WorkerJobRegistry` (line 60), and its wait is global: `tools/workspace/job_registry.py::WorkerJobRegistry.wait_for_change` (line 471) blocks one condition variable that every mutation wakes and every waiter re-reads.
[MEASURED] The one per-job wait in the tree is solver-specific, and the note names `tools/host_solver_tool.py` and `tools/signal_bus.py` as the shape to generalise, including the channel keyed on the job id.
[PLAN] The P2 job-keyed join is OPEN at this base: the proposal is one wait keyed on the job returning a named outcome (done, timeout, stopped, paused, cancelled, refused) from one precedence function, accepted as a ruling and implemented nowhere this session could measure.
[UNVERIFIED] The brief records a pull request open at the frozen base for that P2 work (number 896); the window log carries no subject for it, so this snapshot can neither date it nor bound its scope.
[MEASURED] The stop-wait follow-up is named but not landed: the note records that a wait interrupted by STOP used to hand back a status of ok, and places that work in a pull-request note that is not present in this worktree.
[PLAN] A worker-to-parent ask (the note's P3) is deferred by the operator ruling until a pending ask is visible in the UI, and the note states plainly that no such forwarding path exists in this tree today.
[MEASURED] Resume-limbo is a client-side bound rather than a server guarantee: `web_ui/frontend/src/components/__tests__/QueryBar.resume_limbo.test.jsx` (lines 5-10) records that resume is fire-and-forget like pause, and that the pending-resume intent is cleared by a state frame, by Stop, or by the bar's own ten-second bound.
[MEASURED] The same test drives the bound: after 10001 ms of silence it asserts the pending intent is dropped, the resuming notice is gone, the silence is reported in words, and the operator's draft is kept.
[INFERRED] So resume-limbo is closed on the client and still open on the server: a backend that never answers no longer leaves the bar claiming a resume indefinitely, but nothing there confirms the session state.
[MEASURED] Journal reclaim is worker-side and fully nameable: `tools/workspace/worker_thread.py::_adopt_predecessor_journal` (line 1790) adopts a predecessor's record, `tools/workspace/worker_thread.py::_capped_predecessor_journal` (line 1905) is the capped variant, and `tools/workspace/worker_thread.py::_read_journal_generation` (line 4454) reads the generation.
[MEASURED] Journal writes go through `tools/workspace/worker_thread.py::_journal_write` (line 4709); a record belonging to a foreign incarnation is handled by `tools/workspace/worker_thread.py::_journal_archive_foreign` (line 4803) after the liveness check in `tools/workspace/worker_thread.py::_journal_foreign_incarnation_is_live` (line 4877).
[MEASURED] A refused journal write is made audible rather than swallowed: `tools/workspace/worker_thread.py::_journal_note_refusal` (line 4919) raises it, and `agent/events.py` names the degraded-journal event at line 104 with a comment recording that it is the one channel that made a refused journal write audible.
[MEASURED] The remaining journal paths are named consistently - `tools/workspace/worker_thread.py::_journal_clear` (line 4971), `tools/workspace/worker_thread.py::_journal_cancel` (line 5004), `tools/workspace/worker_thread.py::_journal_interrupt_job` (line 5056) and `tools/workspace/worker_thread.py::_journal_close_capped_job` (line 5112) - with a health readout at `tools/workspace/worker_thread.py::_journal_health` (line 7928).
[INFERRED] Reclaim archives before it overwrites: a foreign record is archived only once its incarnation is known not to be live, and a capped job is closed rather than truncated. This line is inferred from the symbol names and their call order, not from a full read of those paths.
[MEASURED] Parking is the sibling of stopping: `tools/workspace/worker_thread.py::request_park_after_turn` (line 3677), `tools/workspace/worker_thread.py::_enter_park_after_turn` (line 3703) and the predicate `tools/workspace/worker_thread.py::_holding_park` (line 3967).
[MEASURED] Kill is a distinct operation that carries a reason into the record: `tools/workspace/worker_thread.py::kill` (line 3829) takes a journal reason argument.
[MEASURED] Bounded shutdown exists at this base only as a timeout on the sweep: `tools/workspace/worker_thread.py::shutdown_workers` (line 8397) defaults to a 5.0 second timeout, and the module's own comment at line 397 says a failing shutdown hook fails the sweep loudly instead of reporting a clean stop over a leaked process.
[PLAN] Bounded shutdown as a designed property is OPEN at this base: the brief records a pull request open for it (number 900), and this snapshot does not describe it as shipped.
[UNVERIFIED] PR 900's content could not be read: the window log has no subject for it and no design note in the tree is named for bounded shutdown, so the bounded-shutdown claim rests on the brief alone.
[MEASURED] The design note's implementation order puts the gate-derived offered toolset first, the job-keyed join second and Contract 10 slice 1 third - which places this section's two open items ahead of section 5's Contract 10 work.
[MEASURED] The control surface is not backend-only: `web_ui/frontend/src/components/ConfigPanel.jsx` is the other file the outline's stop-propagation search ranked, so a stop a reader observes in the UI crosses a file this section does not otherwise describe.
[INFERRED] Read as three layers, this section is one landed cooperative stop path, one landed refusal semantic for busy re-query, and two accepted-but-unbuilt proposals; a reader who describes either proposal as shipped has the order backwards.

## 5. Tools, grants, credentials and containers

[PLAN] Adaptation note: this section adapts the generation 71 heading "The resource arc: scope, gate, port, audit, job, receipt, residual". It narrows the arc to the four surfaces the outline anchors in code - the worker's tool universe, credentials and their validation, the host port as the router table, and container reuse - and carries Contract 10 as a design of record whose code is absent.

[MEASURED] The worker's tool universe is computed once and keyed canonically: `tools/workspace/worker_thread.py::_worker_tool_universe` (line 1205) maps a canonical name to a tool class, `tools/workspace/worker_thread.py::_canonical_worker_tool_name` (line 1237) normalises a requested name to that key, and `tools/workspace/worker_thread.py::_worker_granted_tool_names` (line 1245) derives the granted list from a registry.
[MEASURED] The registry builder behind all three is `tools/workspace/worker_thread.py::_build_tool_registry` (line 8378).
[MEASURED] The spawn filter is grant-shaped rather than name-shaped: a window commit in this range records that the spawn filter keeps a params-dependent tool when any call shape is grantable.
[INFERRED] That is why the canonical-name step sits in front of the filter: two spellings of one tool must be filtered by the same grant, or the filter has a hole a caller can pick.
[PLAN] The gate-derived offered toolset (the design note's P1) is OPEN and is the first item in that note's implementation order: capability is selected today by a mode string and an authored list, and the proposal is that the offered list be computed from the same gate the executor enforces.
[PLAN] The operator ruling recorded in `docs/design/async-control-2026-12-26.md` keeps an explicit operator allowlist that can only narrow the gate-derived set, so no deployment widens silently when that change lands.
[MEASURED] No landed P1 code is present in this worktree: the outline's anchor note records only a pull-request note and the plan section of the design note, and names the grant-derived worker tool list as the nearest landed analogue.
[MEASURED] The intersection P1 builds on already exists in a narrower form and is pinned by `tests/test_capability_registry_intersection.py`; the design note names its four cases, including the one where an empty enabled list stays empty even if allowed.
[MEASURED] The gate that decides every call is `security/security_gate.py::get_effective_permissions`, and a refusal renders through `agent/core/tool_executor.py::_record_tool_refusal`, which is where the allowed list a model sees is produced.
[MEASURED] The credential panel is `web_ui/frontend/src/components/GlobalCredentials.jsx` (262 lines, one default-exported component at line 36), and the workspace-side surfaces are the credentials and providers tabs.
[MEASURED] Several window commits move those surfaces: the credential panel declares its use and rotates in place, credential rows come from the served bare-array shape, the workspace Credentials tab lists real credential references, and the workspace Providers tab is restored and wired for credential and provider reference add and remove.
[MEASURED] The import surface is deliberately pointer-shaped: a window commit introduces the import surface for credential and provider references and says in its own subject that they are pointers, not grants.
[MEASURED] Backend validation is generic resource-definition validation rather than a credentials-only path: `thoughtmachine/resource_definitions/loader.py::load_definitions` (line 125) loads the definitions, `thoughtmachine/resource_definitions/loader.py::_validate` (line 183) validates an entry, `thoughtmachine/resource_definitions/loader.py::_validate_credentials` (line 388) is the credential check, and `thoughtmachine/resource_definitions/loader.py::resource_catalog_view` (line 463) is the served view.
[MEASURED] The definitions are data files at this base: `thoughtmachine/resource_definitions/credential.json` sits beside one JSON file per resource in the same directory as the loader.
[MEASURED] The credential naming rule has a CI pin: a window commit adds `tests/test_solver_needs_credentials.py` to the contract gate, and another commit makes resource cards declare the credentials they need.
[MEASURED] Contract 10 is the heading at `docs/CONTRACTS.md:519`, and its verdict at `docs/CONTRACTS.md:570` is GAP - the sentence says nothing in the tree can make a definition outside the shipped set into an effective one.
[MEASURED] The contract above it is not untouched either: Contract 9 sits at `docs/CONTRACTS.md:394` with its verdict at `docs/CONTRACTS.md:487`, and a window commit documents Contract 9 as PARTIAL alongside Contract 10 as GAP.
[MEASURED] The design of record for Contract 10 is `docs/design/contract10-user-resources-2026-12-26.md`, and its closing line states that Contract 10 stays GAP until its receipts exist and that slice 1 is host placement only.
[MEASURED] That note designs define-once in the vault, import by reference pinned to a revision, one generic invoking tool, and eight receipts - define, import, pin and drift, gate, port, audit, call and revoke.
[MEASURED] The operator rulings in it settle the shape a reader would expect to quote: one file per resource under the vault, a revision hashed over the invocation-relevant subset only, a dangling reference report, distinct disabled and not-imported messages, a grain per user resource, per-verb entries, one audit row per call, and hand-authored vault files only for slice 1.
[MEASURED] The code for that design is absent at this base, and the absence is measurable rather than asserted: the string the note uses for a stale-reference reason appears in no file of this tree except the note itself, and `thoughtmachine/workspace_references.py` exists only in its credential-and-provider form.
[INFERRED] So Contract 10 must be read as a design document: the loader, the workspace reference module and the host port it builds on are real and measured above, while the authoring, revision pinning and per-verb entries it describes are not in the tree.
[MEASURED] The boundary all of this sits inside is `docs/SECURITY_BOUNDARY.md`, whose invariant at lines 9-12 says the boundary is a container envelope and a per-call gate, neither a setting nor a snapshot, with the gate re-evaluated on every tool call from what is on disk.
[MEASURED] That document's header at line 5 dates its last reconciliation to 2026-12-01 against a base older than this snapshot's, so it is quoted here as boundary vocabulary rather than as a statement verified at 31fe43fc.
[MEASURED] The host port is the router table for host access: `docs/host-port.md` opens at line 3 by declaring its status as shipped with one deferral, names `thoughtmachine/host_port.py::host_run` among its exports at lines 3-5, and at lines 6-8 records that module as the only one in its two roots that may import subprocess without a pinned exception.
[MEASURED] The port's own checks are `thoughtmachine/host_port.py::_preflight` (line 1134) and the credential-declaration check `thoughtmachine/host_port.py::_declares_credential` (line 947).
[MEASURED] Container reuse is a hole this window closed: the reuse path is `infra/container_manager.py::_reuse_container` (line 5489) with the once-per-record event `infra/container_manager.py::_emit_container_reused_once` (line 3604), and the name index a reuse lookup needs is kept by `infra/container_manager.py::_ensure_name_index` (line 1405), `infra/container_manager.py::_name_index_register` (line 1436) and `infra/container_manager.py::_name_index_forget` (line 416).
[MEASURED] Two window commits show what was fixed: one makes resource-container reuse check the live envelope, and another adds an explicit deny when container attributes are unreadable on exec, alongside cap_drop and security_opt reuse axes.
[INFERRED] A reuse that must re-check the live envelope is the container-envelope invariant reaching the reuse path: a container altered since creation is no longer the container the envelope described, so reuse must be re-proved rather than assumed.
[MEASURED] The container lifecycle doctrine that would govern more of this is written down internally at `.thoughtmachine/knowledge/project/design_container_lifecycle_and_reclamation.md`, which exists at this base and is not part of the public doc set.
[MEASURED] The permissions vocabulary moved in the same window: several commit subjects name allow, prompt and deny per grant, an unusable stored grant landing on its deny token rather than on the default, and a host_bash badge going amber when the workspace switch vetoes the grant.
[MEASURED] The longer arc documents exist at this base as well - `docs/DESIGN_RESOURCES.md` for the resource model and `docs/CONTROL_PLANE.md` for control - and this section does not restate them.
[MEASURED] The reference mutation surfaces in this window are workspace and UI surfaces rather than agent tools: every reference subject in the window log is a feat(workspace) or feat(ui) commit.
[MEASURED] Vendors is a surface the window log does not name: a case-insensitive search of its 99 subjects for "vendor" returns nothing, while the nearest named tabs are the workspace Providers tab and the workspace Credentials tab.
[MEASURED] Workspace MCP servers do appear twice: one commit makes the workspace MCP Servers tab list configured servers by name and count, and another deletes an orphan MCPServerConnect tool, saying in its subject that this closes a kill-switch gap.
[INFERRED] That pair is the pattern to expect here: a tool with no declared resource path is treated as a security gap to close rather than as dead code to leave.

## 6. The knowledge base as a data source

[PLAN] Adaptation note: this section uses the generation 71 heading "The knowledge base, the evidence gate and the size ratchet" unchanged, because every artefact it names is one that heading was written about.

[MEASURED] The evidence-class seam is code, not convention: `tools/kb_schema.py` holds the classes at line 96 and the tag matcher at line 108, and the matcher is used at lines 363, 377 and 381 of the same module.
[REFUTED] A reader carrying the generation 71 line numbers would cite lines 78-86 and 92-95 of that module for the same definitions; at this base those lines do not point at them, so the seam should be cited by symbol rather than by number.
[MEASURED] Verify mode stamps evidence rather than a date: `tools/knowledge_base.py:1134` documents a verify call taking a domain name and a list of artefact paths, and what the call writes is content-addressed.
[MEASURED] The mechanics are measurable in the same module: `tools/knowledge_base.py:2150` assigns the stamps to the verified_blobs field, `tools/knowledge_base.py:2152` removes the field when there are no stamps, and the comment at `tools/knowledge_base.py:2032` says each entry's git blob sha is rewritten alongside.
[MEASURED] Why a blob sha is the evidence is stated at `tools/kb_schema.py:11`: verified_blobs records the git blob, so a claim is tied to the content that was read rather than to a timestamp.
[MEASURED] The schema side is exported from `tools/kb_schema.py`, with the parser and the field name in the module's export list at lines 54 and 81.
[MEASURED] A real domain file carries the shape: `.thoughtmachine/knowledge/project/KB_SCHEMA_V2.md` declares tier 2 at line 2, a last-verified date at line 5, an ISO-8601 instant at line 6, verified_blobs at line 8 and an expiry at line 9.
[MEASURED] Its own text at line 28 describes verified_blobs as optional content-addressed evidence, and line 170 explains the expiry as about ninety days, with the reason that a spec outliving its own truthfulness is worse than no spec.
[MEASURED] Staleness is gated in CI by `scripts/verify_kb_alive.py`: main is at line 552, the base flag is declared at line 563, and the docstring at lines 68-71 states that the pull-request gate measures growth against the base ref and fails on growth rather than on history.
[MEASURED] The same docstring at lines 85-86 says what the base flag does not excuse - an expired register entry fails whatever the base says - and the script's failure text at lines 573-581 prints that the gate could not measure rather than passing.
[MEASURED] The commits that built that gate are visible in the window subjects: verify mode with a twenty-three-document register, an ISO-8601 staleness bound, register due dates with a no-growth rule, and the base flag failing only on growth.
[MEASURED] The size ceiling machinery is one ratchet and one baseline file: `scripts/kb_audit.py:128` fixes the default baseline path as a sibling of the audit script, and `tools/kb_size_ratchet.py:102` opens the class of exemptions.
[MEASURED] The ceilings are per file: `scripts/kb_size_baseline.json` (171 lines) holds a files map of path to byte ceiling, and the friction ledger's entry is 47342 bytes at `scripts/kb_size_baseline.json:30`.
[MEASURED] The exemption is by class rather than by a number: `tools/kb_size_ratchet.py:19` says a path in the append-only set that is past its ceiling is an advisory because a journal cannot be split or shrunk, and `tools/kb_size_ratchet.py:635` makes that concrete - the size is still measured, the ceiling still recorded, and the overage never enforced.
[MEASURED] Other advisory kinds are named the same way in that module's header at lines 14-18: a ceiling deliberately lowered, a baselined path absent from disk, and an unbaselined path that is free only up to the admission limit.
[MEASURED] The guard that there is one baseline rather than two is `tests/test_kb_baseline_tracked_guard.py`, whose docstring at line 3 calls the JSON file the one size baseline, and the ratchet is exercised separately by `tests/test_kb_size_ratchet.py`, which builds a temporary KB root rather than touching the real ledger.
[MEASURED] The standalone receipt that a document's citations still resolve is `scripts/verify_doc_citations.py` (1215 lines), whose docstring at line 2 says it mechanically verifies every file citation in the given specification or document files, and whose main is at line 1170.
[MEASURED] That script carries a known-red register at line 220 with three rules at lines 225-231: a recorded failure count may only go down, an entry must be deleted the moment its document reaches zero failures, and adding an entry is a debt the pull request is asked to explain.
[INFERRED] Those three rules are what "a receipt that cannot go red is not a receipt" means operationally: a gate no document can fail is a print statement, and the register is how a real gate keeps a written account of what it currently forgives.
[MEASURED] The append-only friction ledger exists at this base and was measured for this snapshot: `.thoughtmachine/knowledge/friction.jsonl` is 67386 bytes in 80 lines, and all 80 lines parse as one JSON object each carrying the keys ts, seat, error_type, description and count.
[MEASURED] Its schema is declared in `tools/kb_schema.py`: the filename constant is at line 984, with a comment that one JSON object per line means a crash mid-write loses one entry rather than the file, and the known error types are listed at lines 989-999.
[MEASURED] That list holds nine types, and the ledger's newest line records an error_type outside it, so the module's contract that an unknown type is stored and reported rather than silently rewritten to other is being exercised at this base.
[MEASURED] The ledger is past its frozen ceiling here - 67386 measured bytes against 47342 recorded - and it is reported rather than enforced, because it sits in the append-only class.
[MEASURED] Its reporting entry point is the audit script's friction option at `scripts/kb_audit.py:1175`, which reports the top friction points recorded by agents in the ledger.
[MEASURED] `docs/KB_POLICY.md` states the tier model at lines 9-13 - public in the docs tree shipped by allowlist, internal in the project KB excluded by the ignore file, and diary in the personal and archive directories - and says at lines 15-18 that working documents are a fourth thing rather than a fourth tier.
[MEASURED] Its single rule is at line 22: the KB is the source and the docs tree is the publication; the flow is one direction, and nothing is published first and reconciled later (lines 29-35).
[MEASURED] Promotion is the only crossing, and the policy defines it at lines 39-40 as an explicit act with a receipt, never a copy-paste and never a symlink.
[MEASURED] The policy's header dates it at line 4 to a generation and base far older than this snapshot's, which fits a slow-moving policy and is why its claims are quoted as policy rather than as a measurement of this base.
[MEASURED] The internal index that maps the KB rather than quoting it is `.thoughtmachine/knowledge/project/KB_MAP.md`, with a legacy index beside it at `.thoughtmachine/knowledge/project/KB_LEGACY_INDEX.md`.
[INFERRED] The anti-rot rules a housekeeper of this KB must obey follow from the mechanisms above, and the first is append-only: the friction ledger's exemption rests on the class being append-only, so a housekeeper appends to it and never rewrites it to shrink it.
[INFERRED] The second is that no tracked file is rewritten in place to make a gate green: promotion is a receipted act, the citation register forbids a document getting redder and requires an entry to be deleted at zero, and a lowered ceiling is a deliberate ratchet-down that the tool records as its own advisory kind.
[INFERRED] The third is one computation per concept: the pattern visible here is one baseline path constant, one schema module that parses the evidence field for both the knowledge tool and the staleness gate, and one tag matcher the checks call rather than re-implement.
[INFERRED] The fourth is that a receipt which cannot go red is not a receipt: citations, size ceilings and register entries all carry numbers that can fail, which is what `docs/SECURITY_BOUNDARY.md` demands of itself when it says a claim without a root is not a claim.
[INFERRED] A housekeeper reading only the baseline file would over-apply it: the file records ceilings for archive and diary material that is frozen by class, so a smaller file is not by itself a reason to record a lower ceiling.
[PLAN] Left open for a later slice rather than guessed here: the ratchet's admission limit and threshold values, the register's current entries and due dates, and how the public document citation gate and the KB staleness gate divide their overlapping work.
[MEASURED] One last measurable caution for whoever writes that slice: the KB's own domain file records verified blobs for three tool files, so a domain file can go stale by content as well as by date, and the mechanism that notices is the one described above rather than a calendar.

## 7. HOW TO JUDGE AND HAND OFF WORK

[PLAN] Adaptation note: this section adapts the generation 71 heading "How to read this document" (its section 0.1, the frozen contract) into the judgment layer a seat needs at this base.

[MEASURED] The one rule is stated at `docs/ARCHITECTURE_SPINE.md:7`: a claim without a cite is a hypothesis, not knowledge, and a refuted belief stays written down because a refutation that is not recorded gets re-invented.
[MEASURED] The same document states the provenance caveat at `docs/ARCHITECTURE_SPINE.md:9`: line numbers drift between trees and commits, so a cite is re-verified before it is relied on and never copied from a different worktree.
[MEASURED] That caveat is itself a case: `docs/ARCHITECTURE_SPINE.md:9` quotes `tools/kb_size_ratchet.py`'s `_is_archived` at `:50-52` in one tree and `:115-117` in another, and in this worktree it is at `tools/kb_size_ratchet.py:162`.
[MEASURED] The rule about inherited citations is written at `.thoughtmachine/knowledge/project/working_agreements.md:605`: every brief that names a mechanism names it from a source its author read, because a citation inherited from another document is a hypothesis until read.
[MEASURED] The checker that makes citations falsifiable is `scripts/verify_doc_citations.py` (1215 lines), whose symbol form exists because a line number is not a root - it moves when a line is inserted above it and says nothing when the code under it is replaced (`scripts/verify_doc_citations.py:82`).
[MEASURED] Its per-citation checks are named at `scripts/verify_doc_citations.py:105`: the file exists, every cited line lies in 1..line_count, and a symbol resolves in the file's AST with any pinned range inside it; nothing is sampled.
[MEASURED] Two conventions keep the parser honest: a path mentioned as NON-EXISTENT is written without backticks (`scripts/verify_doc_citations.py:64`), and a checkout-local gitignored path is a local receipt that is counted and named but is never a pass (`scripts/verify_doc_citations.py:114`).
[MEASURED] Its exit codes are 0 for all-clean, 1 for any failure, 2 on a usage error (`scripts/verify_doc_citations.py:160`), and its whole-tree mode ignores the register that only the changed-doc gate reads (`scripts/verify_doc_citations.py:141`).
[MEASURED] The changed-doc gate is `scripts/verify_doc_citations.py:141`: `docs/CONTRACTS.md` on every run (`scripts/verify_doc_citations.py:268`), plus every `docs/**.md` the pull request touched, judged against the known-red register at `scripts/verify_doc_citations.py:245`.
[MEASURED] That register holds 13 entries at this base (`scripts/verify_doc_citations.py:246`), every one of them due 2027-01-10, and the rules are at `scripts/verify_doc_citations.py:225`: the number may only go down, an entry is deleted at zero failures, and every entry expires.
[MEASURED] The gate is wired into CI at `.github/workflows/contract-gate.yml:119`, which runs it in PR-diff mode, and its own mutation guard test is listed at `.github/workflows/contract-gate.yml:84`.
[MEASURED] Running the checker over this snapshot before this slice: 280 citations, 0 failures, RESULT OK; `docs/ARCHITECTURE_SPINE.md` 190 citations clean; `docs/ONBOARDING.md` 18 citations with 1 missing (`docs/ONBOARDING.md:144`, docs/audit-process-mode-observability.md); `docs/KB_POLICY.md` 20 citations with 2 missing (`docs/KB_POLICY.md:61`, `docs/KB_POLICY.md:79`).
[INFERRED] Those three missing names are stale KB file names, not broken prose: the checker's contract is worktree-relative, so a document naming an internal KB file by basename reads as missing in a tracked-only tree.
[MEASURED] The judgment layer about who may do what is at `docs/ONBOARDING.md:105`, with the measured session grants at `docs/ONBOARDING.md:107` - filesystem write, git write, container true, and network, host_bash, mcp, ci, credential and visual banned.
[MEASURED] The test of a banned grant is written at `docs/ONBOARDING.md:100` (D4): probe the capability rather than assume it, and when a grant is banned say so and stop rather than substituting a workaround that merely looks like progress.
[MEASURED] The corollary is at `docs/ONBOARDING.md:122`: when a measurement cannot be run, name which measurement and why it needs the engineer - never approximate it and never present an inference as a result.
[MEASURED] The verification doctrine is five lines at `docs/ONBOARDING.md:126` to `docs/ONBOARDING.md:130`: name the layer before trusting a number, measure at the moment you depend on it, use two instruments, re-execute the original failing case, and run `git status` after any worker turn that ran a shell.
[MEASURED] The snapshot warning is explicit at `docs/ONBOARDING.md:127`: a ledger, a handoff, a summary and a cached permission are all snapshots, which is why this whole document is dated and cites lines rather than asserting truth.
[MEASURED] Two lessons that cost real time are recorded at `docs/ONBOARDING.md:90`: a green on the wrong tree is not a pass, and a merge is verified by ancestry rather than by the tool's own printed word.
[MEASURED] The reporting standard is at `docs/ONBOARDING.md:103`: a skip is never a pass, a measurement without a root is a rumour, and "fixed" is unverified until the original failing case is re-executed through the channel that failed.
[MEASURED] A tension worth recording rather than smoothing: `docs/ONBOARDING.md:91` says a merge is verified by ancestry, while `.thoughtmachine/knowledge/personal/task_tracker.md:66` says squash-merge makes ancestry checks meaningless and blob equality is the correct instrument.
[INFERRED] The resolution available from the repository is that ancestry answers only where history is preserved, and the blob-sha evidence designed at `tools/kb_schema.py:11` is the instrument that survives a squash.
[MEASURED] The audit reading rule is named at `.thoughtmachine/knowledge/project/operator_observations.md:548`: trust positives and verify negatives, because a check that reports nothing is also a check that may not have run.
[MEASURED] Three stop rules from `.thoughtmachine/knowledge/project/MANDATORY_STOP.md` bear on judging a hand-off: never add a tool that forwards to another tool class (`:34`), never `--no-verify` and never move the host hook (`:48`), and a "dormant" default is a claim about one shell rather than about the machine (`:53`).
[INFERRED] A hand-off that expects to be believed owes four things: the claim, the cite or measurement that roots it, the tag saying which kind of claim it is, and the list of what the author could not measure here.
[INFERRED] The cheapest judgment in this repository is arithmetic on a file: a size, a line count, a citation that resolves, a register count - all of those can be re-run, while a claim about intent cannot be re-run and therefore has to carry its own date and its own source.
[PLAN] A seat's first hour should therefore be: read the router at `docs/ARCHITECTURE_SPINE.md:17`, read the three contract documents, re-run the citation checker on any document it intends to quote, and only then start reading design docs.

## 8. THE WORKING PROTOCOL AND OPERATOR PREFERENCES AT THIS BASE

[PLAN] Adaptation note: this section adapts the generation 71 heading "User context: what the operator has told us" into the written protocol and the operator preferences recordable at this base.

[MEASURED] The operator's role is stated at `docs/ONBOARDING.md:95`: he is the gate, he merges, pushes, restarts and rules, and his scarcest resource is his own attention.
[MEASURED] Preferences D1 to D5 are at `docs/ONBOARDING.md:97` to `docs/ONBOARDING.md:101`: write to disk and hand over a path, no heredocs, GitHub as an interface rather than a form to fill in, probe the capability and stop when a grant is banned, and one authored text reused verbatim for commit message and pull request body.
[MEASURED] He rules on semantics: that row sits at `docs/ONBOARDING.md:120`, among the rows that assign authoring work to the agent and push, merge, host commands, restarts and permission changes to him.
[MEASURED] The PR-opening protocol for an agent seat is recorded at `.thoughtmachine/knowledge/personal/lessons_learned.md:624`: the body is written to a file under `.thoughtmachine/tmp/` and the agent then hands the operator the exact `git push -u origin <branch>` and `gh pr create --base dev --head <branch> --title ... --body-file ...` commands, because an in-session push from the primary checkout refuses.
[MEASURED] The heredoc rule is written twice: `.thoughtmachine/knowledge/project/working_agreements.md:609` records five terminal-paste corruptions, and `.thoughtmachine/knowledge/project/working_agreements.md:611` states the rule - a heredoc is a block on its own of ten lines or fewer, and longer text is written to disk, verified by line count and head/tail, then used by path.
[MEASURED] The same finding is older and personal as well: `.thoughtmachine/knowledge/personal/lessons_learned.md:451` says long or repetitive text is a file on disk, never a heredoc and never a ninety-line chat payload.
[MEASURED] The operator's rulings on the KB are recorded as rulings and not as preferences in `docs/KB_POLICY.md`: the generation 47 ruling at `docs/KB_POLICY.md:98` drops `git rm --cached`, defers the public/private split, forbids adding more tracked blobs and forbids citing the tracked set as evidence of intent.
[MEASURED] The generation 49 carve-out at `docs/KB_POLICY.md:120` keeps seven named files tracked by intent so a seat can be onboarded from a clone, which is why `docs/KB_POLICY.md:133` and its neighbours exist at all.
[MEASURED] One operator preference is deferred rather than dropped: `docs/DESIGN_KNOWLEDGE_BASE.md:354` records that lowering the oversized ceilings is deferred, on an operator ruling, until after the Mac campaign.
[MEASURED] The two documents that carry the longest operator-facing history are `.thoughtmachine/knowledge/project/operator_observations.md` (1099 lines here, its headings dated by generation from Gen 43 onward) and the working agreements file, neither of which this snapshot has read in full.
[MEASURED] `docs/DESIGN_KNOWLEDGE_BASE.md:352` records the operator-observations ceiling as 156114 bytes; at this base the file measures 67971 bytes and the baseline in `scripts/kb_size_baseline.json` pins it at 67971, so that number is a stale quotation rather than a live fact.
[MEASURED] What is NOT banned and does the work: the session carries filesystem write, git write and container true (`docs/ONBOARDING.md:107`), so measurement happens in a worker and the writing happens in the seat.
[MEASURED] The two shell and publish gates are independent layers: `.thoughtmachine/knowledge/project/MACHINERY_NOTES.md:17` states that a `host_bash` grant denied by the session stops a worker from running any shell command, separately from the publish gate.
[INFERRED] The protocol that follows from those facts is one pass, not a loop: probe the capability, measure in the channel that owns the fact, write the artifact to disk, then hand the operator a path plus the exact commands - a report that asks him to retype anything has spent the resource the rules exist to protect.
[INFERRED] A preference is not a measurement: the rulings in the policy file carry dates and generations, which is why they are quoted here as rulings and why their dates are printed rather than summarized away.
[PLAN] Whoever writes the next slice should read `.thoughtmachine/knowledge/project/operator_observations.md` and `.thoughtmachine/knowledge/personal/lessons_learned.md` through, rather than trusting this summary of them.

## 9. OPEN WORK, ADVISORIES AND KNOWN UNKNOWNS AT THE BASE

[PLAN] Adaptation note: this section adapts the generation 71 heading "Roadmap, residuals and known holes" into the advisories and unknowns this snapshot measured at the base.

[MEASURED] The size ratchet at this base: `scripts/kb_size_baseline.json` holds 163 ceilings, `scripts/kb_size_baseline.json:30` being the friction ledger's 47342 bytes, and 71 measured in-scope files exist under `.thoughtmachine/knowledge` in this worktree.
[MEASURED] 92 of the 163 ceilings have no file here, which the ratchet itself predicts: `tools/kb_size_ratchet.py:620` collapses the whole baselined-but-absent class into one advisory row because the baseline is tracked and the documents it names are not.
[MEASURED] No measured file is unbaselined at this base, and exactly 2 of the 71 are past their ceiling: `.thoughtmachine/knowledge/friction.jsonl` at 67386 bytes against 47342, and `.thoughtmachine/knowledge/project/PRIORITIES.md` at 144151 bytes against 141690.
[MEASURED] Neither is a finding: the ledger is in the append-only class reported and never enforced (`tools/kb_size_ratchet.py:635`), and `.thoughtmachine/knowledge/project/PRIORITIES.md` sits inside its declared overage of 144173 bytes (`tools/kb_size_ratchet.py:93`) with 22 bytes of headroom.
[MEASURED] The three policy constants behind that state are `KB_MAX_NEW_FILE_BYTES` at 16384 (`tools/kb_size_ratchet.py:71`), the append-only set holding `friction.jsonl` (`tools/kb_size_ratchet.py:102`), and the overage deadline 2027-03-31 (`tools/kb_size_ratchet.py:107`), justified by the line that a debt with no deadline is a baseline with extra steps.
[MEASURED] The ratchet has exactly two finding kinds - a baselined file that grew and an unbaselined file born above the admission limit - and six advisory kinds, listed at `tools/kb_size_ratchet.py:9`.
[MEASURED] The other register is the staleness register: `scripts/verify_kb_alive.py:177` holds 12 entries, all due 2027-01-10, seeded from one real run on 2026-12-22, shrink-only, with a 14-day grace for newly seeded debt (`scripts/verify_kb_alive.py:194`).
[MEASURED] Both registers share one due date - 2027-01-10 in `scripts/verify_doc_citations.py:246` and in `scripts/verify_kb_alive.py:178` - so 13 citation debts and 12 staleness debts come due on the same day.
[INFERRED] That single date is the biggest open item at this base: the two registers are the repository's own list of what it currently forgives, and neither can be renewed silently.
[MEASURED] A hole measured while writing this snapshot: the ratchet's own tests are named in section 6 but do not appear in the contract-gate list at `.github/workflows/contract-gate.yml:75`, and no workflow, shell script or configuration file in this tree invokes `tools/kb_size_ratchet.py` or `scripts/kb_audit.py`.
[MEASURED] The only KB gate wired into CI here is the citation checker at `.github/workflows/contract-gate.yml:119`; the contract gate itself enumerates its test files explicitly from `.github/workflows/contract-gate.yml:70`.
[INFERRED] So the KB advisory state at this base is a report that nothing in this repository's CI reads, while the citation state is a gate that can fail a pull request - the asymmetry is measured, not argued.
[MEASURED] The known hole about ceilings for absent files is documented at `docs/DESIGN_KNOWLEDGE_BASE.md:342`: `KB_MAP.md` names homes that do not exist and the baseline pins ceilings for files nobody has, which that document lists at `docs/DESIGN_KNOWLEDGE_BASE.md:344` as current_map.md 7771, machine_model.md 9089 and d1_permission_lifecycle_recon.md 5574.
[MEASURED] All three are absent from this worktree and all three ceilings are as stated, so that paragraph reproduces; `docs/DESIGN_KNOWLEDGE_BASE.md:362` says to delete the section once a check goes red on a name with no file, and this base still has no such check.
[MEASURED] `docs/DESIGN_KNOWLEDGE_BASE.md:350` states that `.gitignore` holds 125 `!docs/...` negation lines; measured at this base the file has 837 lines and 143 such negations.
[MEASURED] The onboarding documents at this base are four, sized measured: `docs/onboarding/GEN70_MASTER_ONBOARDING.md` 102637 bytes, `docs/onboarding/GEN71_MASTER_ONBOARDING.md` 110240, `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` 98375, and this snapshot 60935 before this slice.
[MEASURED] Two of them are registered red at this base: `docs/onboarding/GEN71_MASTER_ONBOARDING.md` at 2 failures and `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` at 51 (`scripts/verify_doc_citations.py:252` and `scripts/verify_doc_citations.py:262`).
[MEASURED] The known-UNKNOWN document set named for this snapshot all exists here: `.thoughtmachine/knowledge/personal/bugs_and_fixes.md` 368 lines, `.thoughtmachine/knowledge/personal/task_tracker.md` 388 lines, `.thoughtmachine/knowledge/project/HANDOFF.md` 155 lines, `mac_hardening_campaign.md` 377 lines and the three superseded permission designs.
[UNVERIFIED] PR 896 and PR 900 are still unverified at this base: no window log entry and no document here carries either number or subject, so this snapshot reports their state as unknown rather than closed.
[UNVERIFIED] Whether the 92 absent ceilings are absent only because the KB is gitignored is unmeasured here: this snapshot never read git's tracked set, and the ratchet's own comment says a worktree measures that class absent every time.
[PLAN] The next generation should re-measure the two registers, the two over-ceiling files and the absent class first, since all four are one command away and all four have dates on them.

## 10. CORRECTIONS APPENDIX AND WHAT THE NEXT GENERATION MUST RE-MEASURE

[PLAN] Adaptation note: this section adapts the generation 71 heading "Corrections appendix" into the corrections this snapshot recorded plus the re-measurement list it hands forward.

[MEASURED] Correction 1, line drift: `docs/ARCHITECTURE_SPINE.md:9` quotes `_is_archived` at `:50-52` and `:115-117`; in this worktree `tools/kb_size_ratchet.py:162` defines it in a 1006-line module, and it is `tools/kb_size_ratchet.py:170`'s neighbour, the scope predicate, that the rest of the tooling depends on.
[MEASURED] Correction 2, a number that does not reproduce: `docs/DESIGN_KNOWLEDGE_BASE.md:350` says 125 `!docs/...` negations; this base measures 143 in a 837-line file.
[REFUTED] Correction 3: the claim at `docs/DESIGN_KNOWLEDGE_BASE.md:352` that `.thoughtmachine/knowledge/project/operator_observations.md` is pinned at 156114 bytes is refuted by measurement here - the file is 67971 bytes and `scripts/kb_size_baseline.json` pins it at 67971.
[REFUTED] Correction 4: the general form of the ancestry lesson at `docs/ONBOARDING.md:91` does not survive a squash merge, on the repository's own evidence at `.thoughtmachine/knowledge/personal/task_tracker.md:66` and in the blob-sha design at `tools/kb_schema.py:11`.
[MEASURED] Correction 5: `docs/ARCHITECTURE_SPINE.md:31` advertises a 100 kB onboarding document; at this base `docs/onboarding/NEW_ENGINEER_HANDBOOK.md` measures 98375 bytes and is the reddest onboarding document in the register at 51 failures (`scripts/verify_doc_citations.py:262`).
[MEASURED] Correction 6: the register that section 6 of this snapshot places at line 220 of `scripts/verify_doc_citations.py` is the rules comment block there; the map itself opens at `scripts/verify_doc_citations.py:245`, and both readings describe the same register.
[MEASURED] A correction of a different kind: this snapshot's own citation check ran clean at 280 citations before this slice, and the three documents it quotes most carry 3 unresolvable names between them (`docs/ONBOARDING.md:144`, `docs/KB_POLICY.md:61`, `docs/KB_POLICY.md:79`).
[INFERRED] What the next generation must re-measure, in the order the dates force: the 13 citation debts and 12 staleness debts due 2027-01-10, the declared overage on `.thoughtmachine/knowledge/project/PRIORITIES.md` due 2027-03-31, and the friction ledger's growth against a ceiling that is reported rather than enforced.
[INFERRED] Second on that list is every line number this document cites: the repository's own provenance rule says they drift, and this slice found one already drifted inside the document that states the rule.
[INFERRED] Third is the CI wiring: whether the ratchet and the audit entered the contract-gate list, since at this base neither is invoked by any workflow, shell script or configuration file in the tree.
[PLAN] Fourth is the method rather than the fact: re-run `scripts/verify_doc_citations.py` with an explicit document argument over every document cited here, re-read the two registers, and re-measure the two over-ceiling files - a cite copied from this snapshot into the next is a hypothesis until read.
[PLAN] The last rule this document hands forward is the one it was built under: where a claim could be measured it was measured and tagged, where it could not the tag says so and says which measurement is missing, and no number in it was inherited from another worktree.

### 10.1 The merged window in one table

[MEASURED] The window 2860dad4..dev as the log shows it is 99 commits, one per row below in log order, 8-hex shas dated 2026-12-19 to 2026-12-28.
[MEASURED] The log is git-excluded scratch in the main checkout (window_2860dad4_dev.log, 494 lines, absent from this worktree, so it is named here without backticks); its tail is a diffstat of 393 files changed, 50255 insertions(+), 7439 deletions(-).

| sha | date | subject |
| --- | --- | --- |
| 2a84cf83 | 2026-12-28 | kb_schema: content-addressed verified_blobs (blob shas survive a squash merge) (#905) |
| fd327e64 | 2026-12-27 | kb gate: fail only on growth versus base (verify_kb_alive.py --base REF) (#904) |
| 576abc06 | 2026-12-27 | kb gates: register entries get a due date; no-growth rule for unregistered red docs (#903) |
| 4d8e5bcd | 2026-12-27 | fix(kb): the staleness bound accepts a full ISO-8601 instant (last_verified_at) (#902) |
| b5178c15 | 2026-12-27 | docs(kb): re-verify two stale shared KB docs (last_verified 2026-12-26 -> 2026-12-27) (#901) |
| 886a7113 | 2026-12-27 | chore(kb): re-verify scope_and_import_model, retire the self-description reconciliation record (#895) |
| e63a8a9a | 2026-12-27 | feat(workspace): restore workspace Providers tab and wire credential/provider reference add+remove (#891) |
| db22df48 | 2026-12-26 | chore(kb): split lessons_learned.md under the size ratchet, fold one friction entry (#892) |
| c2632dbf | 2026-12-26 | fix(worker): a STOP-interrupted wait says so at its own layer, and the combination is pinned (#890) |
| 9adff3ba | 2026-12-26 | feat(ui): the workspace MCP Servers tab lists configured servers by name and count (#889) |
| cdf02a62 | 2026-12-26 | feat(ui): rename a workspace from the workspace detail header (#887) |
| d6eb99aa | 2026-12-26 | chore(kb): track personal/task_tracker.md and record the KB-gate authority ruling (#888) |
| 822321bc | 2026-12-26 | fix(resource): R3 slice 3 - explicit attrs_unreadable deny on exec, cap_drop/security_opt reuse axes (#881) |
| 103aa781 | 2026-12-26 | fix(worker): a session STOP winds down that session's live workers (#880) |
| b6e2e4cd | 2026-12-26 | fix(ui): show the images a worker's tool returned (#876) |
| dec392b6 | 2026-12-26 | kb: re-verify batch 1 — product_decisions, o3 design, container lifecycle design (#875) |
| ec51d9cf | 2026-12-26 | feat(ui): resource cards declare the credentials they need (#877) |
| 3ec5ef19 | 2026-12-26 | feat(ui): the doctor panel states the API's auth posture (#879) |
| 5db139a1 | 2026-12-26 | feat(ui): the workspace Credentials tab lists real credential references (#885) |
| ed3fd2a3 | 2026-12-26 | chore(kb): fold the friction journal and record the day-granular staleness boundary (#884) |
| b1d61027 | 2026-12-26 | kb: re-verify batch 2 — operator dashboard, brief design, contract↔KB link (#878) |
| 96ce27a8 | 2026-12-26 | kb: re-verify KB_SCHEMA_V2 against the evidence gate and the current kb_audit (#883) |
| 3b4b2c0f | 2026-12-26 | feat(ui): credentials panel declares its use and rotates in place (#874) |
| 80bccc1d | 2026-12-26 | chore(gate): run tests/test_solver_needs_credentials.py in the contract gate (#873) |
| bccd8112 | 2026-12-26 | chore(doc-gate): register the five pre-existing red documents in LEGACY_RED_DOCS (#871) |
| 500985a1 | 2026-12-26 | fix(frontend): credential rows come from the served bare-array shape (#870) |
| e617f2ba | 2026-12-26 | kb: fold the uncommitted lessons entry, repair its mangled heading, raise the ceiling (#869) |
| f9835bda | 2026-12-25 | fix(frontend): credential rows come from the served bare-array shape (#868) |
| 9192474e | 2026-12-25 | fix(mcp): delete the orphan MCPServerConnect tool (closes the kill-switch GAP) (#867) |
| ba30d8b3 | 2026-12-25 | fix(resource): R3 slice 2 - mount/fs-mode/env-key drift axes and fail-closed attrs_unreadable (#866) |
| 760f1417 | 2026-12-25 | kb: legacy document index restores reachability of the 71 untiered documents (#865) |
| 05cf6ae2 | 2026-12-25 | feat(ui): a setup doctor panel reports install health (#864) |
| adfe329b | 2026-12-25 | fix(resource): re-apply R1 slice 2 - needs.credentials boundary (#858) |
| 0ae0a6b2 | 2026-12-25 | fix(worker): worker-panel tool_result events keep image attachment ids (#862) |
| 5014ccf0 | 2026-12-25 | kb: preserve the leaked Surface D lessons entry, raise its ceiling, note the 3.15 plan (#863) |
| 6929f42d | 2026-12-25 | feat(ui): a setup doctor panel reports install health (#861) |
| 7d8575b2 | 2026-12-25 | kb: commit the DockerCodeRunner working_dir lesson and raise its size ceiling (#860) |
| 24e4ff7b | 2026-12-25 | kb: S3 batch 3 - contract link design: symbol cites, re-stamp (#857) |
| 7cc2da65 | 2026-12-25 | feat(setup): report a per-check advisory flag in /api/setup/status (#842) (#859) |
| 7fc915d4 | 2026-12-25 | docs(contracts): Contract 9 (credential boundary, PARTIAL) + Contract 10 (user resources, GAP) (#854) |
| 51cd21ae | 2026-12-25 | kb: S3 batch 2 - re-verify brief_design_2026-12-17.md (byte-neutral re-stamp) (#856) |
| 88ebcdb5 | 2026-12-25 | kb: S3 batch 1 - retire line-number cites, repair 4 stale KB docs (#853) |
| 20f31551 | 2026-12-25 | feat(ui): a tool result renders its attached images (#855) |
| b7aafd0d | 2026-12-25 | fix(credentials): close the three credential-contract holes (gate, env, name shape) (#852) |
| f181fa67 | 2026-12-25 | feat(vision): ViewImageTool reads one workspace image and attaches it to the turn (#849) |
| 4e7de274 | 2026-12-25 | kb: tier the 6 untiered docs and raise their size ceilings (#851) |
| 18a6d669 | 2026-12-25 | fix(worker): spawn filter keeps a params-dependent tool if any call shape is grantable (#848) |
| 504c5cc3 | 2026-12-25 | fix(ui): a served permission label wins over the curated row table (#847) |
| bc1cc986 | 2026-12-25 | fix(git): pin worktree_add to the feature-branch write entry (#846) |
| 08de4f74 | 2026-12-25 | kb: link the 20 tracked orphans from ORIENTATION section 4 (#845) |
| c0040405 | 2026-12-25 | ci: macOS informational on PRs, nightly on dev, label-gated (run-macos) (#844) |
| 5740fb56 | 2026-12-24 | chore(kb): fold agent1 friction line + track the task_tracker split archive (#843) |
| e22b5143 | 2026-12-24 | feat(api): resource-catalog carries placement + needs, permission-vocab carries the resource label (#837) |
| b822b953 | 2026-12-24 | fix(credentials): one name shape for creator and consumer (#840) |
| c6d5ec54 | 2026-12-24 | feat(resource): R1 slice 1 - one definition per resource, security views generated (#839) |
| 5f756c0c | 2026-12-24 | chore(kb): land stashed lessons_learned append; ratchet four ceilings (#838) |
| 4626742d | 2026-12-24 | chore(launchers): installer log into logs/, check_tm.bat as doctor shim, PACKAGING.md rebuilt (#835) |
| e6b5e953 | 2026-12-24 | fix(resource): R3 slice 1 - resource container reuse checks the live envelope (#834) |
| ad52f575 | 2026-12-24 | fix(setup): an advisory setup check never fails the install (#836) |
| 4656c014 | 2026-12-24 | fix: P0 - git_write gate per-operation + ContainerStartTool refuses resource-class starts (#833) |
| c8abc407 | 2026-12-24 | fix(ui): a permission chip never stringifies an object into data-value (#832) |
| 79d30487 | 2026-12-24 | kb gates: exclude _archive_<date>.md siblings; .thoughtmachine/pr/ is a local receipt (#831) |
| c1e95139 | 2026-12-24 | Windows first-run P0: prod-default launchers, WinError 193, clean stop, home resolver, Docker optional, setup status (#829) |
| 5f96872a | 2026-12-24 | docs(kb): recover the lessons + friction lines stranded in stash@{0} (#830) |
| baf43841 | 2026-12-23 | feat(kb): KB-alive gate — mode=verify, verify_kb_alive.py, CI step, 23-doc register (#828) |
| 65854274 | 2026-12-23 | docs(kb): record the measured Windows first-run failures; bump the lessons ceiling (#827) |
| 5529aec1 | 2026-12-23 | Permission vocabulary: the UI row set is served, not remembered (#826) |
| fafa29b4 | 2026-12-23 | feat(security): entry-policy N+1 — named vocab entries with per-entry policy (#822) |
| f9c3e913 | 2026-12-22 | chore(doc-citations): name checkout-local receipt citations in a non-failing bucket (#825) |
| 651a089f | 2026-12-22 | docs/kb: track the three permission design pages and lift the entry-policy doc out of tmp (#823) |
| 4dd93169 | 2026-12-21 | docs: design note for the KB size-baseline corpus split and the existence receipt (#824) |
| 38f78e9a | 2026-12-21 | docs/kb: mark permission-model docs superseded by the 2026-12-20 named-vocab entry-policy ruling (#821) |
| f7e44ceb | 2026-12-20 | security: binary workspace ceiling (S3) — allowed / denied per resource, no level caps (#820) |
| 0cfe669d | 2026-12-20 | security: policy axis in storage and gate (S2) — allow / prompt / deny per grant (#819) |
| 00f1fd20 | 2026-12-20 | security: per-grain permission level ordering (S1) (#818) |
| e557a3c6 | 2026-12-20 | feat(ui): the host_bash badge goes amber when the workspace switch vetoes the grant (#814) |
| 016bcfb3 | 2026-12-20 | docs: green the doc citation gate on dev (spine + w11), drop the paid spine debt (#817) |
| aa19baaa | 2026-12-20 | chore(kb): two Agent 2 lessons + one Agent 1 friction line (#816) |
| 9858d07e | 2026-12-20 | feat(ci): gate the doc citation checker on every doc a PR touches (+ leading-dot citation fix) (#815) |
| e12f893e | 2026-12-20 | fix(workers): the WLM query wait observes the turn's STOP (#813) |
| db8fd474 | 2026-12-20 | docs: doc-truth pass #2 — re-measure the living resource pages + re-anchor host_port.py (#812) |
| ba6d4ae6 | 2026-12-19 | test(ui): the browser back/forward test waits on the assertion, not on 30 ms (#811) |
| c0ec9cda | 2026-12-19 | docs: re-measure the living plan pages against dev 6b33ebbd (#810) |
| 287c011e | 2026-12-19 | fix(workers): the join-budget wait observes the turn's STOP (#809) |
| 06f94488 | 2026-12-19 | feat(ui): session resource rows — a list-only surface for GET /api/session/{id}/resources (#808) |
| 6d5c4c98 | 2026-12-19 | fix(security): the legacy ask prompt refuses instead of degrading to allow (#807) |
| 35f43aee | 2026-12-19 | chore(kb): lessons sweep append; drop orphan H2; bless ceiling (#806) |
| 6b33ebbd | 2026-12-19 | fix(security): the approval-prompt waits observe the turn's STOP (#805) |
| 9fca02cd | 2026-12-19 | fix(security): an unusable stored grant lands on its deny token, never on the default (#804) |
| 5ffe81d3 | 2026-12-19 | fix(host_port): an unread pipe no longer blocks a chatty async child (#803) |
| d6d5f72f | 2026-12-19 | fix(signals): the STOP reason is consistent across join, sleep and the container mirrors (#802) |
| 0fcbfefb | 2026-12-19 | fix(workers): the process-mode reply wait observes the bound STOP (#801) |
| 1a184680 | 2026-12-19 | fix(workers): a STOP is observed by the waits that mirror the interrupt predicate (#800) |
| 74e1f657 | 2026-12-19 | test(onboarding): a fetch timeout is an 'unresolvable' answer, not a crash (#799) |
| 5c10ea05 | 2026-12-19 | docs(onboarding): add the GEN71 frozen onboarding snapshot (#798) |
| 74cb2ad6 | 2026-12-19 | test(onboarding): a fetch timeout is an 'unresolvable' answer, not a crash (#797) |
| 7eac899c | 2026-12-19 | feat(workspace): import surface for credential and provider references (pointers, not grants) (#796) |
| 6b4c8a2a | 2026-12-19 | feat(workspace): label rename route (label only) + overview stats (files, containers, sessions->workers, kb) (#794) |
| 51e67b15 | 2026-12-19 | feat(workers): a worker definition can name its own provider (#795) |

### 10.2 How to re-check this snapshot mechanically

[MEASURED] The mechanical half of this snapshot re-runs from the worktree root with python3.12 and no network, no git history and no container, and the repository's own citation gate is the command that does most of it:
```
python3.12 scripts/verify_doc_citations.py --doc docs/onboarding/MASTER_ONBOARDING_2026-12-28.md
```
[MEASURED] Run on this finished file that gate reports 409 citations, 0 files missing, 0 lines out of bounds and RESULT OK; the same file before this slice reported 411 citations, 7 files missing and RESULT FAIL, and the whole difference is the slice itself - 3 spans rewritten to their full knowledge-base path and still citations, 4 de-backticked because the name resolves nowhere in this worktree and so no longer citations, and the 2 citations this subsection adds.
[MEASURED] Every backticked span here that looks like a path was also re-tested directly and fence-aware against this worktree: 425 spans in all, 348 of them path-shaped, 0 absent, and 183 written line numbers or ranges held against the line count of the file they name with 0 out of bounds.
[MEASURED] The other tool named here, `tools/kb_schema.py`, is a library rather than a command: it fixes what a knowledge-base document's verification evidence is (`tools/kb_schema.py:11` on why a blob sha survives a squash merge and a commit sha does not), so a re-check of section 6 reads that module's rules rather than this summary of them.
[PLAN] Any later edit to this file re-runs both checks and treats a nonzero failure count as a blocker, because the gate's failure list names the document line and the path it could not resolve.
[PLAN] The gate judges citations only: it cannot judge a number, a date or a count, which is why every claim above carries its own tag and its own re-measurement instruction instead of inheriting this snapshot's measurement.
