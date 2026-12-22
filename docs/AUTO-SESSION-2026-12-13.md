# Automatic session routing

December 13, 2026. Windows x64, Ryzen 7 9800X3D, CPython 3.14.4 and NumPy 2.4.4. The release directory is `auto-final-1214`. The portable version remains 0.2.0.

## Results

Each number is the median elapsed time for a complete batch, including launching the session, input, output and shutdown. Six trials used all six orders of the three policies. Each first session used a new cache. Both scalar policies that launched children also ran a second time with the same cache after publication.

| Batch | Shared | Manual local with overrides | Fresh process per job | Auto |
|---|---:|---:|---:|---:|
| Eight mixed array jobs | N/A | 295.76 ms | 790.89 ms | 299.13 ms |
| Twelve integer jobs, first session | 2,004.53 ms | N/A | 570.89 ms | 948.21 ms |
| Twelve integer jobs, repeat session | N/A | N/A | 475.26 ms | 484.60 ms |

The mixed workload used 64 logistic steps on 65,537 doubles per job. The selector ran four jobs with shared imports, two with local helper resets, and two in fresh processes for exit handlers. The requests supplied ordinary script arguments without routing directives. All six trials selected the intended order. Every job used AVX2. Automatic routing was **2.64x faster** than launching every job separately and took about 1.1% longer than the manually selected combination. Fully shared execution would carry the helper counter across requests and defer shutdown handlers.

The integer workload summed squares modulo 97 over five million iterations in a Python function. The regular runner could compile that function. Auto used the first three jobs to measure the interpreter, the next three to measure separate processes, and the remaining six to use the faster process path. It was **2.11x faster than shared execution** in its first session. Choosing processes from the outset was faster still. Every repeat session began with a saved choice. All 72 repeat jobs used that choice, and the automatic batch took about 2% longer than the manual process batch. The repeat comparison also benefits from a warm compiler cache.

The harness checked all 504 job outputs from these trials against independent stock Python runs, including byte-for-byte array data, helper counters and the order of exit markers. A separate extracted-ZIP check ran each of ten numerical scripts twice with bundled dependencies and verified both output copies and the expected backend.

## Using the selector

```powershell
.\recompyler.exe session --state auto --arrays --stats --jobs inputs.jsonl simulation.py
.\recompyler.exe session --state auto --stats --repeat 12 calculation.py
```

Each nonblank input line can contain a JSON array of strings. To require a separate process for a particular job, use a line like `{"state":"process","args":["export"]}`. Explicit requests for process isolation override automatic decisions. The default without `--state` is still shared.

The selector examines the script's syntax without executing trial copies. It supports a limited set of numeric operations, imports, array functions and simple neighboring Python helpers. It can inspect a top-level equality or inequality test between a positive integer index of `sys.argv` and a string literal. Unsupported effects, including dynamic calls, are routed to separate processes. The statistics stream gives a state and reason for each job.

Only scripts with loops inside functions are eligible for timing trials. With three in-process observations for the same arguments, both recent jobs must have taken at least 100 ms to try the ordinary runner. A process wins when its rolling median of three observations is below 85% of the faster of the two recent in-process timings. Trial jobs are real requests, each executed once. A poor trial can slow a short batch. The selector keeps up to 128 argument histories per session. A native script cache can retain one process win as a digest and timings. Helper-dependent and unresolved cases skip persistent timing hints. A slower process can lose its preference on subsequent measurements.

These policies are for trusted, repeatable scripts. Static inspection cannot establish isolation for arbitrary Python. Imported state, references outside a helper, threads and external effects can persist. Select `--state process` whenever each job requires an independent interpreter. Known fast manual policies avoid the initial learning cost.

## Cache compatibility and reproduction

Previously, a portable installation and a checkout could reuse the same cache directory even when the imported runtime bindings differed. Switching roots reproduced zero native hits on a cached loop. The key now includes the runner location and `PYTHONPATH`. Old entries are left intact. The first launch under a new key can require recompilation. In an alternating five-launch test the two configurations populated separate caches and all five runs recorded native hits.

```powershell
$exe = "dist/auto-final-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/bench_session_auto.py $exe --rounds 6
```

The targeted test run passed 247 tests covering policy, session behavior, startup, array compilation, the typed runner, floating-point fusion and instruction handling. The ZIP passed CRC verification. The packaged Python entry point, policy, runner and session sources matched the checkout.

ZIP SHA-256 is `571c7c81aa95ca7289bfb3fd77fee796be913de69157e6871a6043cb3d0f8192`.
