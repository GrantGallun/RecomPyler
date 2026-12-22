# Python module launches and native fallback

Windows x64, December 14, 2026. The portable 0.2.0 build uses code through
`66664711`. The ZIP SHA-256 is
`e9959e81662ed503e753b40e97bf7548e42da701328d13724a0326da88ec1f7a`.

## Module entry points

These are unmodified `python -m` commands using files from the checkout
and stdin. The three commands use stock CPython 3.14.4, the bundled
runtime's own python.exe and the RecomPyler launcher with its default
policy. Every run must exit successfully and match stock stdout byte
for byte. Diagnostics on stderr are allowed to differ. All three use the
same working directory and input, a fixed hash seed and Python JIT off.

Times are whole processes in milliseconds. First shows one launcher
observation with an empty compiler cache. It excludes any wait for a
detached compiler after the process exits. Repeat times are medians of
12 launches per command. Each of the six process orders occurs twice.
Ratios divide baseline time by launcher time. Values above one favor
the launcher. Mode comes from a separate diagnostic launch.

| Module | Stock | Runtime | First | Repeat | vs stock | vs runtime | Mode |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| base64 | 33.37 | 29.19 | 34.78 | 32.24 | 1.035x | 0.905x | cold |
| json.tool | 60.50 | 56.93 | 55.82 | 59.13 | 1.023x | 0.963x | cold |
| ast | 55.02 | 51.48 | 62.89 | 56.03 | 0.982x | 0.919x | cold |
| tokenize | 78.21 | 75.17 | 84.25 | 80.24 | 0.975x | 0.937x | cold |
| markdown | 131.04 | 113.43 | 131.58 | 119.44 | 1.097x | 0.950x | warm-cache |
| pygments | 165.22 | 159.03 | 186.17 | 160.99 | 1.026x | 0.988x | warm-passthrough |
| charset_normalizer | 139.83 | 83.61 | 94.60 | 88.15 | 1.586x | 0.948x | warm-cache |
| tqdm | 112.68 | 88.27 | 96.42 | 86.98 | 1.295x | 1.015x | warm-passthrough |

Across these inputs, the geometric mean of repeat ratios was **1.112x
against stock CPython** and **0.952x against bundled Python**. The
launcher won 69 of 96 comparisons against stock and 24 of 96 against
the bundled interpreter. Direct use of the bundled runtime was faster
at the median in seven of eight cases. The largest gap in absolute time
was 6.01 ms for Markdown. For these small workloads the results give
no evidence of an overall compiler speedup over the same runtime.

The launcher uses the bundled interpreter for all eight modules.
A warm cache can install compiled functions. The passthrough mode skips
that work. A cold diagnostic means no pack was available at that point.
The runtime comparison includes launcher setup, monitoring, compilation,
cache access and any differences in startup configuration. It cannot
isolate the cost of one optimization.

## Installed packages

These are generated workloads that call installed packages. They use a
separate two-way test against stock CPython, six alternating pairs per
case. All 12 matched stdout. The geometric mean of repeat ratios was
1.072x, with ten lower median times. Pygments and mpmath were slower.
Ten of the twelve first observations were slower than the corresponding
stock median. A single first observation is only a startup diagnostic.

| Driver | Stock | First | Repeat | vs stock | Wins | Mode |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| markdown | 133.13 | 165.99 | 117.33 | 1.135x | 6/6 | warm-cache |
| yaml | 108.25 | 116.22 | 101.43 | 1.067x | 4/6 | warm-passthrough |
| jinja2 | 107.55 | 124.12 | 102.04 | 1.054x | 5/6 | warm-passthrough |
| pygments | 124.67 | 159.73 | 125.55 | 0.993x | 2/6 | warm-passthrough |
| networkx | 252.12 | 293.91 | 224.60 | 1.123x | 6/6 | warm-passthrough |
| dateutil | 116.07 | 129.23 | 112.66 | 1.030x | 4/6 | warm-passthrough |
| packaging | 106.76 | 113.92 | 105.47 | 1.012x | 4/6 | cold |
| mpmath | 59.13 | 75.09 | 59.85 | 0.988x | 1/6 | warm-cache |
| numpy | 151.27 | 145.53 | 145.82 | 1.037x | 5/6 | cold |
| toml | 42.16 | 57.24 | 41.00 | 1.028x | 3/6 | warm-passthrough |
| bs4 | 203.84 | 176.28 | 143.71 | 1.418x | 6/6 | warm-cache |
| pycparser | 80.74 | 120.19 | 77.73 | 1.039x | 6/6 | warm-passthrough |

## Native fallback

These runs exercise the opt-in file launcher with `run --native`. A source
decline is saved under the source and compiler digest. A guard failure
applies to the current arguments only. For example, Python accepts
`int("1_2")`. The native argument parser declines that spelling, but
`12` can still use the saved plan.

The table compares the previous build at `d8f1e48c`, the new build and
ordinary hosted execution on the new build. Each row used separate
caches and all six order permutations twice, with identical stdout to
stock Python on every launch. Times are medians in milliseconds. Wins
compare the two versions with the native option enabled.

| Input | Previous | Current | Ordinary run | Wins |
| --- | ---: | ---: | ---: | ---: |
| Print an argument | 34.28 | 29.60 | 28.69 | 10/12 |
| Integer guard | 39.48 | 32.19 | 28.69 | 11/12 |
| Standard library base64.py | 39.72 | 36.18 | 34.37 | 11/12 |
| Markdown driver | 123.52 | 116.76 | 113.46 | 9/12 |

The change saved time in 41 of 48 comparisons with the previous build.
Ordinary hosted execution still had lower medians on all four inputs.
File `--native` remains opt-in.

## Reproduce

Run from the checkout with the installed packages available to both
interpreters. The module panel used Markdown 3.10.3, Pygments 2.20.0,
charset-normalizer 3.4.7 and tqdm 4.67.3. Set `$exe` and `$old` to
the two launchers. The fallback command below uses stock Python as its
third timing baseline and checks that the current launcher actually
took a cached fallback.

```powershell
python tools/bench_modules.py --launcher $exe --with-runtime --pairs 12
python tools/bench_external.py --launcher $exe --all --pairs 6
$base64 = python -c "import base64; print(base64.__file__)"
python tools/kernel_lab/bench_native_run.py --launcher $exe --compare-fallback $old --rounds 2 $base64 README.md
```
