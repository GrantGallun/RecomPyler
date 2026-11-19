# Worker F report

## Mechanism

At the merge base ef8a0d9e, running the direct-leaf observer test first left the generator expression with zero native yields instead of four and removed the expected native sync for a sparse dictionary lookup. Both tests passed when run before the observer test.

The fork dispatches typed starts and generator resumes from `RESUME` and `RESUME_CHECK`, and loop entries from `JUMP_BACKWARD`. A warmed lookup on the 3.14.4 fork showed how version refresh and monitoring data interact.

| Lookup state | Thread eval breaker | Code instrumentation version | Code has monitoring data |
| --- | ---: | ---: | --- |
| Before tracing | 0 | 0 | No |
| After trace removal, before calling the lookup | 512 | 0 | No |
| After the first call | 512 | 512 | Yes |
| After the second call | 512 | 512 | Yes |

`RESUME` brought the versions into agreement on the first call. CPython retained `_co_monitoring` even with the trace function cleared. The typed guard treated that pointer as sufficient reason to leave native execution. The version mismatch can also persist on paths that skip `RESUME`.

## Change

The inline guard still accepts equal versions, null monitoring data and a null eval-frame hook. When the guard is inconclusive, an outlined helper checks the eval-breaker event bits and asks the existing frame provider about live trace, profile, global and per-code monitoring state and the eval-frame hook. Both entry and post-call sync use this rule. The helper preserves registers on the cold path. The change uses the existing source-frames extension and fork ABI.

The tests count native returns, yields and backedge entries on the first call after removing `sys.settrace` or local and global `sys.monitoring` events. They compare the active event stream against the same functions with their native handles closed. A separate test covers an observer installed by a Python callback during a native sync.

## Per-call timing

Windows x64 Release CPython fork 8adb6a2. Each comparison uses ten pairs in fresh processes pinned to logical CPU 14, alternating which variant was compiled and timed first. Per-process figures are medians of nine 250,000-call `list(map(...))` batches per variant, including the call and result allocation. The new guard adds no observer loads or calls on the never-traced path in the inspected x64 assembly. The identity function exercises direct leaf dispatch as a control.

| Never-traced kernel | Original ns/call | Fixed ns/call | Paired change ns/call |
| --- | ---: | ---: | ---: |
| Exact dictionary lookup | 63.782 | 64.674 | +0.219 |
| Float add | 43.684 | 43.689 | +0.007 |
| Direct identity | 33.760 | 33.739 | -0.048 |

The differences were within the observed run-to-run spread. The recovered comparison uses the fixed guard on code with verified retained monitoring data and zero enabled events, paired with code with no monitoring data. Only the measured code received local events, and the process instrumentation version stayed zero.

| Recovered kernel | Clean ns/call | Retained data ns/call | Paired change ns/call |
| --- | ---: | ---: | ---: |
| Exact dictionary lookup | 63.481 | 67.229 | +3.711 |
| Float add | 43.725 | 46.915 | +3.242 |
| Direct identity | 33.826 | 33.876 | +0.108 |

The shared timing lock was held at 02:04:41 to 02:05:10 UTC and 02:06:24 to 02:06:38 UTC. One unrelated Python process was visible during both cohorts. The untraced rows of `timing.log`, `metadata-timing.log` and the assembly are in the worker's local `.cache/worker-f/` directory.

## Verification

- Both original minimal pairs passed in both fresh-process orders on the fork.
- All three typed files passed in both orders on the fork, with 97 passed per order.
- The fork native-dispatch suite passed with 29 passed and 31 subtests passed.
- Stock Python 3.14.4 typed gate passed with 80 passed and 17 skipped.
- A stock trace pair passed both tests with the fix. Running the same pair on ef8a0d9e reproduced the missing native sync in the sparse dictionary lookup.
- The broad stock runs reached 100% and exited with failures. The baseline completed with 6,151 passed, 85 failed, 25 skipped and five expected failures. The fixed run showed the same broad failure clusters. Terminal truncation prevented a complete patch-side failure-list comparison.
- Both broad runs encountered an error in the first region-worker test because the initial test launcher reran pytest in spawned Windows workers. After correcting the launcher, all 12 tests in that file passed on both versions. The precompiled import audit also passed on both versions when bytecode writes were enabled for its fixture.
