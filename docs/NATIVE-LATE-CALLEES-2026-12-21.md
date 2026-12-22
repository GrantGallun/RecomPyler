# Late discovery of script functions

December 21, 2026 · Late52c · Windows x64 · [Edge51b baseline](NATIVE-BRANCH-CALLEES-2026-12-21.md)

## Problem and mechanism

A caller can select a function indirectly after a successful CALL site has been disabled. A populated cache can also retire the caller as soon as it has found all previously known functions. In the [baseline tests](../.cache/edge51b/late52baseline.log), the first run used one function. When only the first 85 of the next 150 calls reached that function, native execution stopped at 85. An indexed switch on a fresh launch stopped at 90 of 180.

[Training](../src/recompyler/_run_training.py) and [warm delivery](../src/_recompyler_run.py) share a local observer. When a module loop or generator caller has a forward join or a subscript before an ordinary call, the observer checks at most the first 128 module constants and arms at most 16 eligible single-argument script functions. It uses the existing loop screen and excludes functions with free variables or exception tables. The bytecode hint only schedules observation. It does not establish callable identity.

Each candidate gets one local Python start observation. Entry cancels the observation and checks the caller code without retaining a frame or user argument. If the caller is eligible, its next CALL supplies the live function. Cold discovery still respects the existing caller budget. The warm path requires an active shared cache and no trained native function pack. It considers an extra target only after the observed start from the same caller, an unchanged import hook and an exact list, tuple or range meeting the shared 1,024-element scheduling threshold. The normal recipe loader, compiler, native guards and successful-use publication still decide what can run and be reused. This does not replace the existing layout manifest. A newly discovered function can reuse its recipe on subsequent launches but still pays one Python call per launch.

The first [Late52 comparison](../.cache/late52/direct.log) used a nested-generator test. It missed direct sums, explicit loops and repeated sums which the compiler already supported. Late52c uses the same structural filter as ordinary discovery. In the [revised comparisons](../.cache/late52c/direct.log), each of those three cases rose from 50 to 129 native calls out of 130 after a change. The next launch reused both recipes. The early-exit any case still completed only 50 natively. The original timing driver referenced the wide-input selector before assignment and failed in stock Python. All measurements below come from a fresh run with the corrected driver.

## Helper dependencies

Late52b passed the serial application audit, but the [integrated tests](../.cache/late52b/shared.log) found a private list program that never published a cache. [Reproduction](../.cache/late52b/private.log) showed zero completions on Late52b and one on Edge51b. After checking its patch and source hashes, the integrator reversed just that change and verified the previous source baseline.

The late observer had put a local start event on a helper. A compiled caller relies on the helper's code, defaults and absence of monitoring. Its guard correctly refused native execution. [Late52c](../src/recompyler/ir/_typed_stencil_rt.h) exposes the recorded helper code identities across primary and alternate layouts. Discovery removes its pending observations of those helpers before the entry runs. The native guard still applies. Module-level observation also requires a loop. A subscript in straight-line module setup alone does not qualify.

A [controlled test](../.cache/late52c/helper.py) observed a protected score helper. With protection omitted, the caller completed 19/20 times. With protection it [completed 20/20](../.cache/late52c/helper.log) with identical output. The [original private-list case](../.cache/late52c/private.log) published again. The [new tests](../tests/test_late_callee_entry.py) cover the helper case, newly seen functions, non-generator reductions, one-shot inputs, a user iterator and an import hook. The isolated stage [passed 490 checks](../.cache/late52c/staged.log), with one concurrent-trainer test excluded to keep jobs serial.

The [earlier switch examples](../.cache/late52c/late.log) retained their completions. In the [changing cache case](../.cache/late52c/holdouts.log) the five launches recorded 150, 149, 149, 149 and 150 successful native calls, previously 150, 90, 90, 0 and 150. [Indexed selection](../.cache/late52c/cases.log) reached 159/160, previously 80/160. [144 further launches](../.cache/late52c/verify_more.log) matched Python across changing function code, custom lookups, division errors, changing operand types, early exits and a larger group of interleaved functions. The custom lookup and 25-function group gained no additional native completions.

## Whole-process comparison

The [driver](../.cache/late52c/switch.py) uses a fresh launch, two launches with the same changed selection and one return to the original input. Each configuration has its own cache. Eight rotated orders including reversals cover stock Python, the bundled runtime, Edge51b and Late52c. [1,408 timed launches](../.cache/late52c/switch.log) include controls. Times below are geometric means of per-program medians in milliseconds across four workloads with conditional selection, tuple lookup, dictionary lookup and module-level dispatch.

| Foreground phase | Stock | Bundled | Edge51b | Late52c |
| --- | ---: | ---: | ---: | ---: |
| Fresh | 44.05 | 45.19 | 22.05 | 21.92 |
| First changed selection | 44.14 | 42.87 | 32.64 | 21.05 |
| Same selection again | 42.89 | 41.94 | 33.17 | 17.38 |
| Original input again | 44.24 | 42.14 | 16.63 | 16.47 |
| Four launches including drain | 175.72 | 174.70 | 104.96 | 78.26 |

All 32 comparisons with Edge51b favored Late52c for each changed phase and the complete sequence. Additional time through process-tree completion after the first change was about 0.03 ms on both. The complete sequence improved by 1.34×. The fresh difference is inconclusive at 15 wins out of 32. Three small, one-off or wide controls rose from 73.67 to 74.09 ms over four launches. The fixed-input group includes the computed selector that now completes 159/160 calls natively. That group's gain does not imply a benefit for direct calls. An untaken arm rose from 16.59 to 17.87 ms on the first repeat. The alternating case slowed from 17.13 to 17.91 ms on the next repeat.

## Release evidence

[Portable ZIP](../.cache/late52c/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `2755324cc10fc2319c6f8d8e1bd13a58a06ac9112a4a3b9736c49a7152fc5270`. [Build and isolation](../.cache/late52c/build.log), [source state](../.cache/late52c/source-state.json) and [evidence check](../.cache/late52c/evidence.log) cover 2,282 archive members, 420 counter launches and the full timing sequence. The 28 extra files after testing were bytecode generated outside the archive. The [serial comparison](../.cache/late52c/audit.log) against Edge51b on the pinned parity-1215 fixtures matched 477 application outputs, 168 function records and 114 checks. All [37 opcode reuse controls](../.cache/late52c/opcodes.json) held. Worker residency stayed at 151/159. This improves hosted delivery. All eight applications that previously needed child processes still took that route.

[Integration](../.cache/late52c/integrate.py) confirmed the source baseline and [patch](../.cache/late52c/late.patch) SHA-256 `29808843637d21e759f9ce00bd68b14aa50e36197129dfd772b171198c6438bd`, saved [previous files](../.cache/late52c/previous.zip), and [verified](../.cache/late52c/applied.log) the three changed source files and new test against the stage with all 302 release inputs checked. The [shared adapter build](../.cache/late52c/shared-adapter.log) and [stamp check](../.cache/late52c/stamp.log) verified the shared binary against its own provider and compiler inputs. The release was built in rp-late52c.

## Verification after integration

The [shared checkout](../.cache/late52c/shared-inputs.json) [passed 490 checks](../.cache/late52c/shared.log) with the same concurrent test excluded. All outputs agreed across [256 portable launches](../.cache/late52c/post.log) and [256 launches comparing source trees and Python controls](../.cache/late52c/sharedtime.log). The [source driver](../.cache/late52c/sharedtime.py) checks each source manifest, uses the same bundled Python with bytecode writes disabled and verifies the paths of the training module and adapter. Each cell is the median foreground time in ms from Edge51b to Late52c.

| Selection | Portable first change | Portable repeat | Source first change | Source repeat |
| --- | ---: | ---: | ---: | ---: |
| Conditional | 34.08 → 20.51 | 28.95 → 17.17 | 49.60 → 115.28 | 42.03 → 25.98 |
| Tuple lookup | 48.34 → 22.79 | 50.83 → 19.38 | 63.68 → 112.23 | 55.66 → 25.41 |
| Dictionary lookup | 31.28 → 22.95 | 32.51 → 18.56 | 49.14 → 114.35 | 41.26 → 25.10 |
| Module dispatch | 30.70 → 21.18 | 30.30 → 17.24 | 51.18 → 113.95 | 43.44 → 27.29 |

The first changed launch was slower in all four source comparisons. The [import profile](../.cache/late52c/imports.log) shows 69.57 ms spent importing `recompyler._stencil_compile` for the conditional case, including 66.47 ms in the module itself. Edge51b completed 64 calls natively and skipped that import. Late52c completed 159 with one reused recipe. The next launch reused two recipes, completed 159 calls natively and skipped the compiler import.

A [separate diagnostic](../.cache/late52c/bytecode_probe.py) redirected all bytecode lookup to temporary directories, comparing empty directories with directories containing only the precompiled compiler module. All 60 candidate and baseline outputs matched stock. With this different cache setup, the [first changed launch](../.cache/late52c/bytecode_probe.log) fell from 139.83 to 74.73 ms on Late52c and from 62.16 to 61.66 ms on Edge51b. Each figure uses four unprofiled launches. The extra profiled run showed compiler self time falling from 78.99 to 1.69 ms. Bytecode explains much of the source cost. A first-time compile still costs more than the old partial native path in this test. The probe changes no installation or cache policy.

## Remaining work

Measure discovery after the first candidate call has already been consumed by an unrelated caller. Keep small and one-off costs visible. A separate priority is to classify the eight remaining child routes on this release, starting with context-sensitive decimal arithmetic, unbounded integer arithmetic and recursive traversal. Count each as resident only after process routing and output have both been verified.
