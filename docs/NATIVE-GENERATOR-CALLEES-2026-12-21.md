# Reaching reductions from generator callers

December 21, 2026 · Entry50b · Windows x64 · [Range49 baseline](NATIVE-RANGE-INPUTS-2026-12-21.md)

## Decision

The [Range49 trace](../.cache/entry49/trace.log) found no bound caller for a generator expression. With no recipe directory, discovery waited until the sixteenth Python entry. By then the inner generator had already produced hot resume and jump records. In the filtered example the enclosing function handled all 33 repeat calls natively, yet a separate generator resume registered with zero attempts.

[Entry50](../.cache/entry50/timings.log) enabled the existing reached-call monitor immediately. Its [low-work controls](../.cache/entry50/controls.log) slowed from 14.60 to 18.65 ms fresh. It compiled a four-item reduction called once and a two-input reduction whose second operand was empty. Keep this as a comparison only. The first build was interrupted and the retry lost its connection during ZIP creation. [Repackaging](../.cache/entry50/package.py) completed that comparison archive from the smoke-tested directory. Entry50b used a separate uninterrupted build.

[Entry50b](../src/recompyler/_run_training.py) uses the same local CALL observer for unbound generator code with ordinary CALL instructions in automatic mode. The caller still has at most 64 callbacks. The cold probe can try a function with one positional parameter when its first argument is an exact list, tuple or range with at least the existing 1,024-element loop budget. Length overflow provides no estimate. Multiple parameters, unknown input types and shorter sequences can qualify once a nested generator's observed backedge reaches the existing count of 16. A deferred probe keeps ordinary discovery and the reached site live. Both paths use existing installation, argument checks, fallback and publication. Warm recipe lookup is unchanged.

Length predicts possible work only. The function may use a prefix, ignore the argument or take a short branch. Past iteration counts can also overpredict the next call, as when the callback control switches to a user iterator. Its Python side effects and exception matched, but the speculative installation had no successful native completion. This remains an admission cost to investigate.

## Whole-process measurements

[Timing driver](../.cache/entry50b/timings.py) and [independent controls](../.cache/entry50b/controls.py) used eight rotated orders including reversed order, fresh directories and two populated launches per fresh launch. Each cell is a geometric mean of per-program medians in milliseconds. Repeat samples average the two populated launches. Foreground ends on process communication. The drain is additional time through process-tree completion. The complete sequence sums all three launches including drain before taking medians.

| Five reductions | Stock | Bundled | Range49 | Entry50b |
| --- | ---: | ---: | ---: | ---: |
| Fresh foreground | 25.43 | 24.91 | 27.72 | 21.58 |
| Fresh through drain | 25.45 | 24.94 | 43.03 | 21.60 |
| Repeat foreground | 25.58 | 24.82 | 16.57 | 16.13 |
| Complete sequence | 76.61 | 75.16 | 84.53 | 53.79 |

[Results](../.cache/entry50b/timings.log) cover descending range, paired zip, repeated traversal, filtered minimum and changing mixed operands. Fresh foreground won 35/40 comparisons with Range49 and repeat won 27/40. Repeat foreground was 1.59× stock on these five. Two short reductions improved from 20.88 to 20.50 ms fresh and 15.61 to 15.17 ms repeat, still slower than stock. Four existing controls improved fresh from 22.23 to 21.78 ms but lost on repeat from 16.23 to 16.33 ms, including a tuple case at 16.98 to 18.70 ms.

[Independent results](../.cache/entry50b/controls.log) show that tiny, unused, empty-peer and early-exit inputs no longer compiled early. Fresh time still rose from 14.86 to 15.34 ms and repeat fell from 14.78 to 14.65 ms. Their three-launch sequence was effectively flat at 44.52 versus 44.74 ms. A single large reduction improved from 28.84 to 21.81 ms fresh but lost on repeat at 23.61 versus 24.00 ms. These measurements do not estimate performance across all applications.

[Separate counters](../.cache/entry50b/cases.log) show native completions rising from 17 to 33 of 33 on filtered minimum, 24 to 39 of 40 on paired zip and 44 to 59 of 60 on mixed inputs. The filtered repeat uses the outer layout with no inner resume registration. The [changing input run](../.cache/entry50b/cases.json) switched direction, list, tuple, float, large integer and range inputs. [Additional holdouts](../.cache/entry50b/holdouts.py) checked rebinding, callbacks, exceptions, late sites, alternating functions and code replacement in [72 launches](../.cache/entry50b/holdouts.log).

## Release and integration evidence

[Portable ZIP](../.cache/entry50b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `c2a4cee1372033733902b776c757cb4139a5790d7e5d87218c5e20a30d0eb2be`. [Build](../.cache/entry50b/build.log), [source state](../.cache/entry50b/source-state.json) and [evidence check](../.cache/entry50b/evidence.log). All 2,282 archive members matched the extracted files. The extra 28 files seen after testing were generated Python bytecode. The check revalidated stdout digests for 1,920 timed launches, 160 counter launches and 72 holdout launches. Median additional drain for the filtered case fell from 291.22 to 0.02 ms.

The [serial audit](../.cache/entry50b/audit.log) compared the candidate with Range49 on the pinned parity-1215 fixtures. All 477 outputs and 168 function records matched and 114 checks passed. [Opcode coverage](../.cache/entry50b/opcodes.json) retained all 37 reuse cases. Worker residency stayed at 151 of 159. This improves hosted execution. It does not remove an interpreter dependency or add a worker route.

[New tests](../tests/test_generator_callee_entry.py) cover first and later installations, short-circuit evaluation, rebinding, empty peers, wide bounds and promotion after measured work. [Nine passed](../.cache/entry50b/specific.log). A [broader invocation](../.cache/entry50b/packaged.log) passed 467 and failed four tuning checks because the test runner imported the portable installation while subprocesses used the staged source. Cache identity includes the deployment root. [Range49](../.cache/entry50b/range49tune.log) reproduced the same failures. [Matching both roots](../.cache/entry50b/stagetune.log) passed all four. The concurrent trainers test was excluded to keep execution serial.

[Integration patch](../.cache/entry50b/entry.patch) SHA-256 `c29f430acf6c42fecbf0e7a30ce6c5acc308252317eb110b5a61c1b1c0b9a84d`. The [integrator](../.cache/entry50b/integrate.py) checked source hashes, saved [preimages](../.cache/entry50b/previous.zip), applied the training module and new test, and [verified](../.cache/entry50b/applied.log) all 302 release inputs. The [shared adapter rebuild](../.cache/entry50b/shared-adapter.log) embeds a digest of the actual frame provider binary. Independent builds had four different bytes in that provider, including PE timestamp bytes. The [stamp check](../.cache/entry50b/stamp.log) confirmed the same frame ABI, matching compiler inputs with a common provider, and the correct digest for each actual provider. It verified the loaded shared adapter path.

[Integrated tests](../.cache/entry50b/shared.log) passed 471 checks with the same one concurrency exclusion. After integration, [192 portable launches](../.cache/entry50b/post.log) and [192 direct source launches](../.cache/entry50b/sharedtime.log) matched expected output. Each group includes the two Python controls. The direct source comparison used the same runtime and `-m recompyler run` with verified [source and adapter paths](../.cache/entry50b/sharedtime.py). This includes source import overhead and uses different cache identities from the ordinary launcher.

| Program | Portable fresh ms | Portable repeat ms | Source fresh ms | Source repeat ms |
| --- | ---: | ---: | ---: | ---: |
| Short maximum | 20.55 → 21.72 | 16.11 → 15.49 | 136.58 → 134.00 | 43.85 → 25.25 |
| Descending | 35.45 → 22.98 | 16.57 → 16.59 | 150.76 → 127.84 | 32.56 → 26.87 |
| Paired | 31.45 → 22.99 | 16.05 → 16.29 | 146.61 → 130.97 | 32.54 → 25.14 |
| Filtered | 42.76 → 22.58 | 19.54 → 17.57 | 160.11 → 135.91 | 32.54 → 28.18 |

## Next work

Separate useful iteration evidence from attempts to compile a changed input kind. Measure first-call, early-return and later large transitions with the same cache and include a change after the 64-callback cap. Reassess the eight remaining child programs, beginning with the arithmetic and representation barriers in decimal_pi and pidigits. Keep Python rounding, large integer and exception behavior explicit. No general interpreter independence claim.

### Late target experiment

The [post-integration driver](../.cache/after50/late.py) switches to a second function for the last 35 inputs after 40, 63, 64, 65 or 90 calls to the first. Each of 15 programs ran three times in each of four configurations. All [180 launch outputs](../.cache/after50/late.json) matched. The [counters](../.cache/after50/late.log) show that Entry50b completed both functions natively for every call when branches had distinct CALL offsets or used separate generators. Selecting the function before a single CALL left all 35 later calls outside the native hit count in all five programs, fresh and repeat. Range49 also missed the later calls. At 40 calls this already happens below the caller cap. Investigate the per-offset disable after layout installation and warm layout restoration before changing the budget. Test direct, rebound, alternating and short-lived functions, and measure monomorphic overhead.
