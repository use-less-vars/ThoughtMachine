## 2026-12-01 - Gen 72 (cont.) - four frictions that cost the operator time

**1. `lsof -ti:PORT` is not a listener query, and I killed his browser with it.** Given
`lsof -ti:8000 | xargs -r kill` to clear a stuck port, the output of
`lsof -ti:8000 | xargs -r ps -o pid,etime,cmd -p` showed TWO pids: the backend
(`python -m web_ui.backend.server --serve-frontend`) and `/snap/firefox/.../firefox`.
`lsof -ti:PORT` lists every process holding that port, listener AND client. Use
`lsof -ti:PORT -sTCP:LISTEN` or `ss -ltnp 'sport = :PORT'`, which name the listener and
its command line. A restart instruction that cannot distinguish a leaked listener from
the instance the operator is using is a footgun, not a convenience.

**2. The KB file is a merge hazard, and it cost three separate frictions in one session.**
`.thoughtmachine/knowledge/personal/lessons_learned.md` is append-heavy and written by
multiple sessions on multiple branches, so: (a) it blocked `git checkout dev` with
"local changes would be overwritten"; (b) it blocked a rebase on the first of three
commits; (c) two of those three kb commits turned out to be duplicates of content already
upstream (git said "patch contents already upstream" in its own words). Every branch
appends at the same tail, so conflicts are structural, not bad luck. Rule: never let a
routine KB write ride in a feature PR; when rebasing over it, expect the tail conflict
and check whether the incoming patch is a duplicate BEFORE resolving. Structural fix:
dated per-session files under a directory, so no two sessions ever write the same file.

**3. A linked worktree makes `.git/<state>` look like a missing directory.** In
`~/PycharmProjects/ThoughtMachine-dev`, `.git` is an 84-byte gitfile, so
`ls .git/CHERRY_PICK_HEAD` answers "Not a directory" - which reads like a path problem
and not like "no cherry-pick in progress". Use `git rev-parse --git-dir` before probing
state files, or `git status` (it prints the in-progress banner itself).

**4. The merge gate's named bypass has now produced a receipt: a force-push deleted
history.** In one minute, `dev` accepted a direct push bypassing "13 of 13 required
status checks are expected" and "Changes must be made through a pull request", then a
force-push bypassing "Cannot force-push to this branch" - and that force-push removed a
pushed commit (`81bb6706`) from `origin/dev`. The ruleset's `bypass_actors` with
`current_user_can_bypass: always` is not a theoretical footnote; the cost was 50 lines of
history that survived only on a safety branch and in the reflog. Do not run
`git gc --prune=now` while orphaned commits hold unrecovered content.

