# ThoughtMachine first run on macOS

Written for someone who has never used a terminal. Three steps. Take them in order.

## 1. Install Docker Desktop

1. Go to https://www.docker.com/products/docker-desktop/ and download Docker Desktop for Mac, choosing Apple Silicon or Intel to match your Mac.
2. Open the download, drag Docker to Applications, then open it and approve what macOS asks for.
3. Wait until it has finished starting. The whale icon in the top menu bar stops moving.
4. Leave Docker Desktop running whenever you use ThoughtMachine.

Without Docker the app still starts, but its container features are switched off.

## 2. Run the launcher

1. Open Terminal (Applications, then Utilities).
2. Type `cd ` with a space after it, drag the thoughtmachine folder into the Terminal window, then press Return.
3. Type `./start_thoughtmachine.sh` and press Return.
4. It checks its required tools, prints a health table, then runs eight numbered checks in its own order: [1/8] Python environment, [2/8] Docker, [3/8] stale containers, [4/8] port 8000, [5/8] Node.js, [6/8] your `~/.thoughtmachine` folder, [7/8] locale, [8/8] ready.
5. Then it builds the frontend if that is needed and prints `Open: http://127.0.0.1:8000`.
6. Open that address in your browser.

No argument means production mode: one process, with the backend serving the built frontend on port 8000. Ctrl-C in Terminal stops it.

## 3. Add your model provider

1. In the app, open Global Management, the Workspaces view.
2. In its Providers section click `Manage Providers`. A window opens, holding an empty table on a new install.
3. Click `+ Add Provider`.
4. Fill in a name (label), the provider type, the base URL, your API key and the default model, then save.
5. Optional: click `Set as default` on its row so new sessions use it.

Providers are configured globally, in that window. The Model field inside a session only offers models that already exist; if the model you want is not listed there, it is because it is not configured globally.

## Known rough edges

These are the behaviour of this build, not instructions to work around a mistake of yours.

- `--check-only` is not a Docker gate. When the Docker check fails it prints a warning and continues through the remaining steps. Do not treat its output as proof Docker is ready: open Docker Desktop and see that it says it is running. A normal run behaves the same way, warning and continuing. To make a missing or stopped Docker stop the launch, run `TM_REQUIRE_DOCKER=1 ./start_thoughtmachine.sh`. That covers those two cases, not every Docker failure.
- The Docker hints the script prints are Linux wording (`sudo systemctl enable --now docker`, `newgrp docker`). Neither applies on a Mac. Start Docker Desktop instead.
- If the frontend build is missing or fails, the browser gets a plain error page rather than an explanation. Terminal shows `FAILED: production build failed.` For that failure, run `./install.sh` once (it installs the frontend dependencies), then run the launcher again.
- Locale handling on macOS is a known open problem in this build. Locale errors in Terminal are expected, and nothing you change inside the app will clear them.
- The script needs Node.js 18 or newer at [5/8]. If it stops there, install the LTS from https://nodejs.org and run the launcher again.
- A welcome wizard may appear on first launch. Its `Skip` button skips it and skipping counts as done, so you can configure the provider with the steps above.

## If it is slow, or files misbehave

Fallbacks only. The machine this guide was written on cannot see Docker Desktop's own screens, so treat these as things to try, not as claims about your version.

- If the app is slow to notice changes you made to files, open Docker Desktop settings, find Resources, and change the file sharing implementation (VirtioFS or gRPC-FUSE).
- If files inside containers look stale or wrong, give Docker Desktop more memory and disk in the same Resources area, then restart Docker Desktop.
- Docker Desktop moves and renames these settings between versions. If the wording does not match, look for a Resources section or a File sharing setting.

## Keeping this file honest

- Owner: Agent 1.
- Source of truth: `./start_thoughtmachine.sh --help` for anything typed in Terminal, and the Global Management, Manage Providers window for anything typed in the app.
- Any flag named in this file must exist in `start_thoughtmachine.sh`. Verify before editing.
- When a step stops being true, delete it rather than leaving a second instruction beside it.
