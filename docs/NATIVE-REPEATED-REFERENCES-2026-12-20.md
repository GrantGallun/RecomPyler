# Repeated reference inputs

December 20, 2026 · Windows x64 · Diagnostic build

The [offline scan](../.cache/listbound/idrepeat_rescan.log) checked 159 pinned source hashes. The compiler now accepts 138 programs, up from [136](NATIVE-CALLBACKS-2026-12-20.md). All earlier plans still exist. Of those, 122 remain byte-identical and 14 have new payloads. Both additions, `font__reorderItem` and `font_nonNone`, passed fresh, standalone and worker checks.

## Shared mechanism

The [reference pass](../src/recompyler/_native_references.py) keeps exact integer values from −1,048,576 through 1,048,575, covering every possible in-bounds index under the existing setup limit. None, both booleans and opaque references have separate tags below that interval. This avoids confusing negative indices with objects. Floats and larger integers can participate in identity-only flows. Aliases and repetition preserve a single origin. Comparisons whose answer might depend on pooling equal typed literals decline. No opaque tag may escape, supply a numeric index or enter arithmetic.

The [initial tag change](../.cache/listbound/idrepeat_tags.log) admitted the two new programs without changing prior recipes. A [negative-index control](../.cache/listbound/idrepeat_prior_live.log) then exposed a valid −35 being treated as opaque. Moving tags out of the entire index domain resolved that refusal. The [launcher tests](../tests/test_native_run.py) also distinguish True, 1, False, 0 and an integer equal to the internal None tag.

The [period proof](../src/recompyler/_native_reference_shapes.py) runs after the scan has checked every setup expression, update and result use. All decisions and operands depend only on the current elements or unchanged inputs. Each sequence carries one period of leaf tags and a positive repetition count.

- A single input or an aligned zip can use one period. Zip takes the shortest count. Differing widths and simultaneous indexed uses of the iterator parameter retain full inputs.
- For integer addition, subtract the seed, multiply the increment by the period count and restore the seed once. Existing overflow guards replay the Python source. For last assignment, the same assignment wins in each period or the initial value survives.
- For private sequences, scale the observed length and retarget checked element reads within the period. An unfiltered projection has known width. A filtered period can have as few as one survivor when nonempty. Keep the full sequence if a read might be invalid for that lower bound. An empty result traps on the read or remainder and Python reproduces the original index error before any output is exposed.
- Prove each lookup column independently against the full original bounds before applying a remainder. A second argument can still require the full binding. Shortened arguments share storage when they come from the same binding and the observer can use that same period if its reads are covered.

## Work and correctness

The [work comparison](../.cache/listbound/idrepeat_work.log) planned each of the 16 affected programs with period factoring disabled and enabled under the same final tag rules. It checked the final payload against the scan and measured the sequence extents at the call. The [lowered programs](../.cache/listbound/idrepeat_compact.log) also reproduced the same recipes through ordinary numeric planning.

| Measurement across 16 calls | Full inputs | Factored inputs |
| --- | ---: | ---: |
| Elements in the shortest iteration input, summed | 491,522 | 110 |
| Elements in distinct sequence arguments per call, summed | 655,362 | 150 |

Fifteen calls now receive four or eight elements in their shortest input instead of 32,768. The remaining two-element call changed only its tag encoding. The table measures logical input sizes. Three plans gained one instruction each. Small-input planning costs and end-to-end gains remain unmeasured.

- [All 16 changed or new programs](../.cache/listbound/idrepeat_check.log) matched archived source and stdout hashes on fresh native launch and from a copied executable alone.
- The [private worker](../.cache/listbound/idrepeat_worker.log) matched all 40 additions since Entryproof, each on child, native and two reused requests. Three controls recovered through child, native, child and reused after output or input guards.
- [Sixty independent sources](../.cache/listbound/idrepeat_variants.py) matched stock Python in [120 comparisons](../.cache/listbound/idrepeat_variants.log). There were 96 native results, 18 exact index error replays and six overflow replays. [Fresh and cached checks](../.cache/listbound/idrepeat_replay.log) also preserved an empty result error and 9223372036854775811.
- All 107 focused pytest cases passed across [38 reference checks](../.cache/listbound/idrepeat_unit.log), [29 record projections](../.cache/listbound/idrepeat_reference.log), [15 live launches](../.cache/listbound/idrepeat_live.log), [three index errors](../.cache/listbound/idrepeat_errors.log) and [22 admission cases](../.cache/listbound/idrepeat_admit.log).
- [Entryproof predicate reproduction](../.cache/listbound/idrepeat_returns.log) still shows four wrong results in six cases on Entryproof and none on this diagnostic build. Rerun this first on production.

## Local artifacts and limits

The fresh reduced distribution is `.cache/listbound/idrepeat/dist`. It uses the [matching adapter and ABI](../.cache/listbound/idrepeat_stage.log) from `.cache/listbound/cb_host`, [55 frozen modules](../.cache/listbound/idrepeat_freeze.log) and a [diagnostic link](../.cache/listbound/idrepeat_link.log). All log links refer to local scratch files. Jobs were serial at idle priority with 1% CPU and 64 MiB configured. Windows reported up to 65.0 MiB on the error tests. No production build, full panel, residency estimate or timing claim.

The first attempt reused the [earlier periodic output scratch directory](NATIVE-PERIODIC-OUTPUT-2026-12-20.md). The historical companion runtime, generated build intermediates and four build or scan logs were overwritten. The [recovered executable and manifest](../.cache/listbound/idrepeat_historical.log) matched both original standalone copies and all 106 earlier recipe hashes. Both original programs matched their pinned outputs using separate copies of the historical caches. The older scratch directory supports those cached runs only. Do not use the mixed backup for validation. Verified release baselines were untouched.

## Next steps

The [21 first refusals](../.cache/listbound/idrepeat_remainder.log) comprise ten unsupported imports, five observable driver statements, three class layout failures, two module-name failures and one unsupported list. The [import breakdown](../.cache/listbound/idrepeat_work.log) confirms no unconditional literal failure among the ten. Four import a digest function for array output. Preserve shadowing and initialization effects when evaluating any library boundary. Trace the two mixed driver programs for shared method binding, cyclic input selection and numeric layout before adding new library dependencies. Distinct literal columns still face virtual-slot pressure.

Keep production gates serial when the resource constraint changes. Compare fresh and populated caches against stock, bundled Python and prior releases, separating native completion, worker reuse, child processes and background drain. Include short periods, uneven inputs, replay and planning overhead.
