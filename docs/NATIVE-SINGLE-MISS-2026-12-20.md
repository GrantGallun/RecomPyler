# Exit training after a single unsuccessful call

December 20, 2026 · Windows x64 · Reduced diagnostic build

An installed stencil could add 16 synthetic starts and 16 backedges to the exit snapshot even when its only call failed a guard. On three of four indexed-loop cases, the [previous launcher](../.cache/listbound/memroute_prior.log) left two processes alive after returning the expected IndexError. Waiting after each launch still produced [three job memory-limit notifications](../.cache/listbound/memroute_drained.log) during background work, including one abnormal exit. These runs reproduced memory pressure. They did not reproduce or establish the cause of the earlier intermittent foreground failure.

## Shared training decision

- The [native dispatcher](../src/recompyler/ir/_typed_stencil_rt.h) counts each matching function start once on the first layout, before argument checks or layout retries. Successful completions remain separate. The [instrumented run](../.cache/listbound/mrtrace_ordinary_after.log) distinguished one failed dispatch, two failed dispatches, a miss followed by a hit and one hit.
- The [automatic exit policy](../src/recompyler/_run_training.py) can now defer a speculative entry with zero completions and zero or one dispatch. A layout reservation with no completion provides no evidence of reuse. The shared all-or-nothing check still preserves real hot locations, repeated misses, completed layouts, unknown counters and explicit eager training. Short direct traversals retain their previous completion and extent checks. The policy does not inspect the exception, program name or launcher route.
- The first probe excluded every reserved layout and [still trained one of three cases](../.cache/listbound/memroute_inspect_after.log). In the [final probe](../.cache/listbound/missonce_inspect_after.log) all three deferred and the fourth installed no stencil. Peak job memory in the standalone probe fell from [40.95 MiB](../.cache/listbound/memroute_inspect.log) to 25.08 MiB.

## Checks and limitations

The [traced suite](../.cache/listbound/missonce_prior.log) passed all four cases at 51.70 MiB peak, with no outstanding descendants or job memory warnings. The [ordinary pytest run](../.cache/listbound/missonce_indexed.log) passed the same four at 50.34 MiB. All [30 admission checks](../.cache/listbound/memroute_unit.log) and [22 hosted list checks](../.cache/listbound/memroute_host.log) passed.

The [new regressions](../tests/test_native_oneshot.py) catch an index error and exit successfully. The [serial harness](../.cache/listbound/memroute_compare.py) called the test bodies and fixture directly with isolated caches to leave memory for descendants. [All three new cases passed](../.cache/listbound/memroute_compare.log). A later pair of misses, a miss followed by success and a single success each published a ready marker. Each later mixed run completed one native call and matched Python.

Five existing range and mixed-entry controls failed their final warm-cache assertion on **both** bufterm and missonce. Outputs matched and Tier 0 reused the expected one or two stencils. The reduced distributions omit llvmlite, which the typed compiler imports. Keep the higher-tier assertions intact and rerun on a production build.

## Whole-process diagnostic

The [process harness](../.cache/listbound/memroute_process.py) used ordinary launches with statistics off. Three rounds varied order and used a new cache per pair. All [72 outputs matched](../.cache/listbound/memroute_process.log). Each cell below reports median foreground CPU cycles in millions. Pairs show fresh and repeat launches. [Raw samples](../.cache/listbound/bounded-process-a06luwnf/samples.json) also record elapsed time and the separate wait after foreground exit.

| Input | Stock | Bundled | Entryproof | bufterm | missonce |
| --- | ---: | ---: | ---: | ---: | ---: |
| Caught miss | 71.9 | 68.9 | 109.5 / 75.0 | 104.1 / 92.1 | 92.2 / 89.7 |
| Doubled items, missed bound | 75.2 | 69.8 | 104.3 / 77.6 | 105.4 / 92.9 | 92.7 / 91.8 |
| 5,000 successful calls | 88.6 | 82.2 | 109.1 / 80.6 | 114.2 / 90.6 | 113.8 / 91.0 |

Fresh median post-exit waits on the two misses fell from 612 and 624 ms to 0.050 and 0.044 ms. The successful workload still trained, with 595 ms of post-exit work. Stock and bundled Python used fewer foreground cycles on these small programs. Windows throttled the job at 1% CPU with idle priority and a 64 MiB commit limit. Median fresh elapsed time on the first case rose from 33 to 459 ms while cycles fell. These measurements cannot establish a production wall-time gain.

Use [missonce](../.cache/listbound/missonce_stage.log) with [mrhost](../.cache/listbound/memroute_bohost_adapter.log), [56 frozen modules](../.cache/listbound/missonce_freeze.log) and the [linked diagnostic](../.cache/listbound/missonce_link.log). The earlier memroute and mrtrace builds are probes. Retest optimized dispatch overhead, later promotion, indexed fallback and the four Entryproof predicate failures before the full release audit. No new residency or native coverage claim.
