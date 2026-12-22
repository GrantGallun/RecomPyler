# Integer bounds shared by streams and the IR

December 21, 2026 Â· Windows x64 Â· Stream56 from [Wide55b](NATIVE-WIDE-ITERATORS-2026-12-21.md)

## Problem and scope

The [count sweep](../.cache/wide55b/limit.log) found a threefold increase in repeat time at 65,537 terms. A scalar sum inherited a list size limit. A [second probe](../.cache/after55/step.json) found three more jumps when wide arithmetic exhausted its request budget. In each case the launcher saved a recipe which ran out of work on every launch.

The [stream planner](../src/recompyler/_native_wide_streams.py) now separates space and work. A private list still selects at most 65,536 items. The existing one-million bound on islice arguments and the requirement for a nonempty selection remain in force. A sum needs one accumulator. A dense slice starting at zero no longer needs a second cursor or a selection branch.

For a closed count pipeline, the compiler tries to represent the entire computation with ordinary signed slots. It bounds the source cursor over every visited position, including discarded values. It also checks the last cursor increment and bounds the sum before each update using the maximum number of earlier selected terms. [Endpoint arithmetic](../src/recompyler/ir/_ranges.py) is shared with [IntBound](../src/recompyler/ir/intbounds.py) without importing the full domain on launch. Floor division requires a divisor interval excluding zero. Each operation, including the quotient, must fit a signed word. The proof constructs replacement rows separately. If the proof fails, the entire wide computation remains available, including cancellation after large intermediate values. Existing checked instructions and the normal output guards still run.

The planner counts mandatory wide calls in setup, each visited source element, each selected update, each resumption and the result path. A yielding loop resumes once fewer than the number of visits. A fixed-cost plan exceeding two million calls declines before caching. Dynamic inner loops retain the request guard. A [regression](../tests/test_native_wide_streams.py) reaches exactly two million calls after 484,847 source elements and proves the next element prevents admission. A separate dynamic loop checks runtime replay.

## Verification

The [portable build](../.cache/stream56/build.log) passed its smoke checks. [299 packaged sources](../.cache/stream56/source_check.log) matched their isolated originals and extracted copies. The [manifest](../.cache/stream56/source-state.json) also records eight launcher inputs. The [isolated suite](../.cache/stream56/stage.log) passed 1,162 selected tests including the range domain, native launcher, wide streams and integer proofs. The first test invocation encountered a Windows temporary-directory permission error. All reported suites ran in new project-local directories.

The [variant matrix](../.cache/stream56/matrix.json) retains 120 distinct Wide55b examples and adds 96 independent projections and reductions. Every program matched stock on a fresh launch and on repeat with only a copy of the executable. An initial generator edit repeated a case and triggered an unexpected cache hit. The corrected [generator](../.cache/stream56/cases.py) produced 216 distinct programs.

The [serial release audit](../.cache/stream56/audit.log) matched all 477 outputs, found no changes in 168 function records and passed all 114 checks. All [37 opcode controls](../.cache/stream56/opcodes.json) retained reuse. The [worker panel](../.cache/stream56/all_apps.json) was unchanged at 153 of 159 resident. This corpus has no new resident from the change.

## Whole processes

[Thirteen programs](../.cache/stream56/benchmarks.py) ran in eight rotated and reversed orders. For each interpreter and executable the [timing driver](../.cache/stream56/timing.py) used separate caches per fresh and repeat pair. The [832 timed launches](../.cache/stream56/timing.json) all matched within each order. The portable releases ran with `run --native`. The following medians are foreground ms for fresh / repeat. The last two columns are steady worker ms, using the median of requests three through five across four independent workers per build.

| Program | Stock | Bundled | Wide55b | Stream56 | Wide55b steady | Stream56 steady |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| machine | 21.23 / 20.70 | 18.77 / 18.05 | 25.48 / 22.41 | 19.17 / 4.52 | 30.46 | 0.40 |
| linear | 24.17 / 22.22 | 20.73 / 20.44 | 27.43 / 24.93 | 19.37 / 4.93 | 32.97 | 0.87 |
| squares | 45.57 / 46.86 | 46.45 / 43.47 | 53.97 / 47.84 | 19.63 / 5.06 | 56.68 | 0.93 |
| negative | 47.37 / 44.88 | 45.61 / 45.02 | 55.59 / 44.55 | 20.70 / 5.56 | 56.86 | 1.48 |
| medium | 17.48 / 16.38 | 15.28 / 14.97 | 20.25 / 5.99 | 19.15 / 4.47 | 1.88 | 0.33 |
| skipped | 19.55 / 19.44 | 18.89 / 17.35 | 31.96 / 26.76 | 19.81 / 5.08 | 36.42 | 0.76 |
| strided | 32.11 / 30.95 | 31.44 / 27.65 | 44.74 / 40.16 | 19.39 / 4.93 | 48.87 | 0.84 |
| wide | 35.26 / 36.10 | 33.27 / 31.93 | 49.41 / 44.52 | 39.79 / 36.68 | 53.48 | 45.02 |
| fixture | 91.27 / 90.02 | 100.12 / 97.99 | 47.45 / 31.91 | 45.91 / 31.77 | 26.19 | 25.61 |
| tiny | 17.18 / 16.81 | 14.22 / 13.30 | 21.08 / 4.88 | 20.17 / 4.84 | 0.31 | 0.28 |
| filtered | 16.56 / 15.25 | 14.98 / 14.01 | 21.70 / 19.83 | 20.79 / 19.75 | 28.02 | 26.49 |
| integer | 20.51 / 20.52 | 19.35 / 17.27 | 22.06 / 4.80 | 22.29 / 4.99 | 0.48 | 0.48 |
| decimal | 21.91 / 21.61 | 19.25 / 18.24 | 21.36 / 5.91 | 21.65 / 6.06 | 0.82 | 0.72 |

[The four large sums](../.cache/stream56/summary.log) use a linear map, a descending count, a strided square projection and signed floor division. The geometric mean of their per-program medians improved from 38.05 to 19.71 ms fresh and 33.03 to 5.00 ms repeat. All 32 pairs improved per phase. The corresponding stock times were 32.44 and 31.36 ms and bundled times 30.13 and 29.15 ms. Fresh and repeat together including drain fell from 95.49 to 24.91 ms. In particular, the prior release spent [219.75 ms draining](../.cache/stream56/verify.log) after the first launch of the signed floor case. This time is excluded from foreground measurements.

The [worker routes](../.cache/stream56/timing.log) changed from five child requests to child, native load and three reused requests for all four large sums and both long skipping cases. The medium sum stayed native and its steady median fell from 1.88 to 0.33 ms. The wide cancellation case still ran in a child. Avoiding an over-budget attempt reduced its repeat foreground time from 44.52 to 36.68 ms, still above stock at 36.10 ms. The five remaining controls were mixed. Their geometric mean repeat time rose from 9.74 to 9.83 ms. Tiny lists still lost fresh to both Python executables. Ordinary launches remain hosted.

## Integration

[Portable archive](../.cache/stream56/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `ea4f703dfdd2221f3f34eb9fe5ea18ca699c19b60528c9f1883ce1d725145111`. All 2,289 archive members matched the extracted files. The [checked patch](../.cache/stream56/stream.patch) SHA-256 `b569563032b55d7a944ff519c9c6e95dfe026883f50057c014896e6a9d243dee` was applied after rechecking Wide55b and [saving previous files](../.cache/stream56/previous.zip). The [integration check](../.cache/stream56/applied.log) matched all 307 release inputs and the updated test. The [shared suite](../.cache/stream56/shared.log) passed all 1,162 selected tests.

The [integrated plan check](../.cache/stream56/post.log) found zero wide arithmetic call sites in each of the four large sums. The large-integer fixture retained 76 wide helper sites in 92 instructions. A second [416 launches](../.cache/stream56/post.json) in four orders verified all outputs. On the large sums Wide55b and Stream56 foreground times were 43.63 versus 22.84 ms fresh and 36.73 versus 5.92 ms repeat, winning all 16 pairs per phase. Stock measured 35.60 and 34.04 ms and bundled Python 34.89 and 33.28 ms. The five controls cost 3.1% more cold and 2.5% less on repeat. The direction changed between runs. No broad control improvement is established.


## Where Python still runs

[Six additional pinned programs](../.cache/stream56/residual.py) verified input and output hashes over [192 whole-process launches](../.cache/stream56/children.json) in four orders. Every worker request ran in a child in both builds. The steady columns here therefore include child launches. Absolute times can vary with concurrent work.

| Program | Stock | Bundled | Wide55b | Stream56 | Wide55b steady | Stream56 steady |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| barnes_hut | 41.88 / 40.35 | 35.47 / 37.47 | 67.06 / 44.10 | 63.70 / 44.78 | 57.29 | 55.77 |
| deltablue | 29.98 / 28.72 | 27.90 / 28.66 | 60.33 / 33.43 | 61.32 / 34.65 | 45.57 | 44.52 |
| meteor | 92.41 / 88.89 | 96.23 / 103.58 | 104.51 / 95.33 | 118.71 / 93.48 | 111.61 | 106.59 |
| richards | 42.68 / 39.78 | 40.75 / 37.97 | 50.46 / 37.54 | 52.76 / 38.86 | 44.66 | 47.64 |
| scimark_fft | 73.08 / 76.03 | 71.05 / 69.50 | 63.29 / 35.87 | 61.83 / 39.67 | 46.10 | 44.89 |
| widgets | 60.61 / 58.79 | 51.01 / 48.10 | 67.06 / 50.72 | 70.49 / 50.28 | 74.56 | 75.03 |

Stream56 median background drain after the first process exited was 3,432 ms on barnes_hut, 3,808 on deltablue, 1,825 on meteor, 1,048 on scimark_fft and 275 on widgets. Richards and all six repeat drains were below 0.1 ms by median. [Separate ordinary launches](../.cache/stream56/trained.json) with entry diagnostics and three repeats per program matched every output. Barnes–Hut recorded 67,401 warm hits, DeltaBlue 22,904 and Meteor 132. Widgets recorded 27,000 Tier 0 hits without a warm module. These are hosted counts. They do not measure application residency or establish how much work actually paid for its training. The FFT case improved over stock on fresh and repeat foreground time while remaining child-only.

[Stock profiles](../.cache/stream56/hot.json) record line, function, call count, self ms and cumulative ms. Profiling adds overhead. The recursive set search accounted for 31,446 solve calls and 80.33 ms self time on meteor. The [first warm trace](../.cache/stream56/trained/meteor/1.log) shows 16 deoptimizations in 16 function starts, another 16 in 16 attempts at offset 70 and 40 in 64 at offset 606. All three entries retired. This is a useful place to test general subset, difference and intersection operations on private integer sets, and to measure which compilation costs can be avoided while retaining later promotion. First isolate the exits and measure independent recursive cases. Do not infer that every cache publication should be suppressed from a high overall training cost.

[Disassembly and repeated observations](../.cache/stream56/exits.log) place offset 70 on the rejected subset path and 606 on the outer loop backedge. The counts repeated on all three warm launches. The offsets identify entry sites. Finding the exact guard that fails still requires exit attribution.
