# Reusing an exact contribution from repeated rows

December 20, 2026 · Windows x64 · Diagnostic build

The [previous tuple implementation](NATIVE-TUPLE-CONSUMERS-2026-12-20.md) removed the interpreter from nine indexed totals but computed the same tuples repeatedly. The new implementation sums one period and scales the exact integer contribution.

## Proof and representation

The [consumer proof](../src/recompyler/_native_hashes.py) starts from an output-only integer accumulator with a zero seed and a single return. It considers a simple loop over a parameter supplied by multiplication. Each statement before the update has to bind a distinct temporary using only the current row, earlier temporaries from this iteration and stable inputs. The shared [lexical walk](../src/recompyler/_native_tree.py) resolves comprehension targets. Calls are limited to direct tuple construction and length, with a generator allowed only when consumed immediately. Writes to shared state, loop control, unknown inputs, iterator escape and arbitrary calls disable the optimization. The ordinary compiler still checks all types and operations.

The [driver](../src/recompyler/_native_driver.py) uses private names to request one period and its multiplicity. The [compiler](../src/recompyler/_stencil_compile.py) retains the original row descriptor, captured width, full length and nonnegative repetition count from the existing checked multiplication. It preserves the original allocation bound, argument evaluation and source snapshot. If the full length is zero, the traversal visits no rows. This is essential when a row access or slice would otherwise raise. An already materialized sequence supplies itself with a factor of one.

For an exact integer sum, the contribution of a stable block repeated k times is k times the block contribution. After the traversal the compiler multiplies both unnormalized base-10⁹ limbs by k using checked integer multiplication. It normalizes the result once. Any failed check replays the original program before publishing output. This transformation does not apply to floating-point addition, a running tuple hash, or a consumer that changes an index between iterations.

## Work measured

Separate [counter builds](../.cache/listbound/foldrows_counters.py) used the original and candidate frozen tables. The [comparison](../.cache/listbound/foldrows_counts.py) first obtained a recipe from each ordinary diagnostic launcher. A copied executable instrumented at tuple element mixing and finalization then executed that recipe in an isolated cache. All nine results matched the archived stdout hashes. The counts below are per invocation of one program.

| Input family | Programs | Elements before | Elements after | Tuples before | Tuples after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Indexed gathers | 4 | 1,228,800 | 2,048 | 38,400 | 64 |
| List projections | 5 | 2,252,800 | 2,048 | 140,800 | 128 |

The [measured factors](../.cache/listbound/foldrows_counts.log) were 600 and 1,100 respectively for these operations. The programs still construct their input rows, validate multiplication, scan the first period and render the result. Whole-process timing remains unverified. Each of these nine plans has seven more instructions, including the zero-length check and scaling. One-copy and very short cases need independent timings.

## Verification

The [first source scan](../.cache/listbound/foldrows_rescan.log) accepted 119 of 159 and preserved the other 110 accepted recipes byte for byte. Only four indexed gathers and five projections changed. All 26 [fresh and cached outputs](../.cache/listbound/foldrows_check.log) matched. The four programs that append pairs and hash the entire ordered tuple retained their original recipes.

The [independent comparison](../.cache/listbound/foldrows_controls.log) matched stock on 64 inputs. It exercised factors on either side of multiplication, empty sources, negative and zero factors, signed strides, first and last indices, and out-of-range reads. A zero stride on an empty traversal produced zero. On a nonempty traversal the program fell back once with the same exception as stock. Execution counters verified that mutating the index column still visits every logical row.

The first reduced distribution passed [151 selected launcher tests](../.cache/listbound/foldrows_combined.log), [96 binding and tree checks](../.cache/listbound/foldrows_bindings.log), [31 driver tests](../.cache/listbound/foldrows_driver.log), [57 layout and floating reduction tests](../.cache/listbound/foldrows_layout.log) and [22 hosted list tests](../.cache/listbound/foldrows_host.log). These total 357 focused checks.

Review found that the proof admitted the immediate argument of tuple construction even if it was an unknown name. An unresolved name would still be rejected by the downstream compiler. Only an actual generator expression now receives the immediate-consumption exception. A [new regression](../tests/test_native_run.py) checks that a bare reference to a previous temporary cannot qualify.

The [tightened diagnostic build](../.cache/listbound/foldguard_stage.log) passed [46 affected tests](../.cache/listbound/foldguard_hash.log). The [rescan](../.cache/listbound/foldguard_rescan.log) produced the same 119 recipes byte for byte as the measured candidate. All [26 standalone outputs](../.cache/listbound/foldguard_check.log) matched. The [worker](../.cache/listbound/foldguard_worker.log) reproduced all 21 additions since Entryproof through child, native and two reused requests. Three further controls fell back to a child and then correctly reused the original plan. The [return check](../.cache/listbound/foldguard_returns.log) reproduced four wrong results in six cases on Entryproof and none on this candidate.

## Release status and remaining work

Diagnostic builds ran at idle priority in a 1% CPU, 64 MiB total job. The compiler adapter used disabled optimization and the launcher used size optimization. Keep the [Entryproof warning](NATIVE-INLINE-RETURNS-2026-12-20.md) in force. Run the six-case return comparison first on a production distribution. Audit the new modules and all supported routes serially. Measure complete fresh and prepared processes against stock Python, the bundled interpreter and prior releases. Track resident execution separately from hosted completions and background drain.

The remaining [40 declines](../.cache/listbound/views_remainder.log) include three in the array gate. The [current planner under Entryproof’s bundled Python](../.cache/listbound/foldguard_arrays.log) confirmed that array is built in. In repeat_load the double array constructor rejects a four-element literal seed. A singleton repeated four times and a comprehension each produced a recipe, as did the original literal without the constructor. Both SciMark sources contain an empty double constructor that fails the same proof. Passing the constructor check alone would not establish support for the rest of these programs. Check exact element conversions and aliasing before extending it. The mixed identity cases also require construction and alias proofs that cover all top-level work, including setup independent of the observed result.
