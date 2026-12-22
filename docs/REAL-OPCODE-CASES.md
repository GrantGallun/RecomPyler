# Wider coverage for real Python programs

All 16 complete scripts and three individual functions moved from repeated child launches to native worker reuse. All 760 responses matched stock CPython 3.14.4. The 19 programs were selected for known fallback, so these results say nothing about the percentage of arbitrary Python programs the compiler can handle.

Across the 19 workloads the median first request moved from 43.34 to 42.77 ms and the median repeat request from 32.290 to 0.304 ms. Six first requests got slower. All 76 pairwise repeat comparisons favored the candidate. Most small cases measure process launch avoidance. The rectangle search also has substantial computation, visiting 1,999,396 pairs per invocation.

## Results in milliseconds

Each link points to the exact upstream revision. The [source manifest](../tools/kernel_lab/real_opcode_cases.json) pins each file by SHA-256 and records the drivers. The [measurements](real-opcode-evidence.json) contain request routes, individual timings, output digests, executed opcode sites and executable digests.

### Complete scripts

| Source | First before | First after | Repeat before | Repeat after | Repeat ratio |
|---|---:|---:|---:|---:|---:|
| [Multiples, range from 3](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_001/sol1.py) | 51.03 | 43.06 | 29.851 | 0.304 | 98.0× |
| [Multiples, range from 0](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_001/sol5.py) | 41.56 | 38.62 | 29.237 | 0.297 | 98.3× |
| [Even Fibonacci, two locals](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_002/sol1.py) | 43.97 | 41.15 | 31.188 | 0.313 | 99.7× |
| [Even Fibonacci, filtered list](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_002/sol2.py) | 42.03 | 43.44 | 33.282 | 0.322 | 103.2× |
| [Even Fibonacci, recurrence](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_002/sol3.py) | 43.34 | 41.81 | 30.241 | 0.296 | 102.1× |
| [Even Fibonacci, indexed list](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_002/sol5.py) | 43.12 | 43.76 | 32.290 | 0.325 | 99.3× |
| [Square sums, loop](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_006/sol1.py) | 41.48 | 39.73 | 28.578 | 0.293 | 97.4× |
| [Square sums, formula](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_006/sol2.py) | 38.47 | 39.14 | 27.583 | 0.287 | 96.1× |
| [Right triangle, arithmetic](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_009/sol2.py) | 42.67 | 41.68 | 32.334 | 0.312 | 103.5× |
| [Right triangle, square set](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_009/sol4.py) | 47.52 | 43.15 | 35.670 | 1.164 | 30.7× |
| [Lattice paths, grid](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/project_euler/problem_015/sol2.py) | 51.55 | 42.77 | 32.955 | 0.303 | 108.7× |
| [Jaccard similarity](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/maths/jaccard_similarity.py) | 43.26 | 47.39 | 33.917 | 0.313 | 108.2× |
| [Smallest multiple](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p005.py) | 37.43 | 38.28 | 27.879 | 0.288 | 96.8× |
| [Lattice paths, binomial](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p015.py) | 39.32 | 41.07 | 29.192 | 0.298 | 98.1× |
| [Non-bouncy numbers](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p113.py) | 45.31 | 40.69 | 28.355 | 0.295 | 96.1× |
| [Rectangle search](https://github.com/nayuki/Project-Euler-solutions/blob/12f3dbc66ab9b7905c6cfe6f2fb4810583307923/python/p085.py) | 423.46 | 56.51 | 423.364 | 3.705 | 114.3× |

### Original functions with small drivers

| Source | First before | First after | Repeat before | Repeat after | Repeat ratio |
|---|---:|---:|---:|---:|---:|
| [Pangram](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/strings/is_pangram.py) | 51.06 | 45.19 | 34.828 | 0.326 | 106.9× |
| [Rightmost set bit](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/bit_manipulation/index_of_rightmost_set_bit.py) | 51.39 | 48.25 | 33.357 | 0.304 | 109.6× |
| [Bitap substring search](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/strings/bitap_string_match.py) | 58.60 | 56.97 | 46.765 | 0.300 | 155.7× |

The final three upstream modules run doctests or benchmarks. The harness extracts the original function text without rewriting it and adds one print call per function. It checks the digest of the full upstream file first. The other 16 scripts run as their original Git blobs, including their main guards.

## What changed

* **Bindings.** The [closed-call pass](../src/recompyler/_native_bindings.py) accepts inert defaults with passive annotations when signatures cannot escape. This unlocks the first eleven scripts. Their module name loads and stores already had handlers. The previous rejection occurred during signature analysis. A function that escapes, a live mutable default or an unproven annotation can still prevent specialization.
* **Set operations.** The [stencil compiler](../src/recompyler/_stencil_compile.py) handles homogeneous private string keys and separate character keys, including literals, updates and comprehensions. The class test and builtin type check use the proven representation. Union and intersection build a fresh set with native key reads and membership checks. The [runtime](../src/recompyler/ir/_typed_stencil_maps.h) permits internal key traversal. It still rejects set value reads. Python-visible set order and mixed domains remain outside this path.
* **Integer math.** The [integer pass](../src/recompyler/_native_integer_math.py) folds bounded, exact, constant builtin math.comb and math.lcm calls, including a starred constant range. The three small math examples mostly measure constant folding and reuse. The launcher also accepts the existing checked isqrt instruction on dynamic inputs. It retries negative inputs and values at or above 2⁵².
* **Keyed extrema.** The [reduction pass](../src/recompyler/_native_extrema.py) fuses a private tuple generator, a key lambda and one min or max call. The rectangle program retains the native starred helper call in the inner loop. Scalar locals replace the captured variables and winning tuple. Strict comparisons keep the first tie. The pass requires statically nonempty independent ranges and a private indexed result. Escaping streams and unproven bounds decline.
* **Character and integer guards.** The character loop supports enumeration, text truth checks, literal case conversion and ASCII alphabetic classification. Non-ASCII classification retries in Python. The bit-index program uses a builtin type guard followed by inversion. A taken validation error retries before constructing the exception, preserving Python diagnostics.

## Correctness control

The original release gave 6,291,452 and 7,031,248 on the two scalar Fibonacci programs. Stock CPython returns 4,613,732 for both. A child launch can itself use a function stencil. A store was clobbering a borrowed right-hand operand in simultaneous assignments. The function compiler now saves a live overlapping source just as the standalone compiler does.

A control release with only this compiler fix enabled returned the correct answers on repeated child launches. All timings above compare that control against the final candidate. Incorrect original answers were excluded. The [regression tests](../tests/test_native_wider_cases.py) exercise the ordinary launcher and cached recipes separately from the native worker.

## Bytecode accounting

Stock instruction monitoring saw **10 of the original 51** in these examples. A hit identifies instructions exercised in the Python program. It does not establish which guard prevented compilation. Native code can remove a closure, fold a constant or specialize a type test. The table distinguishes those cases from the original [direct stencil audit](DIRECT-STENCILS.md).

| Instruction | Cases | Role in this batch |
|---|---:|---|
| `BUILD_SET` | 2 | Private sets and comprehensions |
| `CALL_FUNCTION_EX` | 2 | Starred constant range or tuple in a search key |
| `IMPORT_NAME` | 4 | Builtin math provider |
| `LOAD_NAME` | 19 | Module driver |
| `MATCH_CLASS` | 1 | Proven set class |
| `SET_ADD` | 1 | Character comprehension |
| `SET_UPDATE` | 1 | Constant string display |
| `STORE_DEREF` | 1 | Captured constants in the generator search |
| `STORE_NAME` | 19 | Module bindings |
| `UNARY_INVERT` | 2 | Bit masks behind new type and text guards |

The other 41 instructions need additional real-program examples for this round. All 37 earlier workloads across all 51 instructions still reached native reuse. The 159-application panel retained 151 native cases with all 477 outputs matching, 168 function records unchanged and 114 checks passing. The eight remaining application fallbacks are barnes_hut, decimal_pi, deltablue, meteor, pidigits, richards, scimark_fft and widgets.

`BUILD_INTERPOLATION`, `BUILD_TEMPLATE`, `CALL_INTRINSIC_1`, `CALL_INTRINSIC_2`, `CHECK_EG_MATCH`, `CHECK_EXC_MATCH`, `CLEANUP_THROW`, `DELETE_ATTR`, `DELETE_DEREF`, `DELETE_FAST`, `DELETE_GLOBAL`, `DELETE_NAME`, `DELETE_SUBSCR`, `DICT_MERGE`, `DICT_UPDATE`, `END_ASYNC_FOR`, `END_SEND`, `GET_AITER`, `GET_ANEXT`, `GET_AWAITABLE`, `GET_LEN`, `GET_YIELD_FROM_ITER`, `IMPORT_FROM`, `LOAD_BUILD_CLASS`, `LOAD_FROM_DICT_OR_DEREF`, `LOAD_FROM_DICT_OR_GLOBALS`, `LOAD_LOCALS`, `LOAD_SPECIAL`, `LOAD_SUPER_ATTR`, `MATCH_KEYS`, `MATCH_MAPPING`, `MATCH_SEQUENCE`, `POP_EXCEPT`, `PUSH_EXC_INFO`, `RAISE_VARARGS`, `RERAISE`, `SEND`, `SETUP_ANNOTATIONS`, `STORE_GLOBAL`, `UNPACK_EX`, `WITH_EXCEPT_START`.

## Reproduction

Use stock Windows CPython 3.14.4 and two portable release build directories, each containing a single final/*/recompyler.exe. Use the same repository snapshot for both. The timing control has the two preserve_stack calls in the ordinary function compiler enabled and no other new compilation rules. The candidate also includes the wider standalone paths. All builds and training caches were isolated from concurrent development.

The saved local control, candidate and pinned sources are under .cache/wider-bytecodes. On another machine check out TheAlgorithms/Python at 9059f70e80e3be3c987b9e7c20d63f5053b0d440 under .cache/wider-bytecodes/sources/alg and nayuki/Project-Euler-solutions at 12f3dbc66ab9b7905c6cfe6f2fb4810583307923 under .cache/wider-bytecodes/sources/nayuki. Git for Windows CRLF checkouts are normalized to the pinned LF blobs. Run the [benchmark](../tools/kernel_lab/real_opcode_cases.py) from the repository root.

```powershell
py -3.14 -I -B tools/kernel_lab/real_opcode_cases.py --sources .cache/wider-bytecodes/sources --baseline .cache/wider-bytecodes/control --candidate .cache/wider-bytecodes/candidate --rounds 4 --steady 3 --output .cache/wider-bytecodes/rerun.json
```

Each round alternates build order and uses fresh workers with isolated caches. The first request includes worker startup and planning. The second request verifies the native route. The repeat statistic takes the median of the next three requests, then the median across the four rounds. Baseline workers used the child route for every request. All measured candidate routes were child, native, reused, reused, reused. Small timing differences can reflect system load.
