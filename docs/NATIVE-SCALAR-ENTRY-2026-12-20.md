# Shared numeric lowering for standalone entries

December 20, 2026. Private candidate after [closed frame imports](NATIVE-CLOSED-PLANNER-IMPORTS-2026-12-20.md). The shared worktree and TrainReach package remain unchanged apart from development documentation.

## Decision and scope

Keep the candidate for integrated testing. The prior planner imported the entire stencil compiler to handle even a single integer result. The closed-frame engine requires evidence of specific frame operations. Relaxing that rule would widen an unrelated proof. Instead the driver retains its source compilation, binding checks, argument conversion and code validation. For a single numeric entry with no external names, the existing scalar region builder can then consume the checked runtime arguments.

The [patch](../.cache/publishcost/short.patch) shares code eligibility and decoded instructions through `_StencilPlan`. The argument kinds and code identity are rechecked on each attempt. An unsupported operation, unbound local, nonnumeric constant, handler, closure or exhausted slot budget leaves the full compiler available. Only integer and float wire arguments enter this path. No application call is executed during planning.

The scalar builder reserves the original five slots on hosted paths and starts standalone arguments at zero. Only an unpublished stack result can be overwritten. Storing a result as a local allows later loads to share the value and permanently ends temporary reuse for that slot. This preserves saved aliases across reassignments and parallel moves. The shared numeric emission rules handle exact integer division conversions, normal mixed arithmetic and signed zero. Both compilers select arithmetic shifts and masks for positive power-of-two integer divisors. Shared value numbering and mask fusion now load without the loop optimizer. Loops still request the existing motion pass when eligible.

## Evidence

- [136 generated programs](../.cache/publishcost/short/variants.py) retained 134 plans and two declines. [118 used the lighter path](../.cache/publishcost/short/variants.log). The remaining cases exercised specialized operations and misses. This arithmetic-heavy selection measures the new mechanism's reach on these variants only.
- [Ten changed recipes](../.cache/publishcost/short/variants.json) had [71 → 54 instructions and 56 → 59 total slots](../.cache/publishcost/short/delta.log). Local copies disappeared in several cases. Separate conversion temporaries and some local updates cost extra slots. Slot pressure retains the full compiler retry.
- [Native row comparison](../.cache/publishcost/short/live.py) used the bundled TrainReach adapter in a single process, without publishing caches. For each accepted function it compared the planned payload with the scalar specification, installed those exact argument slots and rows using ordinary hosted return metadata, then compared with Python before installation. The comparison includes exact floating bits, exception type and text, signed limits, zero divisors, negative shifts and wider Python arguments. [1,866 calls](../.cache/publishcost/short/live.log) matched across 117 functions, including 96 expected errors. The adapter counted 1,572 native completions. The ten changed recipes accounted for 156 calls and 120 completions. The always-failing zero-divisor and negative-shift cases had no completions. The extreme left shift by 9,223,372,036,854,775,807 was planned only to avoid an enormous Python allocation. These counts do not measure launcher residency.
- All [104 archived payloads](../.cache/publishcost/short/reach.log) and [380 site events](../.cache/publishcost/short/audit.log) matched. These archives gained no new compiler skips. The [12 training recipes](../.cache/publishcost/short/training.log) also held. The [focused suite](../.cache/publishcost/short-stack-649940-tests.log) had 649 passes and 89 skips. A separate [42 patched-runtime tests](../.cache/publishcost/short/hosted.log) exercised the existing numeric leaf, mutable state, masks and slot graph. Groups overlap.

## Timing

Idle priority on one core. [Fresh import timing](../.cache/publishcost/short/fresh.py) used six alternating pairs of private modules from marshalled code in a running interpreter. [Results](../.cache/publishcost/short/fresh.log) include import and planning. Median paired savings were 1.510 ms on a simple scalar function, 1.407 ms on a literal and 1.363 ms on a masked expression with two runtime inputs. These paths avoided unmarshalling about 684–740 KB. Other archived controls were mixed.

The [process probe](../.cache/publishcost/short/times.py) launched bundled Python with JIT disabled, loaded a [15-module inventory](../.cache/publishcost/short/prepare.log) and checked a [fresh plan and compiler presence](../.cache/publishcost/short/launch.py). Each source had one priming pair and four measured pairs, alternating the order in balanced blocks. [Raw samples](../.cache/publishcost/short/times.json) and [summary](../.cache/publishcost/short/times.log). Negative changes favor the candidate.

| Source | Parent median ms | Candidate median ms | Paired process change ms | Paired planning change ms | Process wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| Scalar function | 35.969 | 33.335 | -2.634 | -1.791 | 3/4 |
| Masked runtime inputs | 38.362 | 33.808 | -4.166 | -1.801 | 3/4 |
| Power requiring the full compiler | 34.352 | 34.995 | +0.643 | -0.040 | 0/4 |

The first version [loaded an unnecessary builder on the power case](../.cache/publishcost/short/before-screen/times.log). Screening unsupported binary operations before importing the builder reduced the measured planning penalty. The process regression persisted in the final four pairs. Test the actual launcher before adoption. These process probes end after planning and omit publication, user execution, warm cache reads and late promotion.

## Checkpoint

32. [short.patch](../.cache/publishcost/short.patch) SHA-256 `0ad29ee794b0e92ffeb8dcb149eb9b85d3b7ab89ae907592aead3651c6161e09` on tiny.patch. [Manifest](../.cache/publishcost/short.json), [isolated replay](../.cache/publishcost/shortstack.py), [56 paths verified](../.cache/publishcost/short/replay.log) in stack-649940. [Hosted probe](../.cache/publishcost/short/hosted.py) takes the stack name and the installed pytest package directory's parent. Use the bundled interpreter with `-I -S -B` for the private scripts.

Callguard retains integration. Recheck claims and hashes, retain the reviewed Whole 46 correction and use siteclear only. Check dictionary indices first after gaming limits lift. Verify scalar, masked and specialized fallback cases with the integrated launcher at cold and repeat, including interpreter-free cache hits and checked failures. Compare stock, bundled and prior releases. Complete the original-source worker and promotion checks and serial release audits before updating the baseline.
