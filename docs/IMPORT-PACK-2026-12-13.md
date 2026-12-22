# Startup cost of numerical scripts on Windows

December 13, 2026. Ryzen 7 9800X3D, CPython 3.14.4, NumPy 2.4.4.
Both launchers identify as 0.2.0. The baseline is `wide-final-1214` and the candidate is `start-1214`.

## Findings

The new launcher avoids repeatedly compiling NumPy and its Python dependencies when the installed bytecode is missing or stale. The benefit depends on how the runtime was installed. These are process timings and include startup, imports, input generation, computation and output. The numerical kernels are unchanged.

| Environment | Old | New | Old / new | New wins |
|---|---:|---:|---:|---:|
| Fresh writable ZIP, first logistic run | 1,458.58 ms | 887.00 ms | 1.64x | 6/6 |
| Same ZIP, immediate second logistic run | 451.12 ms | 103.59 ms | 4.35x | 6/6 |
| Settled writable folders, logistic run | 87.34 ms | 91.89 ms | 0.951x | 4/12 |
| Relocated ZIP, bytecode writes disabled, ten scripts | | | 3.00x | 60/60 |
| Existing build trees and user-installed NumPy, ten scripts | | | 0.986x | 27/60 |

The first two rows are medians of six pairs of fresh writable extractions in alternating order, with user site disabled. The two launches in each folder shared a cache. Extraction time was excluded. An immediate second launch can still be affected by first-use file activity.

For a sustained-use check, the two relocated trees were reused with bytecode writes restored and the user site disabled. Each side ran the logistic script 14 times with a shared cache per build, alternating which build ran first. Excluding the first two launches per side, the new build took 5.2% longer. The large second-run gain did not persist. For repeated runs with usable bytecode, set `RECOMPYLER_IMPORT_PACK=0` to retain array compilation and skip the extra source checks.

The last two rows use geometric means of per-script median ratios. On the seven original controls the respective ratios were 2.95x and 0.989x. The normal installation showed no sustained improvement, with about 1.4% higher elapsed time across all ten scripts.

## Ten-script comparison

All times are milliseconds. The left group uses the relocated bundled runtime with user site and bytecode writes disabled. The right group uses the already-used runtime trees with the same user-installed NumPy on both sides.

| Case | Bundled old | Bundled new | Speedup | Installed old | Installed new | Speedup |
|---|---:|---:|---:|---:|---:|---:|
| original | 399.76 | 172.04 | 2.32x | 151.37 | 152.50 | 0.99x |
| logistic | 322.36 | 91.83 | 3.51x | 105.15 | 101.15 | 1.04x |
| nested | 401.63 | 162.05 | 2.48x | 144.11 | 150.63 | 0.96x |
| coupled | 441.25 | 197.11 | 2.24x | 171.10 | 169.80 | 1.01x |
| small | 326.67 | 87.25 | 3.74x | 98.06 | 100.58 | 0.97x |
| roots | 348.36 | 102.85 | 3.39x | 113.52 | 114.64 | 0.99x |
| oscillator | 335.93 | 99.86 | 3.36x | 110.70 | 115.05 | 0.96x |
| polynomial | 324.87 | 97.05 | 3.35x | 107.88 | 109.76 | 0.98x |
| filter | 348.46 | 120.78 | 2.89x | 125.43 | 130.09 | 0.96x |
| quantize | 339.65 | 105.62 | 3.22x | 114.61 | 115.64 | 0.99x |

The bundled runs used Python's ZIP extractor, which changes file timestamps. This invalidated timestamp-based bytecode in the baseline. Disabling writes kept that condition repeatable. An extractor that preserves timestamps or an existing installation with usable bytecode can give different results. The same tests in each environment ran six permutations of stock Python, previous and candidate, with fresh processes and fresh RecomPyler caches. Stock Python provided the reference output using installed NumPy. Both launchers used array mode and statistics. The harness checked every output byte, the expected numerical backend and positive NumPy cache hits on the new build.

## Implementation and compatibility

The build runs a plain NumPy import in the target interpreter and embeds compiled Python modules in the launcher. At runtime a standard FileFinder selects the package or extension. For eligible Python source files, the loader compares the current source hash with the embedded hash before loading the bytecode and restoring the selected file's path in code objects. Other sources use the normal loader. NumPy extensions and dynamic libraries still load from disk. The ZIP grew from 66.7 to 68.1 MiB.

The cache runs only in the Windows executable with `RECOMPYLER_ARRAY_LOOPS=1`. Set `RECOMPYLER_IMPORT_PACK=0` to disable it independently. `--no-jit`, a nonempty `PYTHONPATH` or `PYTHONOPTIMIZE`, and the default non-array mode bypass it. `--stats` reports the total number of validated imports and how many were NumPy submodules.

## Verification

The portable imports, runner startup, array loop, typed CLI, NumPy fusion and instruction-stream suites passed 187 tests. All 412 measured and warmup launches across the two ten-script comparisons, writable ZIP pairs and sustained-use check matched stock Python output byte for byte. Both ZIPs passed CRC checks. Additional runs exercised a script-local NumPy replacement, custom search path, optimized Python, default mode, disabled JIT, disabled import pack and disabled SIMD.

## Reproduction

Use a stock Python 3.14.4 installation with NumPy 2.4.4. Run the following from the project root with both distributions available.

```powershell
$name = "recompyler-0.2.0-win-amd64"
$old = "dist/wide-final-1214/$name"
$new = "dist/start-1214/$name"
python tools/kernel_lab/bench_zip_startup.py "$old.zip" "$new.zip" --bundled --pairs 6
python tools/kernel_lab/bench_chains.py --previous "$old/recompyler.exe" --launcher "$new/recompyler.exe" --compare-startup --pairs 6
python -m zipfile -e "$old.zip" .cache/old-extract
python -m zipfile -e "$new.zip" .cache/new-extract
python tools/kernel_lab/bench_chains.py --previous ".cache/old-extract/$name/recompyler.exe" --launcher ".cache/new-extract/$name/recompyler.exe" --compare-startup --bundled-readonly --pairs 6
```

ZIP SHA-256 is `60c54452d3bb727c50b0af948e63f413f4d12d6804bc0a129848e39574afdb31`.
