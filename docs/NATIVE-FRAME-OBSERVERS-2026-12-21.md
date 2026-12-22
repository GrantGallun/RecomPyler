# Watch78 · Observer checks at frame reload

December 21, 2026 · Reference [Start77](NATIVE-START-ADMISSION-2026-12-21.md). [Verified release](../.cache/watch78b/final/recompyler-0.2.0-win-amd64.zip) SHA-256 `7285d12f2e861462eda0d2d3f4ed62089d73d9437f1646b59165d4dfb0f18270`. The three-argument experiment in .cache/watch78 is retained for comparison.

## Shared semantics

Every return from a generic Python callback can bring a new trace, event, frame evaluator or edit to visible locals. The [typed emitter](../src/recompyler/ir/typed.py) now generates this check inside the private reload helper. The helper receives the current frame and thread, uses the same locals address calculation as initial entry, and checks current state before reading or taking ownership of any local. It still reads the evaluation breaker and the code instrumentation version atomically. A potentially active observer still requires the slow check. The result is never cached.

Failure returns through the existing rejection path with the frame retaining its locals. Each call site resumes at its own continuation with its own operand stack. Initial entry retains its check. When a frame lacks a shared helper, including wide frames beyond the packed mask or field limit, the same condition still guards inline reload. No admission, JIT, optimization level, launcher or dispatch changes.

The [regression tests](../tests/test_ir_frame_observers.py) install tracing and edit an active local on the first or second callback. They compare the subsequent line events, observed values, callbacks and results with Python, then check a run without tracing. The small frame has two calls to a shared reload with one observer slow path plus the initial check. The wide frame retains all three inline checks. The [independent process probe](../.cache/watch78b/edits.py) covered local line monitoring, wide integers and attempts to delete a live local. CPython rejects deletion with ValueError. After accounting for that in the harness, [all 32 launches](../.cache/watch78b/edits.log) agreed on output and both releases agreed on every entry counter.

## Identical feedback replay

The [replay](../.cache/watch78/replay.py) used the same nine archived snapshots in both packaged runtimes. The [comparison](../.cache/watch78/builtb.log) checked function identities, event positions, loop and helper classifications and which attempts emitted objects. 72 attempts emitted 61 bodies, including 23 with repeated reloads. The measurements below include all 61. A generated site can execute any number of times.

| Measurement | Start77 | Watch78 |
| --- | ---: | ---: |
| Reload calls in unoptimized IR | 140 | 140 |
| Slow observer call sites after optimization | 201 | 87 |
| Atomic load instructions after optimization | 529 | 301 |
| Basic blocks before optimization | 19,800 | 19,344 |
| Object bytes | 1,125,008 | 1,117,920 |
| Emission time including diagnostics, ms | 6,370 | 6,328 |

The [first variant](../.cache/watch78/proof.log) passed an extra locals pointer and totaled 1,120,344 bytes. Deriving the pointer from the frame reduced that by another 2,424 bytes. The net object saving was 0.63%. The large caller chain grew by 3,960 bytes even as DeltaBlue shrank by 7,384 bytes. The timing difference from a single compiler replay is too small for a strong conclusion.

## Process comparisons

[Three rotating orders](../.cache/watch78/tri.log) compared the prior release, the three-argument helper and the selected version. Each used one cold launch and six repeats in a private cache per order. All outputs matched stock. Each row reports medians in milliseconds for Start77 → Watch78. Total includes waiting for descendants after each process.

| Input | Fresh | Initial drain | Repeat | Total |
| --- | ---: | ---: | ---: | ---: |
| DeltaBlue | 41.10 → 41.61 | 2,462.93 → 2,386.14 | 24.49 → 24.44 | 2,658.31 → 2,577.53 |
| Meteor | 97.45 → 93.20 | 1,198.99 → 1,198.07 | 87.26 → 81.23 | 1,837.52 → 1,783.22 |
| Barnes–Hut | 45.97 → 45.56 | 1,945.42 → 1,924.37 | 35.44 → 35.60 | 2,206.07 → 2,185.72 |
| FFT | 38.60 → 37.31 | 868.45 → 846.77 | 27.77 → 27.78 | 1,079.09 → 1,069.27 |
| Long caller | 32.87 → 32.97 | 868.63 → 879.16 | 38.78 → 37.61 | 1,137.88 → 1,145.53 |

The [first callback controls](../.cache/watch78b/resume.log) consumed each callback result and retired the native entry on both builds after 48 attempts and 16 deoptimizations. Treat these as fallback controls. [Three further programs](../.cache/watch78b/active.py) kept all 24,000 attempts active with zero exits on both releases. They varied the callback count and included writes to live frame locals. [Repeat medians](../.cache/watch78b/active.log) over 16 runs were 19.77 → 20.03 ms with two calls and edits, 19.42 → 19.50 ms without edits and 22.98 → 22.79 ms with four calls. Stock took 20.78, 20.69 and 23.12 ms. Bundled Python took 19.29, 18.96 and 21.44 ms. These programs establish coverage, with mixed repeat performance.

After integration the [16-program comparison](../.cache/watch78b/times.log) included stock, bundled Python, Start77 and Watch78. All 89 entry records agreed. The [four alternating orders](../.cache/watch78b/paired.log) on eleven workloads timed a fresh process and three repeats per private cache, then checked output and entry records again.

| Total time over 44 sequences, ms | Start77 | Watch78 |
| --- | ---: | ---: |
| Fresh foreground | 1,806.72 | 1,771.26 |
| Three repeat foregrounds | 4,814.31 | 4,739.63 |
| Drain across all launches | 37,154.04 | 36,608.00 |
| All processes including drain | 43,775.07 | 43,118.89 |

The [aggregate](../.cache/watch78b/results.log) fell 1.50%. DeltaBlue's initial background time went from 2,462.80 to 2,381.12 ms and its repeat median from 25.59 to 25.36 ms. Meteor's repeat median fell from 87.59 to 81.25 ms. Comparable results occurred in both candidate builds. This is a measured process difference and does not isolate machine code placement from the change in generated checks. The long caller's repeat median rose from 36.34 to 37.06 ms. Stock ran the same input in 25.72 ms in the separate 16-program comparison. Further work on generic caller admission is warranted.

[Explicit native controls](../.cache/watch78b/explicit.log) were mixed. The simulation took 31.58 → 31.39 ms fresh and 6.76 → 6.83 ms on repeat. Meteor took 40.97 → 42.03 and 15.81 → 16.15 ms. No improvement is attributed to the separate launcher or worker route.

## Validation and recovery

- [Serial verification against Start77](../.cache/watch78b/audit.log) retained all 159 child → native → reused worker histories, 477 matching outputs, 168 unchanged function records and 114 passing checks. The first worker request still uses a child. [All 37 opcode controls](../.cache/watch78b/verify.log) retained reuse. [Planner comparison](../.cache/watch78b/payloads.log) preserved previous direct plans and refusals.
- [280 variants](../.cache/watch78b/positive.log) matched stock on fresh and isolated repeat launches. The [independent permutation oracle](../.cache/watch78b/oracle.log), two inverted assertions, [six dependency probes](../.cache/watch78b/shadow.log), [eight alias variants](../.cache/watch78b/variants.log) and [loop and mutation probes](../.cache/watch78b/semantics.log) passed.
- Staged and shared tests each passed [105 backend tests](../.cache/watch78b/shared-backend.log), [85 selected typed tests](../.cache/watch78b/shared-lists.log), [38 admission tests](../.cache/watch78b/shared-admission.log) and [1,372 launcher tests](../.cache/watch78b/shared.log). The separate [historical rerun](../.cache/watch78b/historical.log) passed 27 and retained the same 11 failing cases as Start77.
- The [validated patch](../.cache/watch78b/watch.patch) has SHA-256 `7fd2f82d3ea1835e53f2bb23027d3b91b7c136213e4bc6670ef88acc367dc9cb`. Prior [source](../.cache/watch78b/previous.zip) and [generated files](../.cache/watch78b/previous-adapter.zip) are backed up. The [rebuilt adapter and stamp](../.cache/watch78b/refreshed.log) match the new compiler. Use `python -I -B .cache/watch78b/integrate.py --check` and `python -I -B .cache/watch78b/identity.py --shared` to recheck all 316 inputs, the new test, the launcher recipe ABI, the compiler stamp and all three generated files. The [archive comparison](../.cache/watch78b/members.log) checked the rebuilt native libraries after accounting for timestamps and compiler and build identity changes.

## Next work

[Direct typed tracing](../.cache/watch78b/prefix.log) located the early retirement in the control that evaluates `p += cb(x+1)`. The second call at bytecode offset 218 still has a borrowed object on the operand stack. Generic lowering correctly declines to expose this reference across a Python callback. Direct traces recorded 32 exits there. Ordinary addition and a float result also exited. Computing the second result separately or loading the other operand after the call allowed all 66 direct checks through both sites. Reordering user operations is unsafe in general. The variants isolate the lifetime constraint.

Investigate a shared way to preserve the operand's lifetime or decline demonstrably unproductive starts earlier. Keep the existing guard until reference counts, caller local replacement and deletion, callbacks that mutate shared objects, deoptimization, exceptions and finalizer order are covered. Measure the complete path against stock and the prior release. Use [prefix.py](../.cache/watch78b/prefix.py), [resume.py](../.cache/watch78b/resume.py) and [active.py](../.cache/watch78b/active.py) for reproductions. Check whether other released programs encounter the same constraint before extending the policy.
