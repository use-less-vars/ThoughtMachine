# Entry-policy N+1 — sweep receipts (tracked totals)

Dated 2026-12-21. Branch `feat/entry-policy-n1`; base `dev` = `f7e44ceb`. Companion
to `docs/engineer-report-2026-12-21-entry-policy-n1.md`, which quotes these numbers.

**What this file is.** The durable, versioned copy of the five sweep totals and of
the FAILED-list md5. The full pytest logs and the per-shard summaries are
workspace-local scratch — gitignored, NOT tracked — so they are not reproduced
here and must not be cited; only the totals below and the md5 are durable.

## The five runs, oldest first

| # | Run | HEAD | Instrument | Result |
|---|---|---|---|---|
| 1 | Sharded sweep: 22 shards over 760 files | not recorded in the summary line | `pytest <shard files> -p no:warnings -q --tb=no -rf`, one shard at a time | **276 failed** / 12303 passed / 87 skipped / 6 xfailed / 0 pytest errors; 276 distinct failing ids across 67 files |
| 2 | Those same 67 files on the base | `f7e44ceb` | one `pytest` over that file list | **0 failed** — all 276 were regressions, none pre-existing |
| 3 | Sweep 2, full suite | `dca4ad12` | the full-suite command below | **46 failed** / 13083 passed / 87 skipped / 1 xfailed / 17 subtests passed in 719.76 s; 30 distinct failing files |
| 4 | Sweep 3, full suite — the final measurement on this branch | `909a8a87` | same command, clean tree | **3 failed** / 13126 passed / 87 skipped / 1 xfailed / 17 subtests passed in 719.80 s; 2 failing files |
| 5 | Base sweep, full suite | `f7e44ceb` (`dev`, detached worktree, no source file edited) | same command | **3 failed** / 12380 passed / 87 skipped / 1 xfailed / 17 subtests passed in 762.11 s; 2 failing files |

Full-suite command used by runs 3, 4 and 5, from the worktree root:

`PYTHONPATH=$PWD python3 -m pytest tests -q -p no:warnings --tb=no -rf`

The ladder is 276 → 46 → 3 failing tests. `87 skipped` and `1 xfailed` are constant
across runs 3 and 4, so nothing was parked to move the number.

## Runs 4 and 5 have byte-identical FAILED lists

- md5 of the `-rf` FAILED lines, sweep 3: **0499459113a567cf41b0a79f4b842299**
- md5 of the `-rf` FAILED lines, base sweep: **0499459113a567cf41b0a79f4b842299**

`diff` of the two lists is empty. The same 3 ids on the same 2 files:

- `tests/test_server_import_no_signal_hijack.py::test_server_import_does_not_hijack_signal_handlers`
- `tests/test_server_import_no_signal_hijack.py::test_cli_import_does_not_hijack_signal_handlers`
- `tests/test_tm_witness.py::test_forwarded_sighup_is_unhandled_signal`

All three fail on the base commit `f7e44ceb` under the same full sweep, so they are
pre-existing and not introduced by this branch. Each file passes in isolation: run
together and alone they give 26 passed, 2 skipped in 15.48 s — the failures are
full-suite-context dependent (test order and signal disposition), not code defects.

## Re-measuring

Nothing in this file substitutes for re-running the sweep: the commits above are
the durable handles, and this file is only their receipt.
