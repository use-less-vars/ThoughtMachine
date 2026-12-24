# PACKAGING.md

Scope: the launcher, installer and PyInstaller build files that live in the repository root, where they write logs, what is planned for the next packaging pass, and the gaps measured in the current files. Every factual claim is tagged `[MEASURED]` with a `file:line` (or file size/mtime) and was re-checked against the working tree at dev=c1e95139; forward-looking items are tagged `[PLAN]` and are not implemented here.

## Launcher and installer inventory

Sizes in bytes (`stat -c %s`), mtimes (`stat -c %y`), line counts (`wc -l`), all `[MEASURED]`. CANONICAL = supported entry point; LEGACY/ALIAS = kept only for compatibility, CI text assertions or convenience.

| File | Bytes | mtime | Lines | Platform | Status | Purpose and entrypoint it calls |
|---|---|---|---|---|---|---|
| `install.sh` | 15386 | 2026-11-13 23:23 | 377 | bash, Linux/macOS | CANONICAL | Doctor-driven installer, steps [1/5]-[5/5] (`install.sh:11-15`); calls `python3 scripts/doctor_checks.py` (`install.sh:24-27`); runs `npm ci`/`npm install` (`install.sh:346,349`); run by CI (`first_start_ci.yml:73`) |
| `install_thoughtmachine.sh` | 13742 | 2026-11-13 23:23 | 348 | bash, Linux/macOS | LEGACY/ALIAS | Pre-doctor all-in-one installer (README.md:128 calls it legacy). Its only doctor call is `--check-dotthoughtmachine` (`install_thoughtmachine.sh:294,308`); CI greps its text (`python-version-matrix.yml:177,182,191`), so it cannot be removed yet |
| `install_thoughtmachine.bat` | 10744 | 2026-12-24 00:36 | 341 | Windows cmd | CANONICAL | Windows installer; creates `logs\` and sets `LOG=%SCRIPT_DIR%logs\install.log` (`install_thoughtmachine.bat:18-19`); CRLF checked in CI (`python-version-matrix.yml:222`) |
| `start_thoughtmachine.sh` | 36443 | 2026-12-24 00:29 | 861 | bash, Linux/macOS | CANONICAL | Doctor preflight + launcher; flags `--dev/-d`, `--doctor`, `--check-only` (`start_thoughtmachine.sh:18-25`); doctor at `:50`; backend `.venv/bin/python -m web_ui.backend.server` (`:780`, `:799`) |
| `start_thoughtmachine.bat` | 14625 | 2026-12-24 00:29 | 396 | Windows cmd | CANONICAL | Windows launcher; `"%TM_PYTHON%" -m web_ui.backend.server` (`start_thoughtmachine.bat:206`, `:302`) |
| `start_windows.py` | 15634 | 2026-12-24 00:29 | 464 | Python, Windows (ASCII) | CANONICAL | Portable launcher using absolute paths; `venv_python -m web_ui.backend.server` plus `--serve-frontend` in prod (`start_windows.py:384-386`) |
| `kill_thoughtmachine.sh` | 9274 | 2026-12-24 00:29 | 204 | bash, Linux/macOS | CANONICAL | Force-stops listeners on :8000 and :5173-5177; appends a receipt to `logs/backend_death.log` (`kill_thoughtmachine.sh:20,146`) |
| `kill_thoughtmachine.bat` | 3909 | 2026-12-24 00:29 | 62 | Windows cmd | CANONICAL | Same job on Windows; receipt via `%TM_DEATH_LOG_DIR%` = `%~dp0logs` (`kill_thoughtmachine.bat:29,32`) |
| `build_thoughtmachine_exe.sh` | 11898 | 2026-11-13 23:23 | 270 | bash | CANONICAL (build) | Builds frontend, then PyInstaller on `thoughtmachine.spec` (`build_thoughtmachine_exe.sh:241,245`); output `dist/ThoughtMachine/`, or `dist/ThoughtMachine.exe` with `ONE_FILE=1` (`:18-23`) |
| `build_thoughtmachine_exe.bat` | 12854 | 2026-11-13 23:23 | 296 | Windows cmd | CANONICAL (build) | Same build on Windows (`thoughtmachine.spec` at `build_thoughtmachine_exe.bat:248,252`) |
| `thoughtmachine_entry.py` | 2710 | 2026-11-13 23:23 | 60 | Python, cross-platform | CANONICAL (build) | PyInstaller entry point: inserts `--serve-frontend`, calls `web_ui.backend.server.main()` (`thoughtmachine_entry.py:50-56`) |
| `thoughtmachine.spec` | 13651 | 2026-11-13 23:23 | 333 | PyInstaller spec | CANONICAL (build) | Bundles app code, dependencies, `web_ui/frontend/dist/` and default resources (`thoughtmachine.spec:1-20`) |
| `check_tm.bat` | 1030 | 2026-12-24 00:36 | 31 | Windows cmd | LEGACY/ALIAS | Thin doctor shim: "Convenience alias for the doctor: kept only so this filename still works" (`check_tm.bat:5`); runs `--check-node`, `--check-docker`, `--check-dotthoughtmachine` (`:24-26`) on `scripts\doctor_checks.py` |
| `setup_workspace.py` | 3326 | 2026-11-13 23:23 | 100 | Python | CANONICAL (dev tool) | Not a launcher: one-shot developer bootstrap that registers the project and writes `~/.thoughtmachine/workspaces/<id>/workspace_identity.json` and `config.json` (`setup_workspace.py:2-11`) |

## Logs

- `logs/` is gitignored: `.gitignore:23` `logs/`, `.gitignore:24` `*.log` (plus `debug.log` at `:25`); `dist/` and `build/` are ignored at `.gitignore:84-85` `[MEASURED]`.
- Only the Windows installer writes an install log: `install_thoughtmachine.bat:18-19` creates `logs\` and sets `logs\install.log`. Neither `install.sh` nor `install_thoughtmachine.sh` contains any log-file write (grep for `logs`/`install.log` returns nothing) `[MEASURED]`.
- `start_thoughtmachine.sh` writes under `logs/`:
  - `logs/backend_startup.log`, mirrored to the console via `tee -a` and rotated to `logs/backend_startup.<UTC>.log` with 5 kept (`start_thoughtmachine.sh:29-32,127,218-228`); the tee target is `$SCRIPT_DIR/logs/backend_startup.log` (`:428`);
  - `logs/backend_death.log`, an append-only crash receipt per backend death (`:32,141`);
  - the witness ledger `logs/witness/ledger.jsonl`, written through `scripts/tm_witness.py` (`:780`).
- `kill_thoughtmachine.sh:20` and `kill_thoughtmachine.bat:29,32` append the kill receipt to that same `logs/backend_death.log` `[MEASURED]`.
- `start_thoughtmachine.bat` and `start_windows.py` write no log file at all (grep for `logs` returns nothing); their console output is all there is `[MEASURED]`.
- Rule: no launcher may write a log into the repository root. Every log path measured above resolves under `logs/` `[MEASURED]`.

## What never ships

Local logs and scratch never ship: nothing is committed from `logs/` or from `*.log`, `tmp_*` or the `private_*.txt` pattern (`.gitignore:23,24,30,39`) `[MEASURED]`.

## V3 / TIMA packaging plan

- `[PLAN]` Replace the per-platform launcher scripts with one Python launcher invoked by thin `.sh` / `.bat` shims (today the `start_thoughtmachine.sh` / `start_thoughtmachine.bat` pair claims "SYNCED" at `start_thoughtmachine.bat:5` and has drifted).
- `[PLAN]` Ship a prebuilt `dist/` built from the existing `thoughtmachine.spec`, so installing needs no npm and no pip on the target machine.
- `[PLAN]` Replace the `.bat` installer with `install.ps1`.
- `[PLAN]` Add a guided, OPTIONAL Docker/WSL step. BIOS virtualization cannot be automated: show the current status and the remedy, and never claim to fix it.
- `[PLAN]` Make the doctor (`scripts/doctor_checks.py`, exposed as `python -m thoughtmachine.doctor`) the first-run contract, with `GET /api/setup/status` feeding the first-run wizard.
- `[PLAN]` Move all launcher logs out of the repository to `~/.thoughtmachine/logs/`.
- `[PLAN]` Rename the product to TIMA.
- `[PLAN]` No installer code changes in this change; this file is documentation only.

## Known gaps

- `scripts/doctor_checks.py` is 38183 B and stdlib-only, but its probes are POSIX-only (`python3`, `ss`, `sg`, `lsof`, `apt-get`, `usermod`, `systemctl`; the venv check hardcodes `bin/python`), so the Windows doctor run from `check_tm.bat:24-26` is only partial `[MEASURED]`.
- `start_thoughtmachine.bat` declares itself synced with `start_thoughtmachine.sh` (`start_thoughtmachine.bat:5`) but has no doctor preflight and no log-file code: grep for `doctor` and for `logs` in that file returns nothing, while the `.sh` has both `[MEASURED]`.
- `install.sh` has no `logs/install.log`; only `install_thoughtmachine.bat:19` writes one `[MEASURED]`.
- `.gitignore` is 815 lines `[MEASURED]`, and still carries the `private_*.txt` rule at line 39 alongside `tmp_*` at line 30.
- `start_windows.py` is a third, independent launcher beside `start_thoughtmachine.bat` (absolute-path variant) `[MEASURED]`; nothing in CI references it.
- Reports under `reports/` cite line numbers of the previous version of this file; they are historical records and are not updated here `[MEASURED]`.
