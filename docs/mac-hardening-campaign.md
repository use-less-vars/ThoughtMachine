# macOS hardening campaign — 2026-12-12

Base commit: `e587774b` (`docs/mac-hardening-campaign`, = `dev` after #667).
Status: **planning** — nothing in this document is implemented yet.

Why now: a non-developer partner on an Apple Silicon Mac arrives within days. The
architecture is sound and most of the platform work already exists — `install.sh` has a
Darwin branch, a macOS CI job runs and pins the substrate gap, and the backend already
knows how to boot without Docker. But that user cannot get from clone to a working UI
without hand-holding, and the shortest failure path is a hard `exit 1` whose message names
no remedy. This is a finishing job, not a greenfield port.

## Evidence classes

Every claim below carries one of three tags.

| tag | meaning |
|---|---|
| `[MEASURED]` | the cited line was re-opened in this survey; the wording and the line number are both current at `e587774b` |
| `[TOLD]` | supplied by the operator (a click path, an observed run) and not independently re-measured here |
| `[NOT MEASURED]` | plausible or expected, but nobody has established it; see §7 |

Line numbers are file:line at `e587774b`. Where this document says "the launcher", it means
`start_thoughtmachine.sh` (845 lines). Where it says "the installer", `install.sh` (377 lines).

## 1. Acceptance criteria

What "the partner is unblocked" means, and how each claim is settled.

| # | claim | how it is proven | class |
|---|---|---|---|
| 1 | fresh clone + `./install.sh` exits 0 | `echo $?` after a clean clone | `[NOT MEASURED]` |
| 2 | `./start_thoughtmachine.sh` stays up and prints a URL | process alive after 30 s; launcher prints `Open: http://localhost:8000` (launcher:759) | `[MEASURED]` for the print, `[NOT MEASURED]` for the run |
| 3 | backend answers and serves the built UI | `curl -sf http://127.0.0.1:8000/api/health` is 200 (route exists, server.py:4889) and `curl -sI http://127.0.0.1:8000/` is 200 `text/html` — not the build-error page | `[MEASURED]` for the route, `[NOT MEASURED]` for the end-to-end result |
| 4 | a provider is added entirely in the UI (base URL, model name, key) with no JSON editing | click path in the web UI | `[NOT MEASURED]` — frontend lane, no claim made here |
| 5 | an agent tool call succeeds (a host command returns its output) | run one `host_bash` call from the UI | `[NOT MEASURED]` |
| 6 | `git commit` through the tool succeeds in a workspace that has only the seeded blank `git_identity` — or this document states the required one-line config | attempt a commit in a fresh workspace; today this is refused (git_write_tool.py:1187-1197) | `[MEASURED]` that it is refused; decision D1 |
| 7 | a container starts through the app | `docker run` via the app, provenance and state visible | `[NOT MEASURED]` — depends on Docker Desktop |

Criteria 1-3 are the honest definition of "clone to a working UI". 4-7 are the rest of the
product and are listed so that a green 1-3 is not mistaken for a working system.

## 2. What already works (do not rebuild)

| area | what exists | evidence |
|---|---|---|
| installer Darwin branch | `uname -s` detection, `Darwin) IS_DARWIN=1`, Windows pointer, unsupported-OS exit | install.sh:104-117 `[MEASURED]` |
| Docker Desktop CLI on `PATH` | adds `$HOME/.docker/bin` and `/Applications/Docker.app/Contents/Resources/bin` | install.sh:119-131 `[MEASURED]` |
| architecture gate | Linux-only; macOS accepted as-is, Apple Silicon arm64 included | install.sh:133-145 `[MEASURED]` |
| Docker Desktop hint | names the mac install URL instead of an `apt-get` package | install.sh:182-188 `[MEASURED]` |
| daemon start-up | `open -a Docker`, then polls `doctor --check-docker` 30 times at 2 s intervals | install.sh:227-235 `[MEASURED]` |
| docker group step | skipped on Darwin, with the reason printed | install.sh:280-283 `[MEASURED]` |
| launcher tool gate | prints its Darwin skip marker before failing the Linux-only set | launcher:454-466 `[MEASURED]` |
| port probing | `ss` first, `lsof` fallback for hosts without iproute2 | doctor_checks.py:145-178 `[MEASURED]` |
| platform matrix | macOS column documented, `Open http://127.0.0.1:8000`, dev mode on :5173 | README.md:26-53 `[MEASURED]` |
| install guide | macOS/`install.sh`/launcher row marked Supported; Node "not vendored"; Docker "launcher boots degraded" | docs/installation_guide.md:9-30 `[MEASURED]` |
| named uid gap | macOS Docker Desktop `--user uid:gid` bind-mount ownership stated UNVERIFIED | docs/CAPABILITIES.md:216-221 `[MEASURED]` |
| macOS CI | `macos-install-smoke` asserts `/api/health`; the Docker availability probe was removed 2026-12-24 (hosted macOS has no Docker daemon) | docs/testing/ci_process.md:112-139 `[MEASURED]` |
| CI substrate comment | VirtioFS/gRPC-FUSE file-sharing layer named, host-uid non-equivalence stated (probe job removed 2026-12-24) | platform-matrix-macos.yml:302-303 `[MEASURED]` |

A macOS CI job already exists and already names the substrate gap in its own comment. The
campaign is therefore about closing specific gaps, not about establishing macOS support.

## 3. Blockers

Effort is engineering time for one person: S = under a day, M = 1-3 days, L = more than 3.

| id | user-visible symptom | proving file:line | fix | lane | effort |
|---|---|---|---|---|---|
| B1 | Node.js 18+ is a hard prerequisite that nothing in the product installs; missing it aborts the installer with a link to nodejs.org | install.sh:323-336; no `brew` anywhere in install.sh, `install_thoughtmachine.sh`, `start_thoughtmachine.sh` `[MEASURED]` | documented manual prerequisite, or an opt-in `brew`/nvm path behind a flag | backend | S |
| B2 | a user who reaches the launcher without running `install.sh` gets `FAILED: production build failed.` and `exit 1`, with no remedy named | launcher:709-715, :720-736, :737-749 `[MEASURED]` | see below | backend | S-M |
| B3 | Docker remediation text is Linux-only and reachable on macOS (`sg`, `newgrp docker`, `systemctl`, "the docker group") | launcher:511, :514-517, :521, :535; install.sh:247, :255-259 `[MEASURED]` | branch the advice on `IS_DARWIN`; point at Docker Desktop | backend | S |
| B4 | one Darwin `uname` test suppresses the whole required-tools check, and the message calls every miss "Linux-only" even when the missing tool is `node` or `npm` | launcher:454-466; doctor_checks.py:438, :444-449 `[MEASURED]` | skip only `ss` and `sg`, keep the rest fatal | backend | S |
| B5 | a fresh workspace seeds a blank `git_identity`, so the first `git commit` is refused with a message naming two remedies the partner must understand | workspace_capabilities.py:383-385, :480; git_write_tool.py:38-41, :1187-1197 `[MEASURED]` | decision D1 | backend | S |
| B6 | the container death-proof reads procfs only; when it cannot see the process it reports "cannot prove dead" | infra/container_exec_kill.py:120 `[MEASURED]` | keep fail-closed, report the reason the proof was unavailable | backend | M |
| B7 | two freshness authorities disagree: the launcher decides with a hash gate, the server re-decides with mtimes, and the second can rebuild what the first certified | launcher:722-736; scripts/frontend_build_gate.py:215-251; server.py:7056-7080, :7117 `[MEASURED]` | make the server honour the gate stamp, or drop one authority | backend | M |

### B2 — the one that actually stops the partner

The chain is short and every link is a line we read.

1. `web_ui/frontend/dist` is **untracked**. `git ls-tree dev web_ui/frontend/dist` returns
   nothing `[MEASURED]`, and `.gitignore:76` ignores `dist/`, `.gitignore:48` ignores
   `node_modules/`, `.gitignore:485` ignores `web_ui/frontend/.dist-build-stamp`
   `[MEASURED]`. So the premise holds: this is not a stale-bundle problem.
2. A fresh clone therefore has no `dist/`, no `node_modules`, no stamp.
3. `VITE_BIN="$FRONTEND_DIR/node_modules/.bin/vite"` (launcher:709) is not executable, so
   `BUILD_CMD="npm run build"` (launcher:715).
4. The gate is asked anyway (launcher:722). `dist/` is missing, so it answers build
   (scripts/frontend_build_gate.py:215-219), and launcher:728-729 sets `NEED_BUILD=true`.
5. launcher:746-748 runs `npm run build`, which cannot work without `node_modules`, prints
   `FAILED: production build failed.` and `exit 1`.

The scope is narrower than "a fresh clone cannot start", and this matters for the fix:

- `install.sh:342-359` really does run `npm ci` (falling back to `npm install`)
  `[MEASURED]`, and `README.md:38-44` tells the user to run `./install.sh` first and states
  that it installs the Web UI dependencies `[MEASURED]`.
- So a partner who follows the Quick Start never sees B2. It bites the partner who goes
  straight to `./start_thoughtmachine.sh`, and nothing in the launcher discourages that: the
  launcher bootstraps the Python side itself (`doctor --ensure-venv`, launcher:480, which per
  doctor_checks.py:500, :771 creates the venv and pip-installs `requirements.txt`)
  `[MEASURED]`. The frontend is the only prerequisite the launcher neither installs nor names.
- The launcher already has the right words in two other places: the venv failure says
  `Run ./install.sh first` (launcher:483-486) and the dev-mode frontend failure says
  `re-run ./install.sh to install the frontend dependencies` (launcher:816) `[MEASURED]`.
  The production build failure names nothing.

So B2 is a documentation-versus-behaviour gap as much as a code bug: the launcher tolerates
a skipped `install.sh` until the frontend build, then fails opaquely. Fix options:

- (a) install deps from the launcher before building (`npm ci` when `node_modules` is
  absent) — removes the gap, costs network and minutes on first run; this is decision D2.
- (b) keep failing but say `run ./install.sh first`, matching launcher:485 and :816 — the
  smallest honest fix, and it does not change behaviour.
- (c) commit `dist/` — rejected, build artefacts do not belong in the tree.
- (d) degrade to the build-error page instead of exiting. The backend already implements
  this: server.py:7121-7124 logs `Frontend build failed — will show build-error page on /`,
  and server.py:7111-7116 serves an existing `dist/` when deps are absent rather than
  degrading `[MEASURED]`. The launcher's `exit 1` preempts a graceful path that exists.

One measurement worth carrying into D2: `TM_REQUIRE_FRONTEND` (launcher:99-106) is consulted
only in dev mode (launcher:807) `[MEASURED]`. Production has no equivalent escape hatch, so
"degrade instead of exiting" is a new behaviour for that branch, not a re-use.

### B3 — likely one ticket with B2

Both defects are the same shape: a prerequisite is touched, and the follow-up advice assumes
a Linux host.

- launcher:514-517 — `sg` not found, so it prints `Re-login or run: newgrp docker` and
  exits 1; launcher:521 would instead `exec sg docker`. Neither binary exists on macOS.
- launcher:511 — the same `newgrp docker` advice on the persistent-failure path.
- launcher:535 — the `daemon_down` branch says `Start it with: sudo systemctl enable --now docker`;
  macOS has no `systemctl`.
- install.sh:247 — the same `systemctl` advice after the daemon wait times out.
- install.sh:255-259 — `permission_denied` says "the next step adds your user to the 'docker'
  group", but that step is skipped on Darwin at install.sh:282-283, so the installer would
  point at a step that does not run.

Correction to an earlier assumption in this campaign: `install.sh` does **not** fire
`open -a Docker` and move on. Lines 227-235 launch it and then poll `doctor --check-docker`
30 times at 2 s intervals (60 s worst case), and only then fail `[MEASURED]`. The shared
defect is therefore not a missing wait in the installer — it is Linux-only remediation text
in both scripts, plus the fact that the launcher, which starts nothing, never waits at all
(it checks Docker once at launcher:496 and continues). Merging B2 and B3 into one ticket is
reasonable — both are "the next step after a prerequisite assumes the wrong OS" — but the
merge is the operator's call. Making B3's advice platform-aware is a prerequisite for B2's
option (b) being useful, because telling a Mac user to run `./install.sh` leads straight into
B3's text if Docker is also down.

### B6 is a correctness gap, not a UX gap

Fail-closed is the right default: a runtime that cannot prove a process is dead should not
claim it is. The problem is the claim itself — "cannot prove dead" is a statement about a
process the code cannot see, and it is reported without saying why the proof was
unavailable (`DEFAULT_PROC_ROOT = "/proc"`, infra/container_exec_kill.py:120) `[MEASURED]`.
This runs inside the container, which is Linux on every host, so it is not a macOS blocker;
it is on this list because it is the piece that decides whether a stuck worker is reported
honestly.

## 4. The operator's five concerns

| # | concern | verdict | evidence |
|---|---|---|---|
| i | `spawn` start method / unix socket path length | **not a problem, and the premise needs correcting** | no `get_context("spawn")` and no `set_start_method` anywhere in the tree (0 grep hits) `[MEASURED]`. The worker runtime resolves its start method through `multiprocessing.get_context(method)` (worker_runtime_process.py:850) and treats that refusal as authoritative (:444-449). Transport is `socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)` (worker_runtime_process.py:387-389) — no filesystem path, so the `sun_path` length limit cannot be reached `[MEASURED]`. The real risk in this area is B6. |
| ii | git identity on a fresh workspace | **partially solved; one open decision** | a blank pair is always seeded (workspace_capabilities.py:383-385, :480), read at git_write_tool.py:966, pinned per-invocation, and a blank or incomplete pair is treated as absent; the commit is then refused with a two-remedy message (git_write_tool.py:38-41, :1187-1197) `[MEASURED]`. Decision D1. |
| iii | adding a provider entirely in the UI | **not this lane; no claim made** | for it to hold, the UI must accept a base URL, a model name and a key, persist them, and survive a restart without hand-edited config. None of that is measured here. `[NOT MEASURED]` |
| iv | port 5173 / vite assumption | **the assumption was wrong; the real bug is B2** | production is one process: the backend serves `dist` on `TM_BACKEND_PORT` (launcher:756-764), via `--serve-frontend` (server.py:7147-7151, :7286-7287), with a one-shot build (server.py:7010-7045, 120 s timeout) `[MEASURED]`. No vite dev server runs in the default path. `TM_FRONTEND_PORT`/5173 and `VITE_PORT` are dev-mode only (launcher:788-800) `[MEASURED]`. |
| v | Docker RAM and VirtioFS | **expected behaviour, not a bug** | §6 |

## 5. Docker Desktop on macOS

| topic | what is expected (not a bug) | action for the user | class |
|---|---|---|---|
| memory | Docker Desktop runs a Linux VM; a multi-GB resident footprint is normal and not a leak. The exact default picked by a given Docker Desktop version is not established here. | leave it alone; size it to the machine rather than chasing it | `[TOLD]` for the shape, `[NOT MEASURED]` for any figure |
| file sharing | Docker Desktop → Settings → General → "Choose file sharing implementation for your containers" → VirtioFS | select VirtioFS; it is the faster of the two on Apple Silicon | `[TOLD]` |
| Rosetta | Features → "Use Rosetta for x86_64/amd64 emulation" is the toggle that lets Intel images run on Apple Silicon | enable it only if an image is x86_64-only | `[TOLD]` |
| substrate in code | the repository has no osxfs/virtiofs/gRPC-FUSE branch in runtime code; the concept appears only in docs and in the CI probe's own comment | nothing to configure | `[MEASURED]` (platform-matrix-macos.yml:302-303, docs/CAPABILITIES.md:216-221) |
| uid mapping | bind-mount ownership is mediated by the VM's uid mapping, so `--user uid:gid` does not behave as on native Linux. This is documented as UNVERIFIED, not tested. | accept it, or avoid host-ownership assumptions in the workspace | `[MEASURED]` as documentation; `[NOT MEASURED]` as behaviour |

## 6. What we have not measured

Four items, each with why it matters and how it would be settled. Nothing in this document
asserts any of them.

1. **Image architecture, and whether any build path pins `--platform`.** Matters because an
   x86_64-only image on Apple Silicon runs under emulation: slow, and different from the
   target. Settle it by printing the image architecture on the partner's Mac
   (`docker image inspect --format '{{.Architecture}}'`) and grepping the build paths for
   `--platform`.
2. **Real bind-mount ownership (`uid` 501 on macOS versus 1000 in-container).** Matters
   because `--user` is honoured by the daemon but mapped by the VM. Settle it by writing a
   file from a container into the workspace and reading its owner on the host.
3. **Whether `doctor --check-docker` can return `permission_denied` on macOS at all.** Matters
   because B3's `sg`/`newgrp` text is only reachable through that branch; if it is unreachable
   on Darwin, B3 is latent rather than live. Settle it by running the check on the partner's
   Mac and recording the reason string.
4. **The end-to-end fresh-clone run.** Every link of the B2 chain was read from source here,
   but no macOS host was available to run it; the observed `exit 1` is `[TOLD]`. Settle it by
   cloning into an empty directory on the partner's Mac and running
   `./start_thoughtmachine.sh` without `install.sh`.

## 7. Decisions needed from the operator

**D1 — the git-identity default.** RESOLVED by the landed behaviour: a new workspace seeds
`git_identity` with `DEFAULT_GIT_IDENTITY` (`ThoughtMachine Agent
<agent@thoughtmachine.local>`; workspace_capabilities.py:28-37), seeded at
workspace_capabilities.py:498 and web_ui/backend/workspace_routes.py:3442-3446. An
operator-supplied identity wins and is stored verbatim; a blank pair the operator supplies
still reads as "not configured" and the commit is refused (git_write_tool.py:40-46).

**D2 — first launch when frontend dependencies are absent.** Today the launcher exits 1 after
`FAILED: production build failed.` (launcher:745, :748). Options: (a) auto-run `npm ci`, which
is honest about the cost — network, minutes, and a failure mode of its own; (b) degrade to the
build-error page, which the backend already implements (server.py:7121-7124) and which would
need a production-mode equivalent of `TM_REQUIRE_FRONTEND` (today dev-only, launcher:807);
(c) keep the hard exit but name `./install.sh` in the message. (c) is a one-line change that
removes the opacity without changing behaviour; (a) and (b) are product decisions.

## 8. Lanes and order

- **Backend lane:** B1, B2, B3, B4, B5, B6, B7. Order: B2, B1, B3, B4, B5, B6, B7 — B2 first
  because it is the one that stops the partner, and B3 immediately after because B2's remedy
  text leads into it. D1 unblocks B5; D2 chooses B2's fix shape.
- **Frontend lane:** the provider flow (acceptance criterion 4), with no dependency on the
  backend items above.
- **Docs lane:** a truth pass over `docs/installation_guide.md` and the README Quick Start
  once B2 and B3 land, so that the stated remedy matches the code path. The guide's macOS row
  and its "Node not vendored" note are already correct (docs/installation_guide.md:9-30) and
  should not be rewritten.

Sequence: B2 and B3 as one correctness ticket (subject to the operator's agreement in §3),
then B1, B4, B5, B7, then B6. Every unverified item lives in §6 rather than in a claim; no
`UNKNOWN:` marker is used in this document.
