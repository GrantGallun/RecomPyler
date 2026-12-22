# Recovering the only native layout in a generation

December 20, 2026. Private candidate on [foreground admission](NATIVE-FOREGROUND-ADMISSION-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release. No shared compiler changes or new release build.

## What triggered the change

A [serial process control](../.cache/publishcost/serialempty.py) exposed different cache dependencies for the same successful layout. Foreground publication recorded the layout stamp. The scheduler recorded only the source. When the scheduler produced no typed modules, losing that layout could turn subsequent launches into permanent passthrough until another invalidation.

The [patch](../.cache/publishcost/layout.patch) gives both publishers the same relative layout dependency from the closed staging file. The worker retains it for empty direct packs and checks it before replacing the previous manifest. A changed or missing dependency prevents publication. A lost dependency after publication reopens discovery. A typed module or live Tier-0 monitoring still provides an independent route. Those generations drop only the optional layout dependency and retain source checks. The validated first layout stamp also avoids a second warm file probe. Older manifests retain their existing presence check. This does not retroactively repair old unstamped generations or detect edits that preserve every stamp field.

## Process evidence

The [loss probe](../.cache/publishcost/layoutcase.py) combined a repeated reduction and a sparse generator. Both versions restored 32 native layout hits, with one pending generator in the manifest. Only the probe's own scratch layout was moved aside.

| Version | First launch after loss | Next launch |
| --- | --- | --- |
| [Parent](../.cache/publishcost/lost-stack-662200.log) | Warm passthrough | Warm passthrough |
| [Candidate](../.cache/publishcost/lost-stack-665568.log) | Cold discovery reused the stencil, then published a replacement | 32 layout hits and one reused stencil |

Every process printed 36740, matching stock and bundled Python. A [second variant](../.cache/publishcost/layoutlate.py) truncated the layout and changed the call count to 37. [Recovery](../.cache/publishcost/layoutlate.log) restored all 37 hits. Changing the generator argument from 1000 to 1 kept the 37 hits on that launch and marked only the replacement generation for rediscovery. The following launch staged 2,182 feedback bytes. Outputs 47470 and 101664842 matched both interpreters. The dense job was intentionally left unlaunched. This checks rediscovery up to handoff. Actual typed promotion still needs the packaged test.

## Cost of publishing empty results

These measurements compare the parent **before foreground admission** (stack-595712) and the admission candidate (stack-662200). They predate the recovery patch. Times in milliseconds span each individual process from startup to exit. Each pair used a fresh root per version and a second process on the populated root. The second pair reversed launch order.

| Script and pair | Parent first | Parent scheduler | Parent repeat | Admission first | Admission repeat |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Factory](../.cache/publishcost/serial-empty-663276/results.json) 1 | 80.359 | 103.362 | 45.783 | 78.659 | 41.009 |
| Factory 2 | 77.014 | 87.369 | 40.922 | 78.329 | 36.498 |
| [Nested reduction](../.cache/publishcost/serial-empty-661912/results.json) 1 | 84.451 | 82.693 | 58.640 | 89.245 | 48.533 |
| Nested reduction 2 | 75.862 | 83.649 | 51.375 | 74.135 | 44.190 |

Admission requested zero workers and wrote zero feedback bytes. The parent handed off 1,316 or 1,526 bytes. Both versions matched stock and the bundle, retained warm passthrough for the factory and restored 32 layout hits on the reduction. Single [factory](../.cache/publishcost/serial-empty-factory.log) stock and bundled controls took 30.315 and 92.924 ms. [Reduction](../.cache/publishcost/serial-empty-nested.log) controls took 31.238 and 25.713 ms. Stock was faster than either foreground on these tiny cases.

All probes used one idle-priority core, the existing bundled runtime with private Python sources and JIT off. The adapter recorded the launch request. A separate isolated process then executed the real scheduler after foreground exit, with compiler subprocesses and LLVM excluded. Its cost includes bootstrap. Normal asynchronous overlap and background drain were not measured. First-exit changes were mixed. Two pairs cannot establish a whole-process speedup.

## Reproduction and remaining work

The [manifest](../.cache/publishcost/layout.json) pins admission.patch and the four input or output paths. SHA-256 of layout.patch is `4e373878738844ea028b74ab3c0a44fdc192940d68ddecaa2e077eaf86ce5edd`. The [isolated replay](../.cache/publishcost/layoutstack.py) checked twelve patches and all 32 final file hashes and Python syntax in stack-665568. Keep Whole 46 with its correctness review. The [focused run](../.cache/publishcost/layout-stack-tests.log) passed 51 tests, including seven new controls, with four fork-only checks skipped. Typed publication in the optional hint test uses a simulated successful compiler.

After gaming limits lift, reconcile claims and recheck TrainReach hashes. Build matching identities serially. Exercise actual typed and monitored generations, optional hint loss, late promotion and concurrent publication. Compare stock, bundled, prior and integrated cold and repeat launches. Record worker starts, background drain, native completions and residency separately.
