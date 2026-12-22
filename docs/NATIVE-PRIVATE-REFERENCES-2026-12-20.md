# Identity comparisons over private inputs

December 20, 2026 · Windows x64 · Diagnostic build

The [previous scan](NATIVE-SLICE-ROWS-2026-12-20.md) found ten programs that failed the early list-content check. Seven of them only need identity, selection, exact string-key lookup or guarded integer arithmetic. The [current scan](../.cache/listbound/refscan_rescan.log) accepts 128 of 159 pinned programs. Every one of the previous 121 recipes is byte-identical.

## Shared lowering

The [planner](../tools/_native_run.py) attempts a [closed reference pass](../src/recompyler/_native_references.py) before rejecting an unsupported list. It checks a single plain function, its actual arguments, every setup statement and all observations of the result. It works on a copy of the parser tree. Normal code generation retains the original diagnostics.

- Each fresh object or empty mutable container has a distinct integer tag. A binding to that object keeps its tag. None and both booleans have reserved tags separate from CPython’s small integer singletons from −5 through 256. No Python pointer enters a recipe.
- String and byte constants can supply equality keys. Comparing the identity of two potentially pooled equal literals declines. The mapping path requires unique literal string keys and a proven domain for every lookup. Unknown mappings, user-defined comparisons and conversions stay in Python.
- The pass checks setup in source order, including unused expressions. Only proved passive constructions can disappear. Repetition must have a positive literal count. The original combined sequence extent and output trip count are each bounded at 1,048,576. Unknown names, unsupported constructors, duplicate bindings, shadowed builtins, decorators and observable defaults disqualify the rewrite.
- A reference can flow through a direct scan, zip, selection, append, comprehension or map lookup. Only proven identity can become numeric equality. Arithmetic requires an actual integer at every reached position. For equally wide repeated blocks, zip preserves their relative positions even when the counts differ. A singleton identity test can restrict the possible operands on each branch. Unequal widths keep the full domains. No tag representing an arbitrary object may be added or printed.
- A positive output loop may reuse one call when every input is invariant, the function only writes private state and the observations cannot publish a reference. The output loop still appends each scalar or tuple in order. Direct calls, named results and calls passed to append use the same proof.

For each pinned addition the [structural check](../.cache/listbound/refscan_lift.log) found one call in the original 48-iteration loop and one before the unchanged loop after lowering. Replanning the lowered source through the ordinary numeric path reproduced the exact recipe. This is a work count. No process timing was taken.

## Validation

All seven [fresh and executable-only launches](../.cache/listbound/refscan_check.log) matched the pinned stdout hashes. The [worker](../.cache/listbound/refscan_worker.log) matched all 30 additions since Entryproof on a child request, a native request and two reused requests. Three other requests that deliberately fell back to a child recovered the existing recipe afterward.

| Program | One of the 48 observations |
| --- | --- |
| ref_identity | 8192 |
| ref_zip | 20480 |
| ref_guarded_sum | 114688 |
| ref_select | True |
| ref_replace | (32768, True, True) |
| ref_mask | (20480, True) |
| ref_mapping | (32768, True, True) |

The [independent generator](../.cache/listbound/refscan_controls.py) covered 80 sources at five pairs of repeat counts. All [160 process comparisons](../.cache/listbound/refscan_controls.log) matched stock. Fifty sources ran natively both fresh and with the executable alone. Thirty stayed in Python, including misaligned nonnumeric weights, a missing key, an unhashable key, a failing unused expression and a zero-trip driver. [Two further controls](../.cache/listbound/refscan_replay.log) replayed on both new and prepared recipes. Indexing the filtered empty result raised one IndexError with no stdout. An overflowing count produced the exact integer 9223372036854775811.

The [planner regressions](../tests/test_native_references.py) originally [failed to obtain a plan](../.cache/listbound/refs_before.log) on an independent zipped example. The latest build passed [27 reference tests](../.cache/listbound/refscan_tests.log), [5 end-to-end cases](../.cache/listbound/refscan_live.log), [22 admission tests](../.cache/listbound/refscan_readmission.log) and [31 driver tests](../.cache/listbound/refscan_driver.log). The earlier candidate passed [88 binding tests](../.cache/listbound/refs_bindings.log). Its 128 payloads match the final diagnostic set.

## Limits and follow-up

The [diagnostic distribution](../.cache/listbound/refscan_stage.log) used the existing verified adapter digest from the slice candidate and a newly frozen planner. Jobs ran serially at idle priority with 1% CPU and a configured 64 MiB total job limit. The first [size-optimized launcher compile](../.cache/listbound/refs_link.log) exhausted its heap at a reported peak of 65.05 MiB. The [final launcher](../.cache/listbound/refscan_link.log) used disabled C optimization. The first [admission run](../.cache/listbound/refs_admission.log) exhausted memory in a child compiling the stencil module. Refreshing the ignored Python bytecode cache allowed the unchanged tests to pass. The last driver batch reported 64.32 MiB. Continue using smaller groups under the gaming limits.

Of the [31 remaining declines](../.cache/listbound/refscan_remainder.log), twelve stop at observable driver statements. Inspect the record-based cases for shared initialization and field ownership. The wide integer in ref_fallback still requires Python. Never encode a wide numeric value as an object tag in arithmetic. Independently trace the higher-order calls in spectral.

This candidate has no production timing or measured residency result. The [six predicate returns](../.cache/listbound/refscan_returns.log) still give four wrong answers on Entryproof and none on this candidate. Check them first on a fresh production build. Then run serial release audits and whole-process comparisons against stock, bundled Python and prior distributions. Separate resident results, hosted completions and background drain.

