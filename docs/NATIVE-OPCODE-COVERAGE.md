# Native worker coverage after generator support

The original worker reused native code on 145 of 159 pinned programs. This pass admits six more. All 477 outputs matched the pinned digests, no earlier resident was lost, and the [audit](../.cache/opcoverage/audit.log) matched all 168 ordinary function records and passed all 114 checks. These are standalone worker routes. A child can still do native work inside CPython.

## Reproduce

Use trusted releases, stock CPython 3.14 on Windows x64 and a fresh candidate directory. Build it with `py -3.14 -B tools/build_release.py --out-dir .cache/opcoverage/final`. The comparisons below used a private snapshot to isolate simultaneous development. The shared checkout includes the concurrent source-closure rename. The baseline is the previous [generator release](NATIVE-COVERAGE-LOOP.md).

```powershell
py -3.14 -I -B -u tools/kernel_lab/native_coverage_loop.py `
  --baseline .cache/streamloop --candidate .cache/opcoverage `
  --corpus .cache/parity-1215/fixtures --verify-panel --fallback-panel `
  --contexts --rounds 4 --steady 3 --output .cache/opcoverage/coverage.json
py -3.14 -I -B tools/kernel_lab/native_opcode_panel.py `
  --release .cache/opcoverage --fixtures .cache/parity-1215/fixtures `
  --coverage .cache/opcoverage/coverage.json --output .cache/opcoverage/opcodes.json
```

`--fallback-panel` selects all baseline children from the audit, checks the source hashes again before executing isolated copies and checks stock stdout against the manifest. Each round uses fresh caches and a new worker for each side. Order alternates. First request includes startup. The second establishes the native route. Repeat is the median of three subsequent requests, then the median across rounds. All timed requests must match stock stdout, exit successfully and produce no stderr. Elapsed times include worker transport and child launches. The measurements are local, with concurrent system activity. Small changes on unchanged routes are inconclusive.

## Results

[Full comparison](../.cache/opcoverage/coverage.json). Times in milliseconds. All 90 generated controls remained native. Each row below was a child in the previous release.

| Application | Route | First before | First after | Repeat before | Repeat after | Repeat speedup |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `nqueens_9` | Native | 148.184 | 117.814 | 143.872 | 53.983 | 2.7× |
| `nqueens` | Native | 65.265 | 57.103 | 43.353 | 5.313 | 8.2× |
| `scimark_mc` | Native | 67.327 | 63.092 | 40.237 | 3.178 | 12.7× |
| `float` | Native | 91.470 | 49.245 | 79.262 | 2.284 | 34.7× |
| `mixed_custom` | Native | 54.505 | 64.308 | 42.472 | 2.260 | 18.8× |
| `tree` | Native | 99.362 | 47.005 | 89.813 | 1.070 | 84.0× |
| `decimal_pi` | Child | 148.824 | 140.418 | 144.948 | 131.610 | — |
| `meteor` | Child | 144.958 | 132.962 | 127.161 | 119.996 | — |
| `pidigits` | Child | 108.441 | 105.634 | 94.764 | 97.333 | — |
| `widgets` | Child | 88.286 | 83.328 | 75.927 | 75.077 | — |
| `barnes_hut` | Child | 88.255 | 88.006 | 70.476 | 64.478 | — |
| `richards` | Child | 68.695 | 79.121 | 50.563 | 55.318 | — |
| `deltablue` | Child | 80.140 | 82.675 | 57.544 | 55.059 | — |
| `scimark_fft` | Child | 77.253 | 79.390 | 51.299 | 48.798 | — |

Five of six new residents improved on the first request. Mixed custom took 9.8 ms longer to start. Its repeat time fell from 42.472 to 2.260 ms. The next two highest repeat costs are decimal and meteor. Neither had a unique executed opcode. For both, isolate the imported operations before expanding the lowerer.

## How to read the bytecode evidence

The [profiling tool](../tools/kernel_lab/native_opcode_panel.py) runs each digest-checked script in an isolated stock interpreter. It uses local instruction monitoring and disables a site after its first execution. Counts describe distinct executed locations within a function. The operand tables distinguish operations sharing an opcode, such as arithmetic under `BINARY_OP`. These probes run outside the timed comparison.

The planner rejected all 14 original misses before bytecode lowering. Four of nine initially exclusive opcode names came from recursive delegation in tree. Neither N-Queens program had an exclusive opcode. For tree, the optimizer eliminates a provably redundant traversal. This does not add general resumable generator frames or arbitrary recursive `yield from`.

The [remaining leads](../.cache/opcoverage/opcodes.json) separate a reported lowerer rejection from an instruction seen only in fallback programs. Each lead lists the applications and their combined repeat cost. Costs overlap and give a ceiling for prioritization. They cannot be added or attributed to one instruction.

* `STORE_GLOBAL` runs in DeltaBlue and at module scope in Richards. DeltaBlue uses `LOAD_SUPER_ATTR` too. Both programs need mutable objects and dispatch across multiple classes. The existing lowerer already handles restricted `POP_JUMP_IF_NONE`.
* Widgets uses `LOAD_FROM_DICT_OR_GLOBALS` during annotation evaluation. Its imports, enum iteration, generated record initializer and sorting also need support.
* Decimal, the meteor search and pi digits share their executed opcodes with residents. Check decimal precision and context effects, recursive search with bisect and sets, and arbitrary-width integers with iterator slicing respectively. Width overflow must keep the original integer result.
* Barnes–Hut needs recursive mutable spatial records. FFT needs array-producing methods, nested calls, exception handling and tuple rendering of hexadecimal floats. The math constants fix covers one lookup within that program.

## Independent measurements

Each rule applies to proved syntax and types. No program names or expected outputs participate in the compiler. These incremental comparisons use the same four-round method with different build pairs from the full comparison. The additional [example sources](../.cache/opcoverage/examples) exercise the individual rules.

| Compiler change | Repeat ms before → after | Boundary |
| --- | --- | --- |
| [Multiple yields and a filtering sink](../.cache/opcoverage/sinkbench.json) | 27.581 → 0.318 on row snapshots | Private exhausted producer, terminal list, no escaping generator protocol |
| [Checked range length](../.cache/opcoverage/sinkbench.json) | 40.229 → 0.516 | Signed bounds, empty ranges and Python retry for exceptional arithmetic |
| [In-order partition traversal](../.cache/opcoverage/parts2bench.json) | 84.602 → 0.813 on tree | Nonempty literal range, smaller recursive spans, verified field order and guarded imports |
| [Sparse operator override](../.cache/opcoverage/overridesbench.json) | 41.945 → 1.127 | Private copy with one exact integer subclass and one constant operator result |
| [Numeric record fold](../.cache/opcoverage/fieldsbench.json) | 48.245 → 0.386 | Unobserved objects, pure field transforms and ordered left fold |
| [Scalar conversion](../.cache/opcoverage/fieldsbench.json) | 31.995 → 0.693 | Exact numbers immediately followed by simple formatting |
| [Floating remainder](../.cache/opcoverage/modbench.json) | 36.259 → 3.176 | Match the divisor sign including zero, retry exceptional operands |
| [Private object state](../.cache/opcoverage/bytecode-passbench.json) | 67.803 → 2.283 | Unique receiver, fixed calls, fresh activation locals and stable buffer aliases |
| [Math constants](../.cache/opcoverage/opcoveragebench.json) | 36.289 → 0.958 via attribute, 40.068 → 0.394 via import | Built-in math module and finite pi, tau or e |

The [merged checkout](../.cache/opcoverage/merged.log) passed 142 focused tests including the ranking check. The [release suite](../.cache/opcoverage/optests.log) passed 1,313 tests and covers the worker, driver, range and remainder edge cases, generator behavior, imports and record transformations. It is a selected suite. The [earlier broader-suite issues](NATIVE-COVERAGE-LOOP.md#verification-and-open-work) remain outside this comparison.
