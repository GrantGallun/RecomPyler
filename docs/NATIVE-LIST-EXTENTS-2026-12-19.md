# Keeping a list traversal and its trained caller

December 19, 2026 · Windows x64 · CPython 3.14.4

[Listexit](../.cache/listexit/final/recompyler-0.2.0-win-amd64.zip) follows [rowfeed](NATIVE-ROW-FEEDBACK-2026-12-19.md). ZIP SHA-256 `a007f0f4243b59845ee36984694b3739c0464b129c2d719e6af32c9b708d56b8`.

## Two different sources of lost work

In a [timed copy](../.cache/phasecheck/phases.py) of the word-count program, the prepared rowfeed process took 0.90 ms to build the input and 10.31 ms to process dictionaries. Stock Python took 1.98 and 10.05 ms. The [cold trace](../.cache/phasecheck/out) recorded five native loop completions. Only the trained caller's input loop survived into the next process. The object loop did not generate training feedback and five calls were below the normal restoration limit of 16.

The [first candidate](../.cache/objectloop/trials.log) retained every completed object loop with a shared recipe and a recorded backedge. A single large call in an independent pricing program lost 0.93 ms through exit and the short control lost 1.67 ms. The [word-count trace](../.cache/objectloop/base-objectloop-stats.log) restored all five dictionary traversals but showed zero attempts at the trained backedge. Registering a local CALL probe on the wrapper disabled that earlier entry.

## Shared observations and guarded restoration

The [plan](../src/recompyler/_stencil_ops.py) reuses the range observation record to select an exact list argument read by a sequence loop. The [runtime](../src/recompyler/ir/_typed_stencil_rt.h) uses the length captured at entry and updates signed extrema on completion. The minimum describes available input. It can exceed actual work when a loop exits early. No Python length method runs during sampling.

[Training](../src/recompyler/_run_training.py) keeps an otherwise untrained object loop with a staged recipe after at least two native completions when every sampled list contained at least the backedge budget of 1,024 elements. The existing threshold still admits smaller frequently called helpers and still governs bypassing discovery entirely. A short first or last completion blocks the new shortcut. These counts affect delivery only. All execution guards remain active.

The [warm runner](../src/_recompyler_run.py) can now restore a known global before entering a wrapper in a trained module. It requires a single target, matching file and code location, a name used by the wrapper, a string-keyed dictionary, an exact Python function sharing that dictionary and a validated shared recipe. A miss keeps live call monitoring. This avoids speculative compilation. It cannot guarantee that the branch executes or that a later binding still points to the same function. Report native completions separately from successful installations.

## Prepared whole processes

[Focused trials](../.cache/listexit/trials.py) used fresh processes, 12 interleaved rounds per input and a separate diagnostic launch for each release. The larger input changed the key population, order, length and number of calls. The independent program charges each distinct key only once. All outputs matched stock. Values are [median milliseconds through exit](../.cache/listexit/trials.log). Savings use paired differences against rowfeed.

| Input | Stock | Bundled | Rowfeed | Listexit | Savings | Wins |
|---|---:|---:|---:|---:|---:|---:|
| Word count | 29.14 | 28.84 | 31.86 | 27.86 | 4.35 | 12/12 |
| Larger variant | 41.11 | 43.03 | 41.97 | 35.78 | 6.46 | 10/12 |
| Larger variant in script | 41.25 | 42.67 | 36.74 | 36.59 | −0.51 | 5/12 |
| Four pricing calls | 27.92 | 29.44 | 30.73 | 28.83 | 1.62 | 9/12 |
| One pricing call | 21.11 | 21.28 | 23.51 | 23.01 | 0.52 | 9/12 |
| One pricing call in script | 19.98 | 20.37 | 21.78 | 21.85 | 0.15 | 6/12 |
| Short control | 17.87 | 17.59 | 18.36 | 18.54 | −0.36 | 5/12 |

The [final trace](../.cache/listexit/base-listexit-stats.log) has one trained completion and five restored loop completions. The single-call controls retain ordinary admission. On the 12-program [matched panel](../.cache/listexit/matched.log) the word-count process fell from 33.13 to 29.89 ms. This was the one newly recovered site. The geometric means through exit were 1.017× rowfeed, 3.537× stock and 3.568× bundled Python across eight prepared rounds. One cold preparation per program left 6.39 seconds of post-exit waiting across the panel versus 6.51 seconds previously.

## Measuring direct restoration without changing policy

Two more programs completed only one native call. Both found the recipe again during discovery. One used the Tier 0 marker and the other reentered cold discovery. The first [cache-copy experiment](../.cache/listexit/paths.log) was unsuitable because moving a local record changed its directory binding. The [corrected diagnostic](../.cache/listexit/fair.py) prepared two separate caches in place. It supplied only the known layout path in one cache, confirmed a recipe hit on both paths and rotated those processes with both plain interpreters for 20 rounds. The experiment assumes the caller is known in advance.

| Case | Normal median ms | Direct median ms | Paired saving ms | Direct wins |
|---|---:|---:|---:|---:|
| Imported records | 21.26 | 21.18 | 0.294 | 13/20 |
| Script records | 19.48 | 19.11 | 0.574 | 14/20 |
| Imported memoization | 25.66 | 25.14 | 0.784 | 15/20 |
| Script memoization | 25.24 | 25.56 | 0.743 | 13/20 |

The [measurements](../.cache/listexit/fair.log) give a small potential saving. In the last case the independent medians and paired median differ in sign. Keep later promotion available for changed inputs. Applying this shortcut unconditionally would hide other hot calls.

## Verification

The [serial audit](../.cache/listexit/audit.log) matched 477 outputs, 168 function records and 114 checks. All 98 resident programs kept [identical plans](../.cache/listexit/payloads.log). The other 61 still launched Python children. The [standard compute runner](../.cache/listexit/compute.log) measured 3.48× stock through exit over four prepared pairs. Memoization lacked a ready pack at the start of repeats. The [matched runner](../.cache/listexit/matched.py) provides the comparison with both Python controls and rowfeed.

Passed [243 native and manifest tests](../.cache/listexit/focused.log), [39 CLI tests](../.cache/listexit/typed.log), [32 packing and related tests](../.cache/listexit/packing.log), [eight list-length cases](../.cache/listexit/object.log) and [one trained-wrapper regression](../.cache/listexit/global7.log). The first test fixture for the wrapper produced no trained entry. The final fixture exercises both the trained backedge and three restored calls. It checks rebinding and a namespace with non-string keys.

The [independent runner](../.cache/listexit/variants.log) checked 32 dispatch and fallback cases. A [separate replay](../.cache/listexit/callbacks.py) made [52 comparisons](../.cache/listexit/callbacks.log) with stock across both releases. It moved the list from first to third position, switched to a tuple, varied dictionary types and values, changed the function before and during its caller and exercised errors. Custom lookups ran 200,000 times. A restored recipe that rejected an input counted zero native completions for that loop.

The [final archive comparison](../.cache/listexit/final-files.log) checked the ZIP, unpacked runtime and checkout including the C header. Use one job at a time. Rebuild with `python -I -B tools/build_release.py --out-dir .cache/<new>/final` before testing the fork. Use `python -I -B tools/kernel_lab/verify_native_release.py --serial --baseline .cache/listexit --candidate .cache/<new>`. Preserve all earlier release directories.

## External applications

The [first order](../.cache/listexit/paired.log) and [reverse order](../.cache/listexit/reverse.log) agreed on outputs, streams, exit status and generated files across 648 process observations. The [combined results](../.cache/listexit/combined.log) use per-program medians over 12 rounds. Ratios above one favor listexit.

| Reference | Empty cache | Prepared cache |
|---|---:|---:|
| Stock | 0.883× | 0.959× |
| Plain bundled Python | 0.880× | 0.957× |
| Rowfeed | 0.992× | 0.997× |

The exploratory 95% intervals from resampling nine programs were 0.975–1.007× cold and 0.976–1.020× prepared against rowfeed. There is no clear general improvement. Waiting for descendants after 108 cold exits totaled 76.31 seconds against 75.84 seconds previously. Four programs accounted for almost all of it. The tree example alone used 31.51 seconds.

## Next target

The [tree trace](../.cache/listexit/profile/native.log) counted 104,525 completions, 72 deoptimizations and three retired entries. The [first screen](../.cache/listexit/omit.log) used the existing scoped tuning trials to omit each function separately. No bypass marker was written. The [follow-up](../.cache/listexit/balanced.log) rotated and reversed six configurations over 24 rounds with a separately prepared pack. Omitting just the recursive builder won 17 pairs and saved 8.66 ms at the paired median. Omitting all entries won 18 pairs and saved 7.83 ms. Bypassing the whole pack won 19 and saved 13.73 ms. Omitting just the small arithmetic helper won 13. Timings varied and these effects overlap.

The [builder omission](../.cache/listexit/balanced/omit1.log) preserved the [full pack's](../.cache/listexit/balanced/native.log) total completion count. The helper received 15,950 more attempts. Separate direct execution from native calls inside a Python caller. Measure frame materialization, object creation, keyword calls and repeated callback exits on independent recursive and nonrecursive variants. Also isolate the runtime effect of an open pack with zero registered entries. Its diagnostic delivery time was below 0.5 ms. In a [direct comparison](../.cache/listexit/empty.log) from the same runs, bypass won 16 of 24 pairs by a median of 5.82 ms. Measure watcher, import and shutdown costs independently. Do not derive a blanket exclusion from this application.

