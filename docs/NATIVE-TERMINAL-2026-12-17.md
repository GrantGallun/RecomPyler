# Native sequence output, reverse traversal and setup bindings

December 17, 2026, Windows x64. The [engine guide](NATIVE-ENGINE.md) includes an example that combines all three changes.

## Coverage

The candidate ran 64 of 159 complete applications in the resident worker after planning. It retained all 59 previous applications and added five loops returning lists. Two traverse forward and three use reversed ranges. The other 95 applications used Python children. Separate diagnostic passes observed some native execution inside 95 and 94 of those children respectively. No fixed application needed the new nonliteral setup forwarding. The independent setup example below exercises that mechanism.

The planner uses source bindings, call structure, lifetime and type checks. It does not consult the corpus. The worker and one-shot launcher use the same result format. The original program remains responsible for mixed lists, observed identities, saved iterators, unproven mutation safety and output that exceeds 4,607 bytes before the newline. A long result can pay for both a native attempt and Python execution.

## Timings

All values are milliseconds. The comparison uses the previous traversal release and this candidate. Each case used six pairs of fresh workers with separate empty caches. The first request includes process startup, planning and execution in a child. One additional request per worker was untimed. Two subsequent requests per worker produced 12 warm pairs with alternating order. Each request checked output, exit status and stderr. The measured requests also checked routes. The warm ratios divide previous medians by candidate medians. They include IPC and validation, and the newly resident programs avoid starting a Python child.

The table compares the original traversal folder against the candidate. The final column repeats the warm comparison with the traversal archive extracted into a fresh folder. The four controls at the bottom retained their routes.

| Case | First previous | First candidate | Warm previous | Warm candidate | Warm ratio | Repeat ratio |
|---|---:|---:|---:|---:|---:|---:|
| Carry with early exit | 62.47 | 74.99 | 41.19 | 3.89 | 10.60× | 12.14× |
| Forward increment | 63.73 | 75.10 | 40.49 | 5.21 | 7.78× | 9.30× |
| Reverse increment | 62.30 | 74.80 | 41.13 | 6.45 | 6.38× | 7.49× |
| Forward reset | 65.09 | 75.98 | 40.61 | 3.84 | 10.59× | 12.35× |
| Reverse reset | 64.08 | 74.63 | 41.20 | 5.96 | 6.92× | 9.57× |
| Setup values through two helpers | 66.38 | 75.25 | 46.72 | 0.194 | 241.52× | 247.88× |
| Reversed strided slice | 76.31 | 84.07 | 50.58 | 0.232 | 217.78× | 181.00× |
| Floating tuple snapshot | 72.34 | 79.24 | 45.86 | 0.265 | 173.08× | 221.03× |
| Native scalar | 73.41 | 70.82 | 0.138 | 0.142 | 0.97× | 1.01× |
| Native floating reduction | 74.37 | 86.08 | 0.163 | 0.160 | 1.02× | 1.07× |
| Two print calls | 68.93 | 67.70 | 48.95 | 48.22 | 1.02× | 1.01× |
| Oversize output | 68.41 | 75.20 | 46.49 | 44.16 | 1.05× | 1.02× |

All eight newly resident cases won every warm pair in both samples. The three small independent examples mostly measure child startup avoided. Their ratios do not estimate arithmetic throughput. First requests regressed for all five new corpus cases against the original folder. They improved against the freshly extracted reference, with medians of 48.80–65.22 ms against 63.75–80.21 ms. The extraction and existing folder have different bytecode cache histories. Startup remains inconclusive. The controls also varied across runs.

## Verification

- The previous snapshot files were unreadable under the current Windows account. The traversal archive matched its [published SHA-256](NATIVE-SCOPES-2026-12-17.md). A fresh extraction passed the audit against the earlier expansion release. The recovered set of 59 routes matched the original traversal decline list exactly. The verifier now stages each snapshot in its destination directory to inherit the correct Windows permissions.
- The candidate matched 477 outputs, all 168 function records and 114 focused checks against that regenerated baseline. No previously resident program changed to a child.
- The independent sequence differential matched 607 requests across 45 programs, with 33 expected exceptions and 24 successful checks using a launcher without its Python runtime. Inputs included random binary64 values, signed zero, integer extremes, aliases, mutations, invalid arguments, output limits and recovery. The prior two differentials matched another 1,188 sequence calls and 10,940 reduction calls.
- The linked product test passed 5,000 requests and isolated one-shot execution. Six application trees passed 3,000 alternating requests with 71 handles before and after. Both cross-application compilation probes retained 6, 0, 2 and 0 lowerings and emissions for initial, moved, edited and reverted versions. Both drives detected 100 timestamp-preserving edits each.
- Native and protocol tests passed 1,195 cases. Compiler tests under the debug allocator passed 962 with seven optional skips. The write-tracking selection passed 427 including the seven. Sessions passed 224 with two journal tests skipped on D. The journal file passed all ten tests on C. The CLI and tuning selection passed 106 with the parent and child using the same source root. The initial mixed-root run produced four tuning failures because the cache key includes that root. Selections overlap.
- The final archive passed CRC checks on all 1,789 entries. After testing, only the bundled engine guide changed. All other entries were compared byte for byte. Its example passed six worker requests including oversize fallback and recovery. A separate local import returned a modified list through the same native path.

## Evidence

The release folder and ZIP are in `.cache/terminal/final`. The ZIP SHA-256 is `f214196543808238e884853110d776c6379f102b2bff6b9654421a1d9ae03a59`. See `.cache/terminal-reference/audit.log` and `.cache/terminal/verified.log`. In the candidate directory, `original.json` and `paired.json` hold both timing samples. The matching scripts, differential logs, route snapshots, function records and test logs are alongside them.

For the next release, build into a fresh sibling directory and run the verifier from the repository root.

```powershell
python -I -B -u tools/kernel_lab/verify_native_release.py --baseline .cache/terminal --candidate .cache/next
```
