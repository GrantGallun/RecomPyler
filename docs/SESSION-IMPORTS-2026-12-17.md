# Local import and native dependency reuse

December 17, 2026

## What survives a job

- In an automatic local job the [import finder](../src/recompyler/_session_imports.py) handles only approved top-level Python helpers in the script directory. The policy already read the source to analyze its effects. The first real import compiles those exact bytes. Within a session the compiled body replaces the stored bytes. A skipped branch never compiles its helper.
- Both the source and directory must have valid notifications. The finder checks them during resolution and the loader checks again before supplying code. Earlier meta finders still run. The shortcut requires CPython's normal path and loader configuration, the correct first directory, the session thread and matching compiler settings. Custom finders, explicit encodings, observers, unavailable events and compiler diagnostics retain the normal loading path. The session's private bytecode prefix still protects that path.
- CPython creates a new spec, loader, module and globals for each fresh import. The loader drops its temporary code provider before executing the module. Initialization, aliasing, stdout, exceptions and native entry ownership follow the current job. Ordinary imports within that job still share a module. Explicit local mode retains normal reloading, including packages and arbitrary import effects.
- [Native discovery](../src/recompyler/_library_plan.py) keeps up to 64 decoded sets of references per session. The key uses unquickened instruction bytes and exact name tables. It revisits nested code separately and resolves every path against the live module dictionaries. This part also applies to native calls across package boundaries. No callable, globals or machine-code owner travels with a reference. A new function executing reused code starts with fresh admission feedback.

The file shortcut inherits the Windows NTFS and live-process requirements of [source invalidation](EVENT-INVALIDATION-2026-12-17.md). It does not broaden the automatic safety policy, change a standalone launch or skip job initialization. The session still owns the normal process-wide import state while a job runs. It is designed for the existing serial job runner.

## Measurements

The original single-helper diagnostic measured a median 239.8 microseconds over 500 steady jobs without bytecode writes. Instrumented medians included 59.4 microseconds for finding a spec, 120.2 for loading code and 7.4 for module creation. The timings include different nested operations and should not be added. This motivated reuse of code and resolution while keeping fresh module state.

[The session comparison tool](../tools/bench_session_imports.py) takes the previous and candidate launcher paths followed by trusted repeatable scripts. It checks stdout against the bundled interpreter. A separate stats run compares isolation counts and reports code reuse and native hits. These are runtime counters, not CPU instructions. The timed runs alternate launcher order and include startup, all jobs, output and shutdown.

The following are median milliseconds for 300 automatic jobs on D, with 12 pairs per row. The two bytecode settings were run separately. Compare builds within each row.

| Script | Bytecode writes | Previous | Current | Faster pairs | Compiles / reuses |
| --- | --- | ---: | ---: | ---: | ---: |
| No local imports | Off | 29.059 | 30.251 | 7/12 | 0 / 0 |
| One helper | Off | 135.312 | 62.328 | 12/12 | 1 / 299 |
| Two aliased helpers with fresh state | Off | 227.809 | 75.973 | 12/12 | 2 / 598 |
| Native loop helper | Off | 186.173 | 84.766 | 12/12 | 1 / 299 |
| No local imports | On | 27.025 | 25.882 | 8/12 | 0 / 0 |
| One helper | On | 115.649 | 62.546 | 12/12 | 1 / 299 |
| Two aliased helpers with fresh state | On | 179.138 | 78.332 | 12/12 | 2 / 598 |
| Native loop helper | On | 146.357 | 77.814 | 12/12 | 1 / 299 |

All local cases stayed local. Both builds produced 300 native hits for the native loop in each setting. Single jobs without bytecode writes had mixed results. One helper moved from 41.137 to 40.589 ms, two from 44.617 to 43.848 ms and the native helper from 41.409 to 42.383 ms. None won more than 6 of 12 pairs.

A separate standalone control measured 12 later launches without stats. The package case moved from 21.244 to 20.350 ms at 4,000 calls and 48.702 to 47.878 ms at 400,000. The main module moved from 20.038 to 20.025 ms and 49.455 to 45.118 ms. A 24-function package moved from 28.402 to 26.967 ms. The new session finder does not run on that route. Treat these values as controls for host variation.

## Verification

- The debug allocator group passed 1,290 tests and 20 subtests, with one existing deprecation warning. The seven optional skips passed in a separate 317-test tracking run. The CLI passed 106 tests and the typed tier passed 108. A later targeted run passed 19 tests including audit-hook registration between jobs. Counts overlap.
- New tests cover actual code identity, fresh globals and functions, multiple aliases, inactive branches, loader replacement, warnings, explicit encodings, package shadows, restored timestamps, edit and undo, failing imports, notifications between resolution and execution, nested references, symbolic cache bounds and rebound functions.
- All 159 stdout hashes, 168 recorded native results and 114 focused checks matched the previous portable build. Isolated same-module and cross-package probes each retained the 6/0/2/0 lowering and emission pattern for initial, moved, edited and restored applications. Live edit checks caught 100 of 100 same-time changes on each drive. The archive passed checks for all 1,670 entries. Its adapter and six relevant Python modules matched the working files.

The two builds are under `.cache/events/final` and `.cache/liveimports/final`. Local evidence includes `profile/`, `cases/`, `sessions.log`, `writes.log`, `standalone.log`, `normal.log`, `parity/work.json`, `isolated.json` and the suite logs in `.cache/liveimports`.
