# Generator event ownership and counting, December 20

**Decision.** Continue private integration from the cleanup-only stack-667952. Hold the alternative with shared counters for evaluation. Both descend directly from [active Tier-0 monitoring](NATIVE-TIER0-GENERATOR-WATCH-2026-12-20.md) in stack-664160. Choose only one of the two patches. TrainReach remains the verified package.

## Reused code

Re-executing the same compiled script under successive monitoring owners exposed a missed resume. The parent saw the start and 16 resumes once, then only the start. Releasing a tool without first clearing its locally disabled events left this reused generator invisible at the affected offset. [Parent regression tests](../.cache/publishcost/sitecount-red.log) reproduced it on active Tier-0 and standalone watches. This is an in-process case. A fresh process starts with new code objects.

Both candidates clear local events on surviving watched code before clearing and freeing the owned slot. The weak references already held by the watch provide the target set. No global event restart is needed. A second tool left its own resume callback disabled after its first notification throughout both runs. Another check observed a single global resume, fourteen local-only resumes and one more global resume. The generator reached the watch threshold while foreground sampling screened its second observation.

## Cost of duplicate updates

The [fresh-code probe](../.cache/publishcost/sitecountfresh.py) measured execution of a module containing one watched generator. It recreated the code object outside the timer, installed a real monitoring tool with a lightweight adapter, inspected the independent counter tables on an untimed pass, and recorded eleven timed executions per case. The table gives median microseconds, excluding setup before execution and teardown. The site count is the number of yield instructions.

| Input size | Sites | Watch updates | Duplicate updates removed | [Parent](../.cache/publishcost/sitecount-stack-664160-fresh.log) | [Cleanup](../.cache/publishcost/sitecount-stack-667952-fresh.log) | [Shared counts](../.cache/publishcost/sitecount-stack-662292-fresh.log) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 1 | 4 | 3 | 44.9 | 36.1 | 48.7 |
| 96 | 1 | 17 | 3 | 87.6 | 88.3 | 91.2 |
| 3 | 12 | 37 | 25 | 94.0 | 96.5 | 105.0 |
| 32 | 12 | 193 | 25 | 245.5 | 245.4 | 230.6 |

The shared version feeds the existing watch count to foreground screening and discounts locally observed events during global suspension. It preserves separate jump counts and independent retirement. It eliminated duplicate start and resume writes, but three fresh-code samples were slower. The [reused-code probe](../.cache/publishcost/sitecountcost.py) retained the expected markers under [cleanup](../.cache/publishcost/sitecount-stack-667952-cost.log) and [shared counting](../.cache/publishcost/sitecount-stack-662292-cost.log). Keep counting separate until a representative frozen comparison shows a benefit.

## Whole processes

The [primary](../.cache/publishcost/tierwatchcase.py) and [filtered](../.cache/publishcost/tierholdcase.py) scripts used private bytecode overlays on the bundled interpreter, JIT and recipe caching off, with one slot occupied after publication. Each row is one sequence of processes in milliseconds. The first two inputs had size 3 and the last two had size 128. The fourth launch rediscovered peers and staged feedback. The launch proxy prevented compilation.

| Version | Initial | Repeat | First dense | Rediscovery |
| --- | ---: | ---: | ---: | ---: |
| [Primary parent](../.cache/publishcost/sitecount-stack-664160-layout-3.log) | 56.294 | 46.645 | 45.099 | 60.163 |
| [Primary cleanup](../.cache/publishcost/sitecount-stack-667952-layout-3.log) | 57.025 | 47.606 | 57.713 | 46.834 |
| [Primary shared](../.cache/publishcost/sitecount-stack-662292-layout-3.log) | 52.190 | 41.385 | 48.957 | 50.000 |
| [Filtered parent](../.cache/publishcost/sitehold-stack-664160-layout-4.log) | 52.517 | 51.094 | 46.696 | 49.279 |
| [Filtered cleanup](../.cache/publishcost/sitehold-stack-667952-layout-4.log) | 35.980 | 31.545 | 29.646 | 29.514 |
| [Filtered shared](../.cache/publishcost/sitehold-stack-662292-layout-4.log) | 53.755 | 57.791 | 65.996 | 62.073 |

Both candidates matched stock and bundled output, retained 19 or 21 stencil hits and staged the watched resume. Entry and worker checks admitted each isolated resume at 112 or 158 and rejected jumps alone for [cleanup](../.cache/publishcost/clearentrycheck.log) and [shared counting](../.cache/publishcost/siteentrycheck.log). Controls also varied widely on one idle-priority core during gaming. No packaged speedup, typed generator completion, background drain or residency measurement follows from these probes.

## Checkpoints

Each replay applied 21 patches, checked all 40 final file hashes and Python syntax, and ran the same [focused suite](../.cache/publishcost/watchsetuptests.py).

- **Preferred** [siteclear.patch](../.cache/publishcost/siteclear.patch), SHA-256 `4ea2cab2e6cf5416ec8c8a555c0f74229f2cae6018b32fb365b2eeb9edd4fe6f`. [Manifest](../.cache/publishcost/siteclear.json), [replay](../.cache/publishcost/siteclearstack.py), [130 passed and six skipped](../.cache/publishcost/siteclear-stack-667952-tests.log).
- **Alternative** [sitecount.patch](../.cache/publishcost/sitecount.patch), SHA-256 `5dc29f43afab823f951c4a3823d8cb13fe248378e5016b80bcd7c030c89ead2f`. [Manifest](../.cache/publishcost/sitecount.json), [replay](../.cache/publishcost/sitecountstack.py), [130 passed and six skipped](../.cache/publishcost/sitecount-stack-662292-tests.log).

Recheck claims and source hashes before integration. Validate the selected release with real compiler workers and an independent observer. The measured callback differences are in microseconds. Prioritize the larger remaining process costs and native coverage before further callback tuning.
