# Smaller feedback for pending generator watches

December 20, 2026. Isolated candidate on [small-input discovery](NATIVE-SMALL-INPUT-DISCOVERY-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release.

## Decision

A generator with only a few observations needs to be identified and screened for later discovery. Passing its complete code object also copied its constants, names, source positions and any nested code. The scheduler and every isolated compiler child decoded the same information, although the child ignores these watch-only observations.

For CPython 3.14, the [candidate](../.cache/publishcost/advisory.patch) writes the ordinary training record with a `watch-v1` tag only when there is extra advisory data. The next marshal record contains tuples of the existing 32-byte watch key, flags and instruction bytes. It forbids code objects. The scheduler reads both records. A compiler child decodes only the first. Buffered file reads may still fetch later bytes. The unchanged job contains all actual training inputs, including full code for callees used in training. With no advisory observations the serialized record is unchanged. Older jobs with embedded code remain readable and the portable disassembler retains the full-code path. Ready manifest and warm cache validation are unchanged.

The foreground calculates the same advisory key it already uses for direct publication. It does not load the decoder through application hooks at exit. The decoder shares instruction boundaries and jump resolution across complete code and raw bytes. Generator eligibility needs no constants or local names. It indexes actual instruction positions, then processes loop ranges in start order, preserving the prior tie break for multiple backedges. This avoids rescanning the full body for every yield.

## Handoff measurements

The [paired control](../.cache/publishcost/advisorypaired.py) used a saved single-module training record plus an independent generator with 146 instruction bytes. Only its string literal changed. The [20 archived records](../.cache/publishcost/advisorycost-stack-665912.log) all contained one module and predated this advisory field. They establish a base size of 1,707–3,063 bytes. They do not establish the prevalence of large literals.

[Paired results](../.cache/publishcost/advisorypaired-stack-665912.log) show parent → candidate. Times are medians of six alternating orders in microseconds. Writes serialize into memory. Reads open and decode populated files. Each read measurement covers one reader, excluding process startup.

| Literal bytes | Task bytes | Write | Scheduler read | Compiler read |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 2,700 → 2,599 | 3.47 → 5.92 | 219.79 → 114.22 | 109.78 → 120.71 |
| 64 | 2,766 → 2,599 | 3.82 → 5.89 | 139.18 → 106.20 | 130.62 → 120.46 |
| 65,536 | 68,253 → 2,599 | 6.22 → 4.62 | 166.79 → 126.02 | 235.77 → 107.15 |

Compared with the same six-field base, [parent overhead](../.cache/publishcost/advisorycost-stack-665804.log) ranged from 308 to 65,861 bytes. The candidate added 207 bytes in all three cases. This depends on bytecode length. Small-record writes cost roughly two extra microseconds. Small-record reads were mixed. The candidate compiler reader was faster in all six large-literal pairs. Process-level profitability remains unproven.

The [decoder comparison](../.cache/publishcost/advisorydecode.py) checked 46 archived observations and a separate 40-yield loop against Python disassembly and the preceding implementation. [Median batch times](../.cache/publishcost/advisorydecode-stack-665912.log) were 369 → 312 microseconds for resolved instructions, 238 → 216 for the 20 generator observations and 818 → 116 for the single 40-yield body. The [first revision](../.cache/publishcost/advisorydecode-stack-654672.log) still rescanned instructions and had mixed results. These measurements isolate planning cost.

## Recovery and compatibility

The [bundled recovery probe](../.cache/publishcost/advisoryrecover.py) used a fresh private cache, damaged its own saved layout, then exercised restoration, repeat and larger input. [The real serial scheduler](../.cache/publishcost/advisoryrecover-stack-665912.log) restored the same key and 37 layout hits. Fresh, repeat after recovery and first dense process times were 87.990, 45.457 and 40.818 ms. Scheduler time was 77.364 ms separately. Stock and bundled small-input controls took 28.464 and 28.328 ms. All outputs matched.

A [64 KiB branch literal](../.cache/publishcost/advisorybranch.py) was absent from the cold scheduler handoff and present in the later 67,810-byte training task. [The recovery record](../.cache/publishcost/advisorybranch-stack-665912.log) added about 271 bytes and retained 37 hits. A first holdout using a call in the alternate branch recovered without a scheduler, invalidating the probe's expectation of a handoff. An [explicit inline check](../.cache/publishcost/advisoryinline.py) verified [that path](../.cache/publishcost/advisoryinline-stack-665912.log) also kept the watch and later staged the literal.

Tests used private overlays on the existing bundled fork with JIT off, one idle-priority core and intercepted detached launches. Empty schedulers ran after foreground exit. Real compiler launches were deferred. Tests of the child reader substituted a recording compiler callback. No concurrent drain, worker residency or actual typed promotion was measured.

## Checkpoint

[Manifest](../.cache/publishcost/advisory.json) parent smallinput.patch. SHA-256 of advisory.patch is `cacf3af7773728fa697ce5d46767dddcd4d81642b894bb64610b696ca20812f1`. [Disposable replay](../.cache/publishcost/advisorystack.py) checked sixteen patches, 35 final hashes and Python syntax in stack-665912. [90 focused tests passed and five fork-only tests skipped](../.cache/publishcost/advisory-stack-665912-tests.log). Coverage includes old and unwatched records, truncated or code-bearing advisory data, nested loops, multiple continues, wide jumps, yields outside loops and async frames.

Recheck shared claims and hashes before integration. Preserve Whole 46 with its correctness review. After gaming limits lift, build matching identities serially. Verify child compilation, actual late promotion, automatic mode, lease and CLI tests, and cold and repeat costs against stock, bundled Python, parent and prior releases. Measure how often real applications send advisory-only data and check first-exit cost for many small generators. No general launch speedup is claimed.
