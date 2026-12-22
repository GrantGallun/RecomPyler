# Pay80 · When to start background training

December 21, 2026. The [Windows x64 release](../.cache/pay80c/final/recompyler-0.2.0-win-amd64.zip) has SHA-256 `f7078c15610606742103f991369a783b21e834b15459ab2139a67c22b15e8862`. Compare with [Prefix79](NATIVE-CALLBACK-PREFIX-2026-12-21.md). The change concerns ordinary automatic launches. It keeps the explicit native launcher opt-in. Ordinary scripts still use Python.

## What the trainer contributes

A direct comparison with stock Python conflates discovery, reusable layouts and background compilation. Two private launchers isolated these costs. Both have the normal foreground optimizer. Each row below shows the repeat median in ms over eight rotating runs after a fresh process. Each diagnostic had its own Prefix79 comparison. All timed processes had statistics off and matched stock stdout. The launcher embeds startup modules, so the first disk-only experiment still trained. Discard `skip.log`. The [corrected control](../.cache/pay80/skip_frozen.log) rebuilt the launcher, verified the suppressed launch in a separate trace and kept collecting new feedback. The [second control](../.cache/pay80/plain_frozen.log) published the existing foreground route with no trained functions. This experiment could close discovery and is unsuitable for deployment.

| Program | Prefix79 | Rediscover each time | Prefix79 in second test | Reuse foreground route |
| --- | ---: | ---: | ---: | ---: |
| Long caller | 35.95 | 28.33 | 35.09 | 25.17 |
| Arithmetic call graph | 13.78 | 27.76 | 13.76 | 23.76 |
| SciMark FFT | 27.79 | 32.89 | 27.85 | 32.21 |
| DeltaBlue | 24.75 | 33.33 | 24.91 | 22.55 |
| Barnes–Hut | 34.88 | 40.15 | 34.75 | 32.92 |

The last two already have working native loops before background training. Both have large [snapshots](../.cache/pay80/read.log). Their observed functions account for 9,986 and 6,674 bytes of bytecode. The arithmetic graph has 390. A blanket decision to stop training loses useful arithmetic speedups. Repeating discovery instead of restoring a provisional layout also raises costs on the two large applications.

The [first policy](../.cache/pay80/trial1_frozen.log) accumulated execution time on disk until a large profile earned a training pass. It repeated too much discovery. The [second](../.cache/pay80/trial2_series.log) tried temporary reuse with or without an accelerated layout. An [independent arithmetic program](../.cache/pay80/trial2_unseen.log) went from 22.86 to 37.96 ms per repeat. Discard both. The [first layout-only comparison](../.cache/pay80/unseen.log) kept all four independent arithmetic, loop, object and mixed programs eligible immediately. The arithmetic median was 23.04 ms against 22.89 ms for Prefix79.

## Temporary layout contract

[Training](../src/recompyler/_run_training.py) can postpone a large initial job only in automatic mode when an actual layout reached the existing 16-completion threshold, no separate monitoring is required, the built-in import function is unchanged and the regular foreground checks would have sent a job to the compiler. The filter excludes retraining, generator watches, cold generators and observed generator, coroutine or async generator entries. An observed function with no names and room for two operands on its stack vetoes deferral for the whole snapshot. This preserves local computations that can use a trained entry independently of an accelerated peer. A job must exceed the existing 2,304-byte single-function budget across observed bodies. Unobserved peers do not count. A run reaching the 250 ms automatic JIT delay trains immediately.

For shorter work, use the number of observed run durations fitting into one JIT interval per bytecode budget, rounded down and capped at 16 additional launches. This is a scheduling estimate. It does not measure hot-path CPU time or predict an exact compilation cost. The application still runs and produces output each time.

[Ordinary startup](../src/_recompyler_run.py) recognizes an eighth manifest field only for this temporary layout. It contains the existing tuning key for arguments, working directory and relevant environment settings, and the remaining reuse count. This record cannot authorize a trained module. The reader validates the original seven fields including the closed layout, script and dependencies, acquires the existing build lease, rechecks the exact record, then spends one use by atomic replacement. A changed record cannot overwrite a concurrent publisher. Explicit modes, workers and offline tuning see no trained pack. Missing or changed inputs, lease contention and expired uses leave discovery available. An expired or mismatched record cannot renew itself on that run. An argument change triggers rediscovery even if the program ignores the argument. Data read by the application outside this key may change without reopening discovery immediately. Normal runtime guards still apply.

[Initial layout-only process checks](../.cache/pay80/promotion.log) paired a linked traversal with separate object and arithmetic jobs before the local computation check was added. Each fresh launch observed 40 completions, then the layout handled the same 40 operations on each matching repeat. Expiration led to full training on launch 18. A changed argument or an explicit `RECOMPYLER_JIT=0` setting on launch two went straight back to discovery and background training. That setting disables synchronous JIT. Every result agreed with stock. The final release immediately trains the arithmetic job. [Regression tests](../tests/test_run_training_value.py) cover lease contention, stale source, dependency and layout stamps, a competing generation, invalid records, the size and duration boundaries and a real later promotion.

## Corrections before release

The [initial layout-only candidate](../.cache/pay80/stable.log) still deferred an unrelated arithmetic workload when the same script happened to complete a linked traversal. Across twenty launches that cost 1,557.56 ms against 1,315.57 ms for Prefix79. The local computation check addresses this regression. It is intentionally conservative. A body using global names could still be profitable, and a local body may be too cheap to repay training.

A second issue involved [offline calibration](../src/recompyler/_run_tuning.py). It needs trained entries before it compares native and bypass timings. With a fresh cache the temporary layout could prevent the setup run from ever producing those entries. With a matching provisional record setup could spend a use without training. A private setup flag now prevents both outcomes. The runner consumes it before executing the script. The [intermediate build](../.cache/pay80b/stage-admission.log) used the trial selector to signal setup and failed the source-change simulation. Keep that test unchanged. The final build uses a separate setup flag and checks that neither flag reaches script code.

The [packaged tuning check](../.cache/pay80c/tunecheck.log) completed five comparison pairs on each of a fresh cache, a temporary layout, an expired temporary layout and a source edit after temporary publication. Each generation contained trained functions and each final output agreed with stock. Calibration chose passthrough for this input in all four cases.

## Unchanged arguments through expiration

[Four rotating orders](../.cache/pay80c/stable.py) ran each program twenty times with its own private cache per implementation and order. All foreground launches had statistics disabled. The driver checked exact stdout digests and read the resulting manifest after each process tree finished. The two independent programs pair a linked traversal with 24 object methods or 24 arithmetic helpers. Each timed sequence begins cold. Values below are the [median cumulative times](../.cache/pay80c/stable.log) in ms, including all descendant drain.

| Program | Stock, 9 | Bundled, 9 | Prefix79, 9 | Pay80, 9 | Prefix79, 20 | Pay80, 20 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| DeltaBlue | 233.65 | 225.09 | 2,536.63 | 218.69 | 2,804.74 | 2,777.52 |
| Barnes–Hut | 314.54 | 301.77 | 2,216.38 | 309.13 | 2,598.45 | 2,601.69 |
| [Object methods](../.cache/pay80c/objects-layout.py) | 227.99 | 211.52 | 483.63 | 231.32 | 767.12 | 762.78 |
| [Arithmetic helpers](../.cache/pay80c/scalar-layout.py) | 348.06 | 329.55 | 1,039.18 | 1,041.89 | 1,309.43 | 1,310.62 |

The first three jobs trained on launch 18 in every order. Median fresh foreground against Prefix79 fell from 41.47 to 37.84 ms on DeltaBlue, 44.98 to 41.80 ms on Barnes–Hut and 31.99 to 28.24 ms on the object methods. Median foreground over launches 2–4 fell from 24.74 to 22.58, 35.79 to 33.16 and 26.08 to 25.34 ms respectively. The arithmetic job trained on launch one in every order. Its early repeat median was 24.74 ms versus 25.11 ms on Prefix79.

[Summing all sixteen sequences](../.cache/pay80c/stable.json), Pay80 spent 4.017 s in the foreground and 3.192 s draining through launch nine. Prefix79 spent 4.239 s and 20.893 s. After twenty launches, Pay80’s combined time was 29.778 s against 29.948 s on Prefix79, 9.972 s on stock and 9.502 s on bundled Python. Deferral helps if the sequence ends early. The compilation bill returns when training runs. After promotion, DeltaBlue’s median foreground across launches 19–20 rose from 24.11 to 26.16 ms, and Barnes–Hut’s rose from 34.68 to 37.18 ms. The small sample cannot establish a durable improvement after training.

## Changed arguments

The [16-program timing data](../.cache/pay80c/times.json) use one fresh launch and eight repeats per implementation, rotating repeat order. The first invocation uses an argument of 0 or 7. Later ones use 13000. For each launch add field 0 for foreground and field 2 for the additional wait for descendants. These totals in milliseconds include the first repeat after the argument change.

| Implementation | First foreground | Repeat foregrounds | Drain on all launches | Total |
| --- | ---: | ---: | ---: | ---: |
| Stock | 596.13 | 4,680.60 | 4.45 | 5,281.18 |
| Bundled | 577.60 | 4,460.48 | 4.43 | 5,042.51 |
| Prefix79 | 638.55 | 4,347.66 | 10,081.28 | 15,067.49 |
| Pay80 | 633.69 | 4,345.83 | 10,061.15 | 15,040.67 |

The totals are effectively unchanged. DeltaBlue's background work went from 2,298 ms on the first process to 2,287 ms on the second. Barnes–Hut moved 1,903 ms to the second process. The [timing report](../.cache/pay80c/report.log) checks outputs, 84 entry sites and their completion counts. For Barnes–Hut one exit moved from `QuadTree.insert` to `QuadTree.subdivide`, leaving each function's completion count unchanged. [Repeated checks on the initial candidate](../.cache/pay80/attribution.log) reproduced the same distribution over four fresh cache pairs. We have not isolated the underlying change in training feedback.

The [44 alternating pairs](../.cache/pay80c/paired.log) across eleven programs each used a fresh process and three repeats, with the same change of argument. [Integrated measurements](../.cache/pay80c/post.json) show first foreground totals of 1,783.20 → 1,754.04 ms and repeat foreground totals of 4,711.59 → 4,802.11 ms. Total elapsed with drain rose from 42,315.65 to 42,427.97 ms (+0.27%). DeltaBlue’s repeat median rose from 24.78 to 28.74 ms and Barnes–Hut’s from 35.20 to 38.69 ms. Foreground discovery runs again on the first changed input. This cost is one reason to keep the temporary route restricted to jobs with an already useful layout.

## Verification and recovery

- [Serial worker verification](../.cache/pay80c/audit.log) against Prefix79 with [the original fixtures](../.cache/parity-1215/fixtures) preserved all 159 child → native → reused histories, 477 outputs, 168 function records and 114 checks. [Verification](../.cache/pay80c/verify.log) retained all 37 opcode controls and checked the 2,305 extracted archive members. [Planner output](../.cache/pay80c/payloads.log) was unchanged.
- [280 variants](../.cache/pay80c/positive.log) on fresh and isolated cached launches, [permutation and inverted assertion controls](../.cache/pay80c/oracle.log), [six dependency probes](../.cache/pay80c/shadow.log), [eight alias controls](../.cache/pay80c/variants.log) and [loop and mutation checks](../.cache/pay80c/semantics.log) passed. The [four explicit native controls](../.cache/pay80c/explicit.log) exercised a separate execution path. No explicit-mode improvement is claimed here.
- Both checkouts passed [84 admission, cache, source and tuning tests](../.cache/pay80c/shared-admission.log), [31 training and CLI tests](../.cache/pay80c/shared-training.log) and [1,372 launcher tests](../.cache/pay80c/shared.log). The [historical rerun](../.cache/pay80c/historical.log) still has 27 passes and the same 11 failures as Prefix79. These include cold recovery, monitoring and loop lifetime tests. This is a selected validation run.
- The working tree is ahead of historical HEAD `9e14059ab316e4c38e80641c87c687e642a62602` without a new commit. The [initial patch](../.cache/pay80/pay.patch) has SHA-256 `244513e18dde5147da46bb9bb072e48bb218f5c43b0836031b4ac226570bca15`. [Earlier source](../.cache/pay80/previous.zip) and [earlier generated files](../.cache/pay80/previous-adapter.zip) were backed up. The [follow-up](../.cache/pay80c/followup.patch) has SHA-256 `8a68843ac84d8a18efe6f4a7cd79e19db1080ee9531ba57cd6b96304706270b7`. Its [source and test backup](../.cache/pay80c/previous.zip) and [adapter backup](../.cache/pay80c/previous-adapter.zip) correspond to the intermediate Pay80 tree.
- Use `python -I -B .cache/pay80c/integrate.py --check` and `python -I -B .cache/pay80c/identity.py --shared` to verify the 316 release inputs, test, compiler stamp, recipe ABI and [three refreshed files](../.cache/pay80c/refreshed.log). The [archive comparison](../.cache/pay80c/members.log) accounts for regenerated timestamps and compiler identities. Use only the final `.cache/pay80c/final` release.

## Next work

Reduce work inside the trainer after promotion. The [long caller](../.cache/chain74/long.py) remains a useful negative control. The ordinary compiler can install many successful entries while adding time to each repeat. Compare saved feedback for individual entries and their callees with the full module, identify expensive objects whose removal also speeds up execution, then check whether shared eligibility analysis can avoid generating them. Keep numeric call graphs, separate scalar helpers, changing arguments and later hot loops as independent controls. Track the first changed-input run and the total through promotion. Extending the postponement window would not address these costs.
