# Checking type evidence before starting a compiler

December 19, 2026 · CPython 3.14.4 · Windows x64

[Entryproof](../.cache/entryproof/final/recompyler-0.2.0-win-amd64.zip) follows [callshape](NATIVE-CALL-CHECKS-2026-12-19.md). The [package check](../.cache/entryproof/files.log) records SHA-256 `ea04b706ea192676e5ccdf0c2dc8d5548b463a725a4dde52de2212526b94fe22`. The prior [worker experiment](../.cache/callshape/workerbound.log) used a narrow list of instructions without useful feedback. That experiment measured the cost of starting a compiler child, importing LLVM and producing an empty module file. Its 166–177 ms savings were measured outside the application.

## A hot location can still lack type information

The old worker scheduled a module if at least one observed location was hot. The publisher then discarded starts lacking useful specialization. For example, returning a parameter 180 times can cross the hot threshold without producing any evidence for choosing a typed operation. Five such programs took 217–228 ms after application exit to leave a manifest with no trained modules. This is work that can be identified from the completed snapshot.

The [shared module](../src/recompyler/ir/_adaptive.py) now owns the accepted operation names, including attribute and method specializations, and the overlay of first-tier observations onto still-generic bytecodes. Derive instruction boundaries from the code, never from the contents of inline caches. A synthesized operation cannot replace an already specialized instruction. This matters for both correctness and reach. In the [prior replay](../.cache/callshape/eligibility.log), twelve of fourteen hot compute observations qualified only after the overlay.

The [worker](../src/recompyler/_run_cache_worker.py) first respects the existing lease and ready checks. After dependency selection it checks modules for at least one hot observation with type evidence before ranking them for the limited compile slots. Keep each skipped module's source stamp in the manifest and revalidate before replacing the ready generation. A decoding error stays eligible for the isolated compiler's retry handling. Retain the entire snapshot of an admitted module, including cold callees, nested functions, hints and bindings. The live delivery path applies the same test before importing the typed compiler.

The [publisher](../src/recompyler/ir/typed_cache.py) still checks hot locations and generator eligibility. The [emitter](../src/recompyler/ir/typed.py) still requires a supported operation in the actual trained region or its existing guarded leaf. Both share the type evidence predicate. Admission predicts neither a successful compile nor native completion. The foreground observer continues collecting feedback, so the first calls do not decide eligibility. The new module participates in both compiler digests.

## Controls

The [initial regression run](../.cache/entryproof/red.log) failed on an empty child launch, an empty main module taking the only compile slot and an unnecessary live compiler import. The [worker and manifest tests](../.cache/entryproof/worker.log) passed 14 checks including source replacement, cold-only hints, inline cache bytes, synthetic feedback precedence, and later adaptive evidence on the same code.

The [typed batches](../.cache/entryproof/batches.log) passed 113 tests in groups of at most nine. The [native and worker suites](../.cache/entryproof/focused.log) passed 346 tests, including the 14 worker tests above. [Setup and packing](../.cache/entryproof/warm.log) passed 36. The [serial CLI tests](../.cache/entryproof/typed.log) passed 109 with one concurrency test excluded. Total 604. The [launch variants](../.cache/entryproof/variants.log) checked 32 additional cases with both launcher modes and recipe settings.

The [serial release audit](../.cache/entryproof/audit.log) matched all 477 process outputs for the 159 pinned applications, kept all 168 function records unchanged and passed 114 checks. [All 98 resident plans](../.cache/entryproof/payloads.log) remained byte-identical. The remaining 61 used Python children. Skipping an empty compiler worker changes neither application residency nor the number of native completions.

## Short programs

The [candidate run](../.cache/entryproof/untrained.log) repeated [the earlier experiment](../.cache/callshape/untrained.log) with four fresh caches per program. Each program calls a function 180 times. The first five produced no useful adaptive operation. The entries in this table are medians of time from process exit until descendants finish, in milliseconds. These two runs were collected at different times.

| Function body | Callshape | Entryproof | Prepared behavior |
|---|---:|---:|---|
| Constant | 224.18 | 60.19 | Passthrough |
| Parameter | 228.08 | 54.91 | Passthrough |
| Bit operations | 227.43 | 53.90 | Passthrough |
| Unary negative | 216.87 | 60.18 | Passthrough |
| Floor division | 227.82 | 54.34 | Passthrough |
| Tuple and subscript | 268.68 | 244.31 | 180 trained hits |
| Conditional | 254.63 | 245.28 | 180 trained hits |
| Increment | 253.19 | 245.63 | 180 trained hits |
| Range reduction | 0.02 | 0.02 | 180 first-tier hits |

Each empty program previously wrote four unreferenced module files across its caches. The candidate wrote none. The coordinator still starts, checks the snapshot and publishes an empty ready manifest with source inputs.

## External applications

Run [forward](../.cache/entryproof/paired.log) and [reverse](../.cache/entryproof/reverse.log) orders with six rounds each on the same nine external sources. Each round compares stock Python and plain bundled Python with fresh and populated caches for both releases. Check observable output and files in each round. Wait for the measured process and its descendants before starting another. The [combined results](../.cache/entryproof/combined.log) use per-program medians through process exit, then the geometric mean across programs. Above one favors entryproof.

| Reference | Fresh | Prepared |
|---|---:|---:|
| Stock | 0.885× | 0.975× |
| Bundled Python | 0.895× | 0.986× |
| Callshape | 1.005× | 1.011× |

Against callshape, 61 of 108 fresh pairs and 54 of 108 prepared pairs favored entryproof. The resampled intervals over programs were 0.977–1.029 and 0.983–1.042. Stock was faster on all nine cold medians. The after-exit waits across the 108 fresh launches totaled 65.26 seconds for callshape and 64.99 for entryproof. Four programs accounted for nearly all that time. Neither a broad speedup nor a large increase in background cost is evident.

## Matched compute

The [first order](../.cache/entryproof/matched.log) and [reverse order](../.cache/entryproof/replicate.log) each ran eight prepared rounds per program after independent cache preparation. Pool the rounds before taking each program's median and then the geometric mean of ratios. Times include launch through exit.

| Reference | First | Reverse | Pooled | Pooled wins |
|---|---:|---:|---:|---:|
| Stock | 3.450× | 3.409× | 3.418× | 184/192 |
| Bundled Python | 3.490× | 3.470× | 3.446× | 185/192 |
| Callshape | 1.009× | 0.975× | 0.992× | 94/192 |

Six of twelve pooled medians favored each release. The [same-input comparison](../.cache/entryproof/reach.log) found no digest differences among 25 emitted objects. The separate [four-pair suite](../.cache/entryproof/compute.log) measured 13.81× inside the work and 3.36× through process exit against stock. No broad process improvement is established. [Final bundle checks](../.cache/entryproof/final-files.log) verified the archive and the selected source copies.

## Independent inputs and later promotion

The [paired study](../.cache/entryproof/shortpairs.py) used eight independent programs, each importing a separate helper called 270 times. Eight rounds per program rotated and reversed stock, bundled Python and both releases. Use one fresh cache per round and release, followed by a prepared launch. [Recorded times and manifest checks](../.cache/entryproof/shortpairs.log) cover 64 pairs in each cache state. The table uses median paired savings, in milliseconds. Positive means entryproof saved time.

| Program | First exit | Wait after first exit | Prepared exit | Wait wins |
|---|---:|---:|---:|---:|
| Bit operations | −0.48 | 142.39 | −0.25 | 8/8 |
| Invert | −1.76 | 141.83 | 0.62 | 8/8 |
| Floor division | 1.50 | 142.86 | −0.48 | 8/8 |
| Constant | −1.21 | 147.32 | 2.52 | 8/8 |
| Identity | 1.35 | 144.26 | 2.66 | 8/8 |
| Empty helper and trained main | −2.57 | 129.65 | 0.87 | 8/8 |
| Addition | 1.79 | 1.29 | −2.77 | 4/8 |
| Conditional | −0.16 | −5.07 | −0.23 | 3/8 |

Across the first six programs the [raw runs](../.cache/entryproof/short/raw.json) totaled 11.584 seconds after exit for callshape and 4.786 for entryproof. Both releases retained the same module names and source inputs in every pair. The mixed case kept its trained main module and removed one unused module file. The two trained controls kept one module each and totaled 4.407 and 4.394 seconds after exit. Through exit on the first six programs the candidate was 0.994× callshape cold and 1.030× prepared (22/48 and 29/48 wins). Against stock those ratios were 0.723× and 0.974×, against plain bundled Python 0.707× and 0.953×. The large gain is in background work.

The [differential replay](../.cache/entryproof/evidence.log) compared the new screen with the previous publisher's predicate and overlay over 44 snapshots. It rejected ten of 16 short snapshots, none of 20 compute, four external or four scalar controls. The [replay code](../.cache/entryproof/evidence.py) checked every opcode name and all 76 observed feedback maps.

An [initial test](../.cache/entryproof/promotion.log) expected a hosted manifest even when explicit native mode used a standalone plan. The [revised test](../.cache/entryproof/promotion.py) edited the import path in the driver so both modes required hosted execution. It changed only the imported file between generations. The [64 launches](../.cache/entryproof/hosted.log) matched stock across both releases, dependency policies and launcher modes. Prepared launches alternated between passthrough and 240 trained hits twice in every combination. This tests revalidation on source change. It does not imply that changing arguments alone invalidates an existing empty manifest.

Additional [callback round trips](../.cache/entryproof/roundtrip.log) matched 48 outputs. The trained caller recorded 72 attempts per prepared launch with no exits or retirements. [Moves](../.cache/entryproof/moves.log) and [identity controls](../.cache/entryproof/identity.log) matched 96 and 23 cases respectively.

## Remaining opportunities

The coordinator still spends roughly 54–65 ms after exit on empty profiles. Before moving any analysis onto the application path, measure the cost of testing evidence while capturing feedback. Preserve the ability to learn from later calls, dependency stamps, live layout repair and independent cached entries. The short programs already trail stock on cold process time. Prioritize eliminating hosted launches where the standalone compiler can prove ownership. The [earlier planner study](NATIVE-CALL-CHECKS-2026-12-19.md) identified saved private list methods, slice copies and prefix stores. Keep the separate historical branch's results out of these totals.
