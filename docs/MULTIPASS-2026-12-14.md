# Reusable numeric records in nested loops

December 14, 2026. Compared the Windows x64 `virtual-1214` and
`multipass-warm-1214` portable builds on the CPython 3.14.4 fork.

## What the compiler does

The planner tries scalar replacement first. When that cannot handle a
consumer, a second pass looks for numeric records produced by range
comprehensions. It keeps repeatedly read fields in separate growable
arrays, with a fresh index for each traversal. The storage belongs to a
single function invocation. No Python list or record is needed for these
values. One input can still stream through the outer loop if the helper
reads it once and its branches cannot skip the remaining iterations.

The existing ray fixture now streams the 4,800 direction vectors and
keeps four columns for the ten spheres. Sphere construction computes the
squared radius directly. The native loop produces a hit count and distance
sum. CPython resumes at the original two-value unpack and performs the
f-string formatting. The adapter checks that the continuation points to
a two-value unpack, and the planner limits the tail to the two scalars,
literal values and formatting instructions.

The general path accepts simple numeric constructors with up to four
arguments and four assignments. A field can copy an argument or combine
two arguments of the same numeric type with addition, subtraction or
multiplication. Slotted records retain the existing direct assignment
rules. Up to eight local arrays are available in a stencil. The larger
helper budget applies only to consumers of packed records. Unsupported
constructors, observed mutations and escaping records can fall back to
ordinary execution. An arithmetic failure can restart the function in
Python before the numeric result has been exposed.

When other functions have cached native entries, the launcher records the
packed loop's call site and replans it against the current classes. If
fusion consumes the last candidate for background compilation, the worker
publishes an empty pack with the Tier-0 marker. This keeps the stencil
active on the next launch without serializing live class pointers.

## Measurements

Both launchers used the same unmodified `10_ray_oop` workload. The driver
checked all output against stock Python. The 24-call comparisons used 16
alternating pairs of fresh processes. The settled runs trained independent
caches before timing. Subsequent-call time excludes the first call and
includes driver overhead and printing. Each process measurement includes
startup, planning and teardown.

| Measurement | Previous | Current | Speedup | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| Settled run, subsequent call | 958.58 µs | 276.32 µs | 3.47× | 16/16 |
| Settled run, 24-call process | 46.80 ms | 32.03 ms | 1.46× | 16/16 |
| Native session, subsequent call | 863.28 µs | 259.62 µs | 3.33× | 16/16 |
| Native session, 24-call process | 48.09 ms | 33.04 ms | 1.46× | 16/16 |
| Settled run, single-call process | 23.68 ms | 24.01 ms | 0.986× | 22/40 |

A separate tracemalloc probe after warm-up measured 849,248 → 32,768
additional peak bytes in one native-session call, a 96.1% reduction. This
counts tracked allocations only. The four columns each start with room
for 1,024 eight-byte values. This leaves room to shrink the initial
allocation for small collections.

The single-call result is effectively flat. The new launcher still spent
a median 5.1 ms on compilation for a fresh settled ray-tracing process.
Across the 12-workload single-job session suite, eight pairs per workload
gave geometric means of 1.017× for whole processes and 1.001× for job
time. Only ray tracing changed its fusion counters. These results show
a gain on repeated object-heavy work and no clear suite-wide speedup.

## Verification

All 703 targeted tests passed, including standalone launch, restoration
alongside a second warm entry and fallback to the materialized inner loop.

The tests cover the unchanged ray script and its unformatted pair, empty
loops, repeated reads, growth past 1,024 records, overflow, eager errors,
class changes and invalid continuation offsets. An additional differential
check varied three constructor expressions and three nested reductions
over 100 input pairs each. All 900 native results matched Python's integer
and double representations exactly.

All 1,668 ZIP entries passed CRC validation. The archived compiler, runtime
header, adapter source, adapter binary, stamp, launcher and runner matched
the build inputs. The ZIP SHA-256 is
`12805acdc678f5ce40e44301173a36ef6275b3058cee468df582c7359f81889d`.

## Reproduction

```powershell
$old = "dist/virtual-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/multipass-warm-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/bench_virtual_records.py $old $new --ray --pairs 16
python tools/kernel_lab/bench_virtual_records.py $old $new --ray --settled --pairs 16
python tools/kernel_lab/bench_delivery.py $old $new --pairs 40 --cases 10_ray_oop
python tools/kernel_lab/bench_stencil_fusion.py --previous $old --launcher $new --pairs 8 --suite
```
