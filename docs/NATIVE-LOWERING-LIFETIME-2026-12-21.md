# Release completed lowering bodies during recursive compilation

December 21, 2026 · Private candidate · Gaming limits active

[Patch](../.cache/publishcost/cleanup.patch) SHA-256 `60422c6d1e8235e6754d23809dfc2dda5fa5b0a51c59a28cbdd88516102815ec` follows [jump evidence](NATIVE-JUMP-EVIDENCE-2026-12-21.md) on stack-vxi62mkn. [Replay](../.cache/publishcost/cleanup/replay.log) matched all 61 paths after 42 patches in stack-2eku4fas. TrainReach remains the verified release. This experiment changes only private copies of `src/recompyler/_stencil_compile.py` and `tests/test_native_oneshot.py`.

## What changed

Each recursive body builds 107 local helpers. The root already broke reference cycles after lowering. During a long sequence of inlined calls, earlier siblings still retained their emitters and temporary analysis. The new [regression tests](../.cache/publishcost/cleanup/before.log) saw 0, 1 and 2 earlier emitters alive at successive returns with cyclic collection disabled. A simulated interruption at the second return saw 0 and 1.

The compiler now pops and releases each child after it returns, including refusals. Generator callbacks can still reenter active parents. The root drains any outstanding callbacks in reverse order if an exception interrupts the tree. Each future recursive call must finish its own child before proceeding. An alternative wrapped each recursive call in a forwarding function with a finally block. Its peak was similar and timings varied. The selected version avoids spending another Python frame per recursive level.

## Verification

[144 focused tests passed](../.cache/publishcost/cleanup/tests.log), including zero retained siblings at each sampled return and final cleanup after interruption. The [three-way comparison](../.cache/publishcost/cleanup/finalcompare.log) matched complete returned values for 18 independent functions across the parent, forwarding version and selected version. It exercised all six recursive sites through generators, filters, maps, comprehensions, ordinary calls and fused consumers. All 17 accepted functions returned the original Python values on 0, 1, 3, 11 and 32 with five native hits each per version. All three refused the unsupported expression after eight calls.

Peak bytes traced by tracemalloc with cyclic GC disabled and median microseconds per compilation in a separate alternating test with normal GC follow. See [parent](../.cache/publishcost/cleanup/life0.log), [candidate](../.cache/publishcost/cleanup/life3.log) and [method](../.cache/publishcost/cleanup/compare.py). These are Python allocations during lowering, not process working sets.

| Expression | Parent bytes | Candidate bytes | Parent µs | Candidate µs |
| --- | ---: | ---: | ---: | ---: |
| Arithmetic | 68,801 | 69,097 | 118.2 | 121.4 |
| One call | 103,705 | 104,025 | 167.2 | 171.1 |
| Four calls | 157,305 | 107,945 | 359.2 | 352.0 |
| Ten calls | 265,705 | 116,873 | — | — |
| 22 calls | 483,185 | 135,473 | 1,554.5 | 1,401.3 |
| Four generator sums | 182,641 | 134,041 | 443.9 | 447.5 |
| Refusal after eight calls | 229,665 | 113,969 | 539.5 | 493.0 |

## Whole processes

[Raw observations](../.cache/publishcost/cleanup/stack-2eku4fas-pairs.json) from [four tiny scripts](../.cache/publishcost/cleanup/pairs.py) at idle priority on one core. Each runner cell shows median fresh / repeat milliseconds across two opposite orders, with a separate cache per order and version. Stock and bundled Python each ran twice without the overlay. The private runners use instrumented TrainReach overlays, timers intercepted, worker requests counted without launching them and no LLVM.

| Script | Stock | Bundle | Parent | Candidate |
| --- | ---: | ---: | ---: | ---: |
| One call | 33.97 / 41.96 | 29.73 / 27.71 | 60.80 / 58.04 | 62.90 / 64.58 |
| 22 calls | 35.22 / 28.54 | 29.70 / 28.78 | 69.77 / 67.74 | 64.69 / 56.75 |
| Four generator sums | 33.05 / 29.98 | 31.18 / 28.84 | 67.02 / 53.42 | 60.72 / 54.21 |
| Arithmetic | 33.36 / 41.65 | 29.78 / 28.50 | 60.72 / 55.05 | 63.87 / 61.97 |

Outputs matched across all 48 processes. All 32 runner launches reported one hit each. Both versions imported the compiler only on fresh launches and requested a worker on three of the four fresh shapes in each order. No repeat requested one. No worker drain, published native entry or interpreter-free residency was measured. Repeat time moved considerably without executing this change. Both overlays lost to Python on all four scripts.

Keep the candidate for the 72% peak reduction on 22 calls. Small bodies cost slightly more memory. Whole-process performance remains unsettled. Next measure how much repeated lowering of the same helper spends on analysis versus emission, and check which work can safely be shared across calls with different arguments, bindings and control flow. Verify the dictionary correction first when limits lift, then revisit the integrated release gates and real publication.
