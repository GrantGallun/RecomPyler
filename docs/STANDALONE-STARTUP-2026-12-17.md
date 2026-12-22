# Standalone startup on Windows, December 17, 2026

The previous portable build is under `.cache/fixedcosts/final`. The candidate is under `.cache/frontdoor/final`. Both report 0.2.0. All measurements are local and include the Windows process lifetime unless labeled otherwise.

## Where the time went

An instrumented launcher and parent used the Windows performance counter over 32 paired launches of a short program. The baseline median was 19.29 ms. The parent spent 4.13 ms reaching the Windows entry point. Loading Python took 1.53 ms, interpreter initialization took 7.70 ms, adapter import took 1.03 ms and runner import took 0.58 ms. Python shutdown and process exit took 1.30 and 1.15 ms. Phase medians need not add to the median total.

Skipping site initialization cut 2.69 ms from interpreter initialization but moved work into imports. It saved only 0.62 ms overall and would change startup hook behavior. Alternative DLL loader flags also failed to help. Both experiments stayed out of the release. A separate 20-pair import profile on a warm package cut median cumulative runner import time from 579 to 445 microseconds. Both sides delivered 4,000 native hits. Phase data is in `.cache/frontdoor/profile/report.json` and `.cache/frontdoor/setup/frozen.json`.

## What changed

The launcher delays imports for stencil recipes until they are needed. A warm function pack can skip the recipe layer. The runner and session also share a content-addressed cache for CPython script compilation. This saves parsing and bytecode generation each time an eligible program starts. Application side effects, imports, discovery and native runtime guards still run.

The current policy considers regular `.py` and `.pyw` files from 16 KiB up and publishes after at least 1 ms of compilation. These are cost estimates. Load on the machine can change the publication decision. Compression reduces the cost of protecting larger records. The uncompressed code limit is 4 MiB and the protected record budget is 1 MiB. A miss may compile without saving. Use `--stats` to inspect `script_cache=hit` or `script_cache=miss` separately from native hits. Set `RECOMPYLER_STENCIL_CACHE=0` to disable both persistent script and stencil records.

The script key uses all source bytes and compiler settings. The loader checks Windows data protection and the payload digest before decoding, then updates filenames in nested code. A renamed program can reuse code and a same-size edit with a restored timestamp invalidates it. Neither application names nor benchmark identifiers affect eligibility. Startup hooks remain enabled. Audit hooks, tracing, profiling, custom compilation, explicit coding declarations and `-x` keep the ordinary source path. Warnings and syntax errors go through normal diagnostics.

## Fresh and repeat launches

[bench_script_launch.py](../tools/bench_script_launch.py) accepts two portable launchers and arbitrary deterministic scripts. Run it with `python tools/bench_script_launch.py PREVIOUS_EXE CANDIDATE_EXE SCRIPT ... --pairs 10 --repeats 2`. Use trusted scripts that can be executed repeatedly. It alternates order, checks exit status and compares stdout with the previous bundle's plain Python. Each pair starts with a new cache per launcher. The next process starts without waiting for native compilation. The tool waits for detached compilation between pairs, outside timed sections.

Medians in milliseconds below show previous / candidate. First and second use ten pairs each. Later pools the next two launches per pair. No timed launch requested stats. Both bundles used the same scripts, disabled CPython JIT, disabled user site and bytecode writes, and a fixed hash seed.

| Script | Empty cache | Second | Later | Later wins |
|---|---:|---:|---:|---:|
| 21-byte script | 17.05 / 17.41 | 16.60 / 16.66 | 17.81 / 16.75 | 11/20 |
| 768 definitions | 28.53 / 35.09 | 26.66 / 21.15 | 28.13 / 22.67 | 18/20 |
| 2,048 definitions | 44.38 / 58.11 | 39.98 / 30.31 | 41.21 / 25.76 | 20/20 |
| 3,000 comments | 19.35 / 23.43 | 17.99 / 18.91 | 19.84 / 21.37 | 8/20 |
| statistics | 48.91 / 63.13 | 51.05 / 48.41 | 47.99 / 51.18 | 8/20 |
| ipaddress | 46.32 / 52.98 | 40.72 / 32.35 | 34.82 / 30.05 | 17/20 |

With 2,048 definitions, saving a record added about 14 ms on first launch. The second launch recovered about 10 ms and later launches saved about 15 ms each. The 768-definition case also recouped the initial cost around the third launch. These estimates use separate medians. They do not predict a specific user's break-even point. A file can be large yet cheap to parse, and wall time can overestimate compiler work under load. The comment-heavy case regressed. The statistics example also lost time overall.

## Separate warm comparison

A second test alternated process order over 18 rounds after two warmups. It validated stdout every run and checked stats separately. The generated scripts exercise function definitions, decimal assignments and comments. The remaining programs are copies of five bundled standard-library modules executed as scripts with a globals count appended. This measures startup and top-level code, including any imports. It does not measure a speedup in the functions those modules export. Python is the prior bundle's interpreter. Timings are milliseconds and wins compare the two launchers.

| Script | Bytes | Python | Previous | Candidate | Wins |
|---|---:|---:|---:|---:|---:|
| 21-byte script | 21 | 14.93 | 16.32 | 16.67 | 7/18 |
| 256 definitions | 9,015 | 23.00 | 21.36 | 20.83 | 10/18 |
| 768 definitions | 27,447 | 23.41 | 29.49 | 25.49 | 14/18 |
| 2,048 definitions | 75,623 | 36.34 | 54.77 | 25.81 | 18/18 |
| 2,000 assignments | 49,795 | 21.29 | 26.43 | 21.20 | 15/18 |
| 3,000 comments | 51,009 | 20.01 | 24.80 | 21.28 | 8/18 |
| textwrap | 19,405 | 24.84 | 38.21 | 39.01 | 8/18 |
| fractions | 41,476 | 28.18 | 28.37 | 30.07 | 2/18 |
| ipaddress | 81,185 | 27.94 | 35.86 | 28.67 | 15/18 |
| statistics | 62,269 | 41.37 | 50.02 | 52.96 | 4/18 |
| dataclasses | 71,381 | 38.48 | 40.69 | 36.50 | 15/18 |

The two smallest programs bypassed the cache. The other nine reported a hit on the separate diagnostic launch. A cache hit alone does not establish a speedup. The largest generated example improved in all 18 rounds. Three of the five standard-library examples had slower medians. In a separate 12-round single-core run, the largest example went from 71.57 to 44.91 ms. The small differences in these tests are sensitive to scheduling and background compilation.

## Short entry scripts and native calls

The following entries are below the size gate. In 22 alternating rounds, all stats runs retained the expected native hit counts. The table shows process medians with stats off, in milliseconds. Separate measurements with stats enabled changed the relative order on some rows. The small changes are inconclusive.

| Call location | Native calls | Python | Previous | Candidate | Wins |
|---|---:|---:|---:|---:|---:|
| One imported function | 4,000 | 18.15 | 20.25 | 19.19 | 16/22 |
| One imported function | 400,000 | 50.22 | 46.71 | 48.38 | 12/22 |
| Main module | 4,000 | 15.84 | 18.46 | 17.82 | 14/22 |
| Main module | 400,000 | 56.24 | 52.71 | 44.32 | 15/22 |
| 24 imported functions | 96,000 | 25.93 | 30.95 | 27.76 | 14/22 |

The raw trial log and samples are in `.cache/frontdoor/trials.log`, `scripts-steady.json`, `scripts-paired.json` and `launch-quiet.json` under the same directory. The next decision should compare estimated compile work with authenticated load cost and publication cost on independent applications. Windows creation, Python initialization and shutdown still dominate tiny programs.

## Validation

The packaged runtime matched all 159 source and stdout digests, all 168 native function records from the previous build, and 114 focused checks. The profiles are in `.cache/frontdoor/parity/work.json`. The two isolated package experiments each lowered and emitted 6 functions initially, 0 after relocation, 2 after a relevant edit and 0 after reverting. Across four separate applications, package and function renames reused native records and all warm runs delivered 4,000 hits.

The debug allocator selection passed 1,204 tests and 20 subtests with one existing deprecation warning in the code-swap test. Seven optional write-watch tests skipped there and passed in the tracking build's 317-test selection. The typed tier passed 108 tests and the CLI selection passed 106. Six packaged script checks also passed. These selections overlap.

The CLI coverage compares stdout, stderr and exit status to the fork's plain interpreter. It exercises nested tracebacks, module identity and cleanup, Unicode paths, flags, warning replay, encoding cookies, opt-out, audit hooks, cache corruption, a valid record swapped from another program, same-stamp source edits and reuse in both directions between sessions and ordinary runs. The zip CRC check covered all 1,665 entries. The packaged runner, cache modules, session module, package initializer and native adapter matched their working copies byte for byte.
