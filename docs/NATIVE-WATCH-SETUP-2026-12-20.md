# Warm generator watch setup, December 20

**Isolated experiment.** The [first hot handoff](NATIVE-FIRST-HOT-HANDOFF-2026-12-20.md) introduced extra work on sparse repeats. The [initial profile](../.cache/publishcost/watchprofile-factory-stack-664056.log) attributed 1.6–2.0 ms to importing two modules during watch setup. The runner needed one of them solely to traverse code constants. Removing that import reduced setup time on the factory probe. Both measured whole-process repeats were slower, so the change remains under review.

## Shared traversal

The [patch](../.cache/publishcost/watchsetup.patch) places the iterative walker in the already loaded package and preserves the discovery module's export. Training and promotion use the same prebound snapshot default. Layout and generator callbacks retain the walker they saw at setup. Application import hooks do not need to resolve it at shutdown.

Normal discovery visits exact code constants in depth-first order, includes the root and repeated references, and prunes entire subtrees selected by the existing 0x180 mask. Generator watches scan every scope to detect ambiguous keys, including peers under a pruned parent. They still require the generator flag and matching filename. The typed loaders have different path and flag policies and remain unchanged.

## Measurements

The [probe](../.cache/publishcost/watchsetupcase.py) precompiled both overlays including the package initializer, used separate caches and launched the TrainReach interpreter with JIT off. Each sequence ran sizes 3, 3, two instrumented repeats of 3, then 128. All outputs matched stock and bundled controls. Each ordinary process column is one observation in milliseconds. Watch setup measures the registration call within each instrumented repeat. It excludes the later script traversal, exit work and package initialization.

| Case | First small | Repeat small | First dense | Watch setup, two observations |
| --- | ---: | ---: | ---: | ---: |
| [Factory parent](../.cache/publishcost/watchsetupcase-factory-stack-664056.log) | 53.855 | 33.063 | 36.644 | 2.327, 2.128 |
| [Factory candidate](../.cache/publishcost/watchsetupcase-factory-stack-664552.log) | 112.136 | 37.998 | 40.704 | 0.860, 0.969 |
| [Layout parent](../.cache/publishcost/watchsetupcase-layout-stack-664056.log) | 58.143 | 39.893 | 35.438 | 0.845, 1.016 |
| [Layout candidate](../.cache/publishcost/watchsetupcase-layout-stack-664552.log) | 58.521 | 49.801 | 57.312 | 1.055, 1.518 |

The factory no longer imported discovery during registration. Loading feedback still cost 0.795 and 0.897 ms. Layout restoration needs additional indexed helpers and retained the discovery import. Both versions retained 35 layout hits and copied the validated layout bytes. Both staged the same resume location at offset 112 on the first dense launch. Feedback sizes remained 1,867 and 1,913 bytes respectively. The [short expression](../.cache/publishcost/watchsetupcase-short-stack-664552.log) left no watch, marker or training task.

One idle-priority core during gaming produced substantial process variance. The parent factory instrumented runs alone ranged from 41 to 76 ms. These observations establish a removed import and show no whole-process win. The harness intercepted the compiler launch and checked admission against real worker and entry predicates. It measured neither actual typed compilation nor drain, native completion or residency.

## Checkpoint and decision

[Manifest](../.cache/publishcost/watchsetup.json) follows promote.patch. SHA-256 of watchsetup.patch is `7c4d04662b1c421c99cbf094d160d1889ab84778d3ecfbeff1db90a3d41cfb80`. [Replay](../.cache/publishcost/watchsetupstack.py) applied 18 patches to disposable inputs, checked 40 final file hashes and compiled Python syntax in stack-664552. The [focused suite](../.cache/publishcost/watchsetuptests.py) recorded [111 passes and six skips](../.cache/publishcost/watchsetup-stack-664552-tests.log). New checks cover traversal order, scope masks, duplicate keys in hidden scopes, import isolation and layout callback rebinding.

Before adoption, compare the frozen parent and candidate with alternating process order on an idle machine. Include scripts without watches since moving the helper to the package affects all imports. Measure large sibling sets, sparse repeats and the first useful native completion after growth. Keep the fallback marker and resolve required helpers before application code. A frozen build may make the avoided import too small to justify the extra startup and traversal work.
