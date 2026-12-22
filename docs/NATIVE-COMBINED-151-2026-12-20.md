# Combined worker and ordinary compiler checkpoint

December 20, 2026 · Windows x64 · CPython 3.14 PGO

The [local archive](../.cache/unified151/final/recompyler-0.2.0-win-amd64.zip) combines the [Loopwidth ordinary compiler](NATIVE-LOOP-WIDTH-2026-12-20.md) and [worker coverage changes](NATIVE-OPCODE-COVERAGE.md) in the shared checkout. This is a local portable release on an uncommitted working tree. Git HEAD `9e14059ab316e4c38e80641c87c687e642a62602` alone does not reproduce it.

[SHA-256](../.cache/unified151/verified.log) `67c87f8948a4a789ec2044345d9ab2db38f2064c8d2411635c8706150b364e19`.

## Checks

The [package build](../.cache/unified151/build.log) passed its smoke checks. The [serial release comparison](../.cache/unified151/audit.log) against the isolated worker build in `.cache/opcoverage` matched 477 outputs, 168 [function records](../.cache/unified151/parity/work.json) and 114 checks. The [worker routes](../.cache/unified151/all_apps.json) retained all 151 residents, including the six additions over Loopwidth. The counts apply only to the pinned panel. The remaining eight still need a child. A child process may itself run native code.

Rebuild and verify in a fresh directory. Keep the verified release and its fixtures.

```powershell
py -3.14 -B tools/build_release.py --out-dir .cache/next/final
py -3.14 -I -B -u tools/kernel_lab/verify_native_release.py --serial --baseline .cache/unified151 --candidate .cache/next --fixtures .cache/parity-1215/fixtures
```

The [source check](../.cache/unified151/source_check.log) checked ZIP integrity, matched 283 packaged source files byte for byte to the extracted release and checkout, and recorded a [source manifest](../.cache/unified151/source-state.json). The launcher sources in the manifest predate the archive. They are recorded separately because the package contains a compiled launcher.

## Ordinary process cross-checks

The [fresh and populated probes](../.cache/unified151/probes.log) retained Loopwidth's results. On the final instrumented repeat the ten wide filters finished 50,495 calls via loop entries and five via starts. There were 203 start deoptimizations and ten start retirements. The two small controls completed 11,000 starts without exits. All [180 changing-input launches](../.cache/unified151/late.log) matched stock Python. These are ordinary interpreter-hosted frames. They do not explain the change in worker residency.

[Width switching](../.cache/unified151/mixed.json) compared Callproof, Loopwidth and the combined release with two independent trained caches per release and twelve rotating runs per cell. Each row gives medians in ms followed by foreground process cycles in millions. The sequence of runs had changing system load.

| Train | Run | Callproof ms | Loopwidth ms | Combined ms | Callproof cycles | Loopwidth cycles | Combined cycles |
|---|---|---:|---:|---:|---:|---:|---:|
| Small | Small | 19.31 | 21.28 | 19.70 | 81.56 | 81.32 | 76.80 |
| Wide | Small | 24.12 | 19.35 | 20.90 | 83.85 | 79.21 | 91.13 |
| Small | Wide | 65.50 | 63.73 | 63.90 | 278.43 | 269.95 | 260.96 |
| Wide | Wide | 60.57 | 63.93 | 58.59 | 262.54 | 249.32 | 249.24 |

Wide-to-small cycles were higher in this run. The near doubling observed with the earlier boxed start did not recur. The two wide-trained releases used essentially the same cycles on wide inputs. [Six independent loops](../.cache/unified151/hold.log) compared fresh and populated caches against stock and bundled Python and Callproof. The visible-counter loop's eight repeat medians were 37.35 ms on stock, 35.63 on bundled Python, 36.41 on Callproof and 27.76 on the combined release. The range product still lost to stock, 48.00 vs 37.06 ms. The other wide loops still retired. Use the [isolated ordinary comparison](NATIVE-LOOP-WIDTH-2026-12-20.md) for the 19-input panel, background costs and paired measurements.

## Worker repeat checks

The [driver](../.cache/unified151/routes.py) selected all 14 child programs from Loopwidth's audited routes. It checked fixture and stock stdout hashes against the pinned manifest. Four alternating trials per program per release each used a new cache and a new worker. The first request includes starting the worker. The second request establishes the route. The last three give a within-worker median. [Results](../.cache/unified151/routes.json) are medians across four trials in ms. All requests checked stdout, stderr and exit status. These are worker requests, distinct from separate ordinary process launches.

| Program | Combined route | Loopwidth first | Combined first | Loopwidth repeat | Combined repeat |
|---|---|---:|---:|---:|---:|
| barnes_hut | Child | 81.438 | 79.835 | 59.031 | 61.58 |
| decimal_pi | Child | 129.34 | 137.459 | 119.865 | 130.419 |
| deltablue | Child | 67.505 | 73.36 | 49.138 | 50.468 |
| float | Native | 85.131 | 52.796 | 70.06 | 2.197 |
| meteor | Child | 122.192 | 126.05 | 106.502 | 113.597 |
| mixed_custom | Native | 42.276 | 46.96 | 32.426 | 1.873 |
| nqueens | Native | 51.48 | 56.239 | 40.592 | 4.836 |
| nqueens_9 | Native | 142.974 | 105.22 | 126.626 | 50.704 |
| pidigits | Child | 110.892 | 106.351 | 98.046 | 87.96 |
| richards | Child | 86.302 | 76.04 | 52.341 | 59.572 |
| scimark_fft | Child | 76.638 | 90.234 | 51.517 | 49.383 |
| scimark_mc | Native | 58.342 | 55.089 | 35.463 | 3.06 |
| tree | Native | 96.914 | 41.474 | 88.538 | 0.739 |
| widgets | Child | 83.653 | 80.43 | 72.243 | 73.951 |

All six [route gains](../.cache/unified151/routes.log) improved on repeat. First requests slowed for mixed_custom and nqueens. None of the eight remaining child programs changed route. The largest remaining repeat costs were decimal_pi, meteor and pidigits. Treat changes on unchanged routes as inconclusive.

## Remaining work

For ordinary execution, identify the first-tier guard that stops progress before wide locals are sampled. Keep the narrow checked start and measure background cost and retirement after a long wide phase. For standalone work, examine the shared admission and arithmetic obstacles in decimal_pi and pidigits and recursive traversal in meteor. Use the [opcode panel](NATIVE-OPCODE-COVERAGE.md) to track the first failing stage. Preserve context, rounding, exceptions and observable iteration before attempting numeric rewrites. Test variants independently of the fixtures.

## Test record

After packaging, [33 CLI tests](../.cache/unified151/cli.log) and [258 backend, cache and worker tests](../.cache/unified151/backend.log) passed against the combined checkout. These are selected tests. The earlier [115 typed tests](../.cache/loopwidth/tier.log) were run in the Loopwidth verification sequence. Keep earlier known broader-suite issues described in the [generator report](NATIVE-COVERAGE-LOOP.md) separate from the pinned release audit.
