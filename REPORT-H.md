# Worker H · Lazy typed cache

`codex/fast-loader` starts at Worker G's `ecb1a989`. The original
`compile_typed(..., cache=...)` read-through API and its cross-process tests
remain available. Offline `typed_cache.publish_module(module, directory)`
converts the written object artifacts into one indexed module pack. Warm
`typed_loader.install_module(module, directory)` returns a session that owns
the fork registrations. Closing it retires the registrations and executable
mappings.

The writer normalizes the AMD64 MCJIT ELF relocations to a flat image and
small tables of absolute and image-relative fixups. It publishes the index
and payloads together by atomic replacement. The warm path reads the index
from a read-only file mapping. It resolves and maps a body on its first
matching start, generator resume, or backedge. Later dispatches use the
same address. The cache retains the existing direct-frame ABI for eligible
leaf starts, including `statistics._exact_ratio`. Page protections keep code
execute/read and mutable entry data read/write.

The loader checks a format version, the loaded Python DLL's CodeView build
ID, and a once-per-process digest of about 400 KiB of compiler sources and
two small ABI extensions. The DLL content is excluded from the digest. An
entry verifies its payload checksum, source code, inline dependencies and
object identities before mapping. Builtin bindings also match the C
implementation's loaded module and offset. Failed verification uses the
interpreter, and active tracing, profiling or auditing can bypass first
use. The legacy cache, module pack and payloads are for trusted local
directories that can store executable code.

## Reproduction

Set `PYTHONPATH=src` in the loader worktree. Run the Release or PGO fork
with `PYTHON_JIT=0`. The fork adapter is built by
`tools/build_ir_fork_entry.py` using the fork headers and import library.
The launcher is an adaptation of the supplied `launch.py`, and uses the
original `w_*.py` fixtures.

```text
python tools/launch_typed_cache.py prepare w_difflib.py difflib CACHE_DIR
python -X importtime tools/launch_typed_cache.py warm w_difflib.py difflib CACHE_DIR
python tools/launch_typed_cache.py plain w_difflib.py difflib
```

Use the relevant fork executable for the first two lines and either stock
or the same fork for the last line. Each build produces its own module pack.

## Whole-process timing

The four supplied workloads each ran 50 repetitions per fresh process.
Each cohort ran ten trials, alternating stock CPython 3.14.4, plain fork,
and the same fork with the warm module pack. All three modes preimported
the target module. The PGO interpreter used Worker I's primed stdlib
bytecode cache. The timing driver pinned children to logical CPU 14.
Below-normal correctness jobs were on CPUs 0–13 when active. Each cohort
held the shared timing lock, with acquisition and release recorded in
`COORD/messages.log`. All stdout outputs matched exactly.

| Fork build | Workload | Stock ms | Plain fork ms | Warm ms | Paired warm − fork ms | Paired warm − stock ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| release | difflib | 98.46 | 155.41 | 171.47 | +17.59 | +77.16 |
| release | statistics | 499.27 | 698.77 | 607.30 | -84.89 | +104.85 |
| release | textwrap | 162.31 | 244.15 | 250.06 | +4.27 | +89.96 |
| release | colorsys | 337.52 | 563.88 | 595.88 | +25.28 | +248.56 |
| pgo | difflib | 81.53 | 91.09 | 97.04 | +8.51 | +9.22 |
| pgo | statistics | 481.79 | 479.57 | 448.44 | -18.53 | -22.11 |
| pgo | textwrap | 145.21 | 146.38 | 164.45 | +8.37 | +9.12 |
| pgo | colorsys | 352.43 | 344.92 | 426.26 | +68.49 | +63.59 |

### Phase account

Independent medians in milliseconds. First-use time covers image
validation, resolution and mapping inside the script. The run
column subtracts it per sample. Exit includes closing the session and
interpreter shutdown. The phase medians can differ from the wall
median when summed.

| Fork build | Workload | Mode | Startup | Imports | Index and registration | First-use loads | Run | Exit |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| release | difflib | stock | 54.32 | 12.64 | 0.00 | 0.00 | 17.33 | 4.60 |
| release | difflib | fork | 105.12 | 15.39 | 0.00 | 0.00 | 29.70 | 4.94 |
| release | difflib | warm | 107.43 | 20.75 | 2.74 | 1.85 | 30.18 | 5.45 |
| release | statistics | stock | 51.26 | 17.34 | 0.00 | 0.00 | 417.62 | 5.57 |
| release | statistics | fork | 103.27 | 27.22 | 0.00 | 0.00 | 551.31 | 6.11 |
| release | statistics | warm | 106.76 | 32.24 | 2.82 | 1.12 | 459.55 | 6.35 |
| release | textwrap | stock | 53.62 | 4.28 | 0.00 | 0.00 | 89.45 | 5.18 |
| release | textwrap | fork | 112.58 | 9.22 | 0.00 | 0.00 | 113.71 | 5.74 |
| release | textwrap | warm | 102.64 | 14.46 | 2.62 | 1.39 | 118.58 | 6.10 |
| release | colorsys | stock | 48.31 | 3.71 | 0.00 | 0.00 | 279.44 | 5.34 |
| release | colorsys | fork | 103.51 | 8.00 | 0.00 | 0.00 | 447.92 | 5.80 |
| release | colorsys | warm | 102.37 | 13.20 | 2.58 | 0.25 | 469.53 | 5.62 |
| pgo | difflib | stock | 46.03 | 10.38 | 0.00 | 0.00 | 15.06 | 4.29 |
| pgo | difflib | fork | 57.82 | 4.84 | 0.00 | 0.00 | 17.38 | 4.01 |
| pgo | difflib | warm | 50.66 | 11.27 | 2.57 | 1.76 | 18.13 | 4.43 |
| pgo | statistics | stock | 47.37 | 18.79 | 0.00 | 0.00 | 406.88 | 5.39 |
| pgo | statistics | fork | 45.96 | 9.92 | 0.00 | 0.00 | 418.75 | 5.26 |
| pgo | statistics | warm | 49.05 | 17.17 | 3.62 | 1.03 | 359.16 | 5.65 |
| pgo | textwrap | stock | 51.87 | 4.52 | 0.00 | 0.00 | 80.53 | 4.75 |
| pgo | textwrap | fork | 49.63 | 3.88 | 0.00 | 0.00 | 91.33 | 4.94 |
| pgo | textwrap | warm | 48.23 | 9.91 | 3.02 | 1.32 | 86.28 | 5.16 |
| pgo | colorsys | stock | 56.23 | 4.00 | 0.00 | 0.00 | 280.30 | 5.39 |
| pgo | colorsys | fork | 46.05 | 3.55 | 0.00 | 0.00 | 284.00 | 5.36 |
| pgo | colorsys | warm | 51.22 | 9.77 | 2.50 | 0.26 | 345.31 | 5.22 |

### Import and image coverage

The `-X importtime` trace recorded 5.36 ms cumulative for
`recompyler.ir.typed_loader` on Release and 5.78 ms on PGO.
Both traces omit `llvmlite` and `recompyler.ir.typed`. The warm
launcher also asserts their absence after each workload.

| Fork build | Workload | Registered code objects | Code objects loaded | Entry images loaded |
| --- | --- | ---: | ---: | ---: |
| release | difflib | 30 | 9 | 12 |
| release | statistics | 57 | 5 | 6 |
| release | textwrap | 14 | 8 | 8 |
| release | colorsys | 7 | 1 | 1 |
| pgo | difflib | 30 | 9 | 12 |
| pgo | statistics | 57 | 5 | 6 |
| pgo | textwrap | 14 | 8 | 8 |
| pgo | colorsys | 7 | 1 | 1 |

Per-process timings and import traces are in `.cache/h/` in this
worktree. The process receipts use the `*-10-final.jsonl` suffix.

## What limited the speedup

Statistics was faster end to end on both forks. It reached five of its 57
registered code objects, and image validation and mapping used about 1 ms
per process. The PGO warm run also beat stock by a paired median of 22.11 ms.

Difflib and textwrap spent about 2.5–3.0 ms registering and 1.3–1.9 ms loading
images on first use, on top of the loader import. Their body times left
too little room to recover those costs. PGO colorsys loaded one image in
0.26 ms. Its run phase was 345.31 ms warm versus 284.00 ms plain, so the
remaining loss was primarily runtime.

A separate three-trial development probe trained the PGO bytecode with five
interpreted repetitions before preparing cache objects. Paired warm-minus-
fork differences were +16.19 ms for difflib, −6.82 ms for textwrap and
+2.97 ms for colorsys. The shorter probe used the preceding adapter revision.
The main tables use the original untrained preparation protocol and the
final adapter.

## Verification

The typed gate covers `test_typed_tier.py`, `test_typed_entry_toll.py`,
`test_typed_loop_entries.py`, and `test_typed_native_cache.py`. The existing
cross-process cache regressions remain. The new cross-process test checks
source identity, first use and unused entries, generator starts and resumes,
stale code and build stamps, corrupted images, tracing, audit hooks,
recursion limits, rebound builtins, and application exceptions during
loading. The adapter also builds and imports on the older `cpython-rp`
fork with general frame dispatch.

The cache format accepts the AMD64 ELF relocation shapes emitted by
MCJIT for these Windows targets. An unsupported relocation or unavailable
binding omits or declines the affected entry. The ELF DWARF unwind sections
are excluded from the mapped images. Python exceptions use the existing
fork frame protocol.

### Gate results

- Release fork, forward order and reverse order, 102 passed in each.
- PGO fork, 102 passed.
- Stock CPython typed and cache gate, 80 passed and 22 skipped.
- The broader stock suite finished with 6,153 passed, 83 failed, 34
  skipped and five expected failures. The self-host census test
  `test_native_initializer_is_in_actual_selfhost_population` produced
  `ir_prepared == 0` on both `ecb1a989` and this branch. The full stock
  log and baseline prefix are in `.cache/h/stock-full.log` and
  `.cache/h/stock-baseline-prefix.log`.
