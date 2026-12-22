# Private record projections

December 20, 2026

The [reference scan pass](NATIVE-PRIVATE-REFERENCES-2026-12-20.md) now handles a single field through nested records, singleton cells and repeated sequences. The [offline scan](../.cache/listbound/fieldview_rescan.log) accepts 135 of 159 pinned programs. It preserved all 128 prior recipe hashes and added ref_fields, ref_filtered, ref_indirect, ref_nested, ref_polymorphic, ref_rows and ref_sparse.

## When a field can share a column

The [setup proof](../src/recompyler/_native_reference_shapes.py) uses the [ordinary record layout checks](../tools/_native_run.py). Only a direct store of the sole payload parameter is eligible. A plain and a slotted class may share a path. A small family of derived classes requires a known base, a safe generated name and an empty namespace. Unknown methods, hooks and observable initializers stop the transformation, including those in setup statements whose values never reach the output.

A block holds a period of leaf identities, its repeat count and a path to the leaf. A slice uses Python range clipping and the signed stride to compute its period. The proof only expands an incomplete period for windows of at most 256 elements. It bounds the combined logical extent of the setup at 1,048,576. Both arms of an index-dependent choice must prove the same layout and values. The compiler can drop a uniform range lookup only if every possible integer key is covered.

The [consumer proof](../src/recompyler/_native_references.py) requires every field or singleton step. It preserves indirect indexing and filters. A direct unfiltered projection can pass its existing identity column through to the caller. Only length and individual leaf observations may see this sequence. Any escape of the sequence or of a record identity invalidates the proof. The original source still undergoes compilation checks. There are no new interpreter calls, runtime helpers or recipe operations.

## Evidence

These are local diagnostic runs. The Windows job limited the full process tree to 64 MiB of commit and 1% CPU at idle priority. Tests ran serially. The launcher used /Od, with an existing matching host adapter. The [stage](../.cache/listbound/fieldview_stage.log), [freeze](../.cache/listbound/fieldview_freeze.log) and [link](../.cache/listbound/fieldview_link.log) logs identify the build in `.cache/listbound/fieldview/dist`. No production artifact was replaced.

The [first projection build](../.cache/listbound/projection_rescan.log) materialized a list for each direct projection. The [recipe comparison](../.cache/listbound/fieldview_sizes.log) reconstructed each old recipe and checked its hash before comparing the two versions. Four changed and 131 stayed byte-identical.

| Per direct projection | First build | With sharing |
| --- | ---: | ---: |
| Slots | 45 | 39 |
| Array entries | 5 | 4 |
| Instructions | 65 | 55 |
| Payload bytes | 1,865 | 1,581 |

This applies to ref_fields, ref_nested, ref_polymorphic and ref_rows. [All seven calls](../.cache/listbound/fieldview_lift.log) moved outside the 48-step output loop, with the loop preserved. Compiling the rewritten numeric source gave identical recipe bytes. The [seven source and output hashes](../.cache/listbound/fieldview_check.log) matched on fresh native launches and again from populated caches with just the executable.

The first build matched stock twice per source for [98 record variants](../.cache/listbound/projection_variants.log) and [80 reference controls](../.cache/listbound/projection_controls.log). These include signed strides, partial periods, aliases, inherited and slotted classes, missing keys and failures in unused setup. Of the record variants, 46 ran natively. The 52 Python routes include ten longer literal columns that the numeric compiler declined. Avoid treating those declines as required behavior. [First](../.cache/listbound/fieldview_prior.log) and [second](../.cache/listbound/fieldview_new.log) planners both accepted 96 of the combined 178 inputs. [All 28 changed recipes](../.cache/listbound/fieldview_deltas.log) matched stock again on fresh and executable-only launches. The other 150 inputs kept their prior recipe hashes or refusal decisions.

[29 record tests](../.cache/listbound/fieldview_record.log), [27 identity tests](../.cache/listbound/fieldview_tests.log) and [four launcher tests](../.cache/listbound/fieldview_live.log) passed. The [private worker](../.cache/listbound/fieldview_worker.log) matched all 37 additions since Entryproof through child, native and two reused calls. Three recovery cases took child, native, child and reused routes with stock output.

The [first build](../.cache/listbound/projection_replay.log) replayed a single IndexError with no partial output and returned the exact wide integer 9223372036854775811 on both fresh and populated caches. [22 admission tests](../.cache/listbound/projection_readmission.log) passed on that distribution. The [sharing build replay](../.cache/listbound/fieldview_replay.log) passed both IndexError comparisons. Available system memory fell below the launch guard before the wide arithmetic comparison. When memory recovered, [both replay cases](../.cache/listbound/fieldview_retry_replay.log) passed with empty and populated caches. All [22 admission checks](../.cache/listbound/fieldview_retry_readmission.log) passed, bringing this build to 82 focused tests.

## Remaining work

The [24 refusals](../.cache/listbound/fieldview_remainder.log) group by first stopping point. Ten reach early source validation, five have observable driver statements, three lack a class layout, three stop at list checks, two have unbound or observable module names and one lacks a call specification. These labels do not establish the root cause. Trace the long literal columns through the common sequence builder, including cases with partial final periods. Also investigate spectral’s higher-order argument binding. Keep wide arithmetic in ref_fallback on Python until its exact value can be represented.

The [predicate regression](../.cache/listbound/fieldview_returns.log) still reproduces four wrong answers in six checks on Entryproof. This candidate matched all six. Recheck [inlined any and all returns](NATIVE-INLINE-RETURNS-2026-12-20.md) first on the next production build. Run the full serial audit, independent controls, fresh and populated processes against stock, bundled Python and the previous release, then the residency panel with background drain reported separately. No timing or production residency conclusions follow from the diagnostic counts.
