# Searching for missed native execution

Use `tools/kernel_lab/coverage_search.py` with a trusted, self-contained Python script that prints a deterministic result. The search locates high-cost functions, tries source changes in temporary files, and saves a candidate and a diff if the measurements support it. A later replay asks whether the original script benefits from a compiler change.

### Run a search

Run these PowerShell commands from the repository root. Use a new output directory each time. The included examples take one integer argument. The first argument list drives discovery and the second stays out of candidate ranking.

```powershell
$old = "dist/shared-views-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/flow-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$examples = "tools/kernel_lab/coverage_examples"
$search = "tools/kernel_lab/coverage_search.py"
python $search "$examples/positions.py" --launcher $new --inputs "$examples/inputs.json" --budget 3 --finalists 1 --pairs 8 --output .cache/positions-search
```

For another program, replace the script and supply a JSON file containing argument lists like `[["96"], ["63"]]`. Omit `--inputs` for a script with no arguments. Use multiple input sizes and edge cases, including cases that can falsify a rewrite. The per-process timeout defaults to 60 seconds.

The report contains the baseline profile, compiler rejection sites when available, measured work by function, proposed edits, rejection reasons, and all confirmation timings. The search writes `candidate.py` and `candidate.diff` only for a confirmed candidate. The original stays untouched. A successful search command with no selection is a valid negative result.

### How it decides

1. Measure the unmodified program with stock Python and the selected portable build. Prioritize functions by estimated uncovered time. Partial loop entries receive no whole-function credit.
2. Generate individual edits and combinations of two different edits in the same function. Current rules inline adjacent values, normalize range arguments, change accumulator syntax, exchange list comprehensions and generators, and replace simple accumulation loops with reductions. Default search budget is 12 distinct programs.
3. Compare printed output with the original under stock Python and native execution. Reject a variant unless its target function gains at least one measured kind of native work. Rank surviving candidates by process time on the discovery input.
4. Retest the top two by default. Use fresh processes and rotate the original native script, candidate native script and original stock script. Check native hit counts on every launch. Require a median process speedup of at least 1.10x over the native original, a win against stock, and wins on at least 75% of pairs for **every** input. The default is eight pairs. These are screening thresholds, not statistical guarantees.
5. Review the resulting diff and the compiler decline. Prefer a guarded compiler change that benefits the original program. Replay on the unchanged input before crediting a fix.

The scripts and rewrites run with the current user's permissions. A temporary directory does not isolate side effects. Use deterministic test drivers without external writes, network activity, or dependencies on sibling imports and exact filenames. Print checksums that cover output values, types, order and mutations. Matching stdout alone cannot prove equivalence for unseen inputs, exceptions, object identity, callbacks, finalizers or floating-point behavior. Inlining can duplicate a read, and exchanging an in-place operation for an assignment can change aliasing. No rewrite becomes a production compiler rule automatically.

### Replay a compiler fix

```powershell
python $search "$examples/span.py" --launcher $old --inputs "$examples/inputs.json" --budget 3 --finalists 1 --pairs 8 --output .cache/span-search
python $search "$examples/span.py" --launcher $new --previous $old --inputs "$examples/inputs.json" --recheck .cache/span-search/report.json --pairs 8 --output .cache/span-replay
```

Replay checks the original source and previous launcher hashes, argument lists and original stdout hashes. It runs the original on both builds, ignoring the candidate file. It requires an increase in at least one native counter identified by the search and the same timing gates. It exits 1 if the fix fails. Keep each build's full runtime directory intact. The launcher hash alone does not fingerprint the whole package.

### Results on December 15, 2026

| Experiment | Input 96 | Input 63 | Paired wins |
|---|---:|---:|---:|
| Inline the named window on the previous build | 2.47x | 2.35x | 16/16 |
| Replay unchanged named window on the new build vs previous | 2.12x | 1.91x | 16/16 |
| Inline an index sequence alias on the new build | 2.09x | 1.96x | 16/16 |

The window replay beat stock Python by 1.77x and 1.61x. The separate index alias still prevents native entry. The suggested change removes `positions = order` and feeds `order` directly into the generator. That changed the measured region count from zero to 17,919 on the discovery input. The candidate beat stock by 1.94x and 1.84x. The remaining compiler task is to propagate aliases while preserving observable local bindings and guarding changes to the referenced object.

### Audit whole groups

```powershell
python tools/kernel_lab/coverage_audit.py --previous $old --launcher $new --check-flow --suite slice_examples --samples 6 --explain --output .cache/flow.json
python tools/kernel_lab/coverage_audit.py --previous $old --launcher $new --check-consumers --samples 4 --fail-regressions
```

The slice examples require the local pyperformance 1.14.0 benchmarks. Omit `--suite slice_examples` to use only generated cases. The audit adds a review list for two-build comparisons with four or more samples. A process slowdown of at least 5% with losses in at least 75% of pairs is a possible regression. Extra native work that fails the default timing gates is flagged separately. Add `--fail-regressions` to make possible regressions fail the command. A blank flag means neither rule triggered.

The compiler now separates slice selection, local binding and consumption. It can retain an exact list or tuple snapshot in a local and run builtin reductions, bounded integer accumulation, zipped dot products and selected append loops over the same view. The counters distinguish snapshots retained, slices avoided, shared traversals and inner iterations. Unsupported values and callbacks fall back. The matrix checks expected work independently of timings and compares stock results across forms in the same family.

The old and new builds passed 4/17 and 17/17 work checks respectively. All 15 previous consumer checks passed on the new build. The table shows median process ratios and wins against the previous build. The first two cases are isolated pyperformance loops with synthetic drivers. The other cases are generated.

| Case | vs stock | vs previous | Wins | Review |
|---|---:|---:|---:|---|
| nbody_pairs | 0.745x | 1.010x | 3/6 | extra work without a confirmed win |
| bpe_pairs | 0.986x | 1.000x | 2/6 |  |
| windowsum_direct | 1.015x | 0.963x | 1/6 |  |
| windowsum_named | 0.968x | 1.051x | 5/6 | extra work without a confirmed win |
| windowspan_direct | 1.629x | 0.906x | 0/6 | possible regression |
| windowspan_named | 1.471x | 1.763x | 6/6 |  |
| windowlen_direct | 0.955x | 0.952x | 1/6 | possible regression |
| windowlen_named | 0.731x | 0.893x | 1/6 | possible regression |
| windowtruth_direct | 1.206x | 0.971x | 2/6 |  |
| windowtruth_named | 0.861x | 1.162x | 6/6 | extra work without a confirmed win |
| windowdot_slices | 3.549x | 3.671x | 6/6 |  |
| windowdot_strided | 3.545x | 3.794x | 6/6 |  |
| windowsum_loop | 1.857x | 1.954x | 6/6 |  |
| windowsum_namedloop | 1.571x | 1.800x | 6/6 |  |
| windowsum_stridedloop | 1.854x | 2.134x | 6/6 |  |
| windowpairs_loop | 0.773x | 0.901x | 2/6 | extra work without a confirmed win |
| windowpairs_namedloop | 0.777x | 0.904x | 1/6 | possible regression |
| neighbors_zip | 1.065x | 1.142x | 6/6 |  |
| neighbors_strided | 1.069x | 1.160x | 6/6 |  |

The N-body loop executed 2,328,480 inner steps natively with little process improvement. BPE counting installed no plan. Across 12 standard benchmarks and eight pairs each, the geometric means were 1.001x process and 1.009x job. These results do not establish a general speedup. Four possible regressions remain open. Treat this build as experimental.

All 17 scripts matched stock stdout on cold and repeat ordinary launches. Four cold runs recorded one fewer hit than expected. All repeat launches had the expected counts. All 1,718 archive entries passed integrity checks and matched the extracted build. SHA-256 is `1fde7d827e06282191f4e49031ffeb69cd52e6d1cf6ad12be4c8de41d766cbae`.

### Check native entry across scopes

The coverage auditor can compare the same sum of squares in 16 settings. Ten cases check backedge entry for a range. Six check whole-function entry over a list. The matrix changes the enclosing scope, argument binding or exception handling. It checks each kernel's actual completion counter, compares every script's stdout with stock Python and checks that the variants agree. Use the full matrix for regression testing. Passing `--case` limits the check to the selected cases.

```powershell
$old = "dist/flow-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/discovery-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --previous $old --launcher $new --check-entry --samples 6 --output .cache/entry.json
python $audit --previous $old --launcher $new --suite field --explain --samples 4 --output .cache/field-entry.json
python $audit --previous $old --launcher $new --suite standard --suite planner --samples 5 --explain
python $audit --previous $old --launcher $new --check-flow --check-consumers --samples 1
```

For a trusted script, replace the suite arguments with its path. The field suite uses the local pyperformance corpus. Each invocation of the auditor runs scripts multiple times in subprocesses. The measurements describe `session --native`. Ordinary warm `run` has a separate compilation path.

#### Read a miss

The JSON keeps `reason` for hit accounting and adds `entry` for each executed function-like code object. A profile is grouped by code identity, so multiple closure instances may share a row.

| Entry | What the audit observed |
| --- | --- |
| session inactive | Native session setup returned no session. |
| outside inventory | The active session did not include this code object. |
| filtered | The session's cheap loop and indexed-operation checks rejected this code. |
| call not observed | The code passed the filter but the session recorded no attempt. Check the caller, indirect dispatch and the call budget. |
| deferred | Discovery saw the code but no admission profile was recorded. |
| probed | There was an admission profile. Check the installation and completion counters. |

After the job closes, the worker tries the real regional compiler on code without an installation. A positive `available_regions` means it constructed a plan. A wrapper can intentionally leave a region uninstalled to discover more valuable calls. Local CALL monitoring and native entry on that wrapper conflict.

With `--explain`, a separate job observes first entries and attempts compilation of missed functions with `require_loop=False`. The worker resolves actual module and class bindings, samples the first argument and installs nothing. The `offline_stencil` field distinguishes a plan from a decline, an unresolved binding, a missing observation or an error. An unresolved binding is common for a local closure. Only measured completions receive credit. A plan can fail runtime guards or cost more than interpretation.

For the measured results and remaining gaps, see [the December 15 benchmark notes](BENCHMARK-2026-12-15.md#native-session-entry-audit).

### Check mixed numeric execution

Run the mixed suite on Windows with two portable builds and a stock Python installation. The second command uses a function extracted unchanged from the locally installed FontTools package.

```powershell
$old = "dist/discovery-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/mixed-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --previous $old --launcher $new --check-mixed --samples 7 --output .cache/mixed.json
python $audit --previous $old --launcher $new --suite changing --suite mixed --case mixed_vectors --case mixed_uniform --case mixed_fallback --samples 12 --output .cache/mixed-controls.json
```

The first command checks 32 calls per case. Ten cases require a native completion on every call. The negative control requires zero completions because two mixed columns can multiply two integers before a floating-point addition. The auditor checks stdout against stock Python and compares the separate counter run with each timed launch. Use `mixed_checks` in the JSON report to locate missing entries.

#### How a layout is selected

1. Decode the function once. Treat each eligible scalar or read-only sequence as an independent integer or floating-point input. Opaque arguments such as an unused receiver keep their original representation.
2. Lower candidate signatures using the existing arithmetic, overflow and exception rules. Keep the primary signature and try uniform signatures first. The current limit is four arguments and eight layouts per function. With four varying inputs some combinations remain uncompiled.
3. Follow each integer column's values through loads and copies. A broader layout can pack integers and floats into a double buffer only when every use already converts to floating point. An integer product, comparison, index, exact conversion or unsupported control flow blocks this widening. Keep the strict layouts for the original and uniform cases.
4. At entry, sample exact built-in sequences to choose a candidate. The packing pass checks all items. When a later item invalidates a sampled type, discard the uncommitted buffers and require a broader layout for that column. This retry happens only during packing of exact built-ins, before running the kernel. Each column can force at most one retry.

The current implementation targets small read-only numeric loops. A value outside the supported integer range, a custom numeric type, or an unsupported combination can still fall back to Python. An empty input can also require Python to preserve the original result type. The generated arithmetic test in `tests/test_numeric_layouts.py` compares types, floating-point bit patterns and exception details with unaccelerated execution.

### Check object references and mixed consumers

A loop can use a Python object without knowing its concrete type. For example, `[x for x, tag in zip(xs, tags) if tag is not None]` only needs two streams of references, a pointer comparison, and writes to a private buffer. A later arithmetic operation needs a type check only if execution reaches it.

The reference path keeps a borrowed object pointer in a native word. An exact list or tuple view provides the element storage, length, original owner, and the runtime address of `None`. Identity uses the owner when comparing containers. Iteration reads the storage. The frame keeps the inputs alive under the GIL. A lookup followed by an append can share one helper if the lookup has no other consumer and no branch enters the append. The runtime pins each result reference before allocating the Python list, then copies the pointer array into the list in one operation. Cached code contains no addresses from the input objects.

Index-only reads can also use an exact dictionary. General key tables require checking all stored keys at entry. Supported keys are exact strings, integers, floats, booleans, and `None`. Values can be arbitrary Python objects. A lookup that could invoke a user hook, an invalid index, a missing key, or an unsupported numeric conversion returns control to Python. The compiler declines writes to input storage, arbitrary calls, and overwriting an argument that could release its last reference. This keeps the loop restartable.

```powershell
$old = "dist/refs-copy-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/fields-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --previous $old --launcher $new --check-references --suite ref_external --samples 7 --output .cache/refs.json
python $audit --previous $old --launcher $new --suite field --samples 4 --explain --output .cache/refs-field.json
python $audit --previous $old --launcher $new --check-entry --check-mixed --samples 1 --output .cache/refs-controls.json
python $audit --previous $old --launcher $new --suite field --suite ref_external --suite references --case ref_identity --case ref_zip --case font_nonNone --case ref_mask --case ref_select --case ref_mapping --case decimal_pi --case deltablue --case scimark_mc --case scimark_fft --samples 12 --output .cache/refs-repeat.json
```

The `reference_checks` report requires 48 native completions per positive case and observed fallbacks for oversized integers and sparse general dictionary reads. Omit `--suite ref_external` to run without FontTools. That suite extracts two unchanged library functions and supplies constructed inputs. The field suite separately measures whole drivers. Check `performance_flags` and time-weighted coverage alongside counts. A loop can complete natively every time and still be slower, or account for very little of the program's runtime.

### Check field and indexed projections

The reference matrix includes plain and slotted instances, eight changing receiver types, chained attributes, indexed object fields, heterogeneous rows, filtered fields, and sparse mapping reads. To isolate dictionary performance against the release that ran the gather in Python, use the same `$new` and `$audit` as above.

```powershell
$baseline = "dist/mixed-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
python $audit --previous $baseline --launcher $new --suite references --case ref_mapping --samples 15 --output .cache/refs-dict-baseline.json
```

A field load returns the original object. The runtime checks ordinary attribute lookup, the class hierarchy and the actual storage. It accepts object member slots and live inline instance values. The runtime caches two receiver types per field and shares 32 additional entries across fields. These entries last one invocation. A changed descriptor is checked again on the next call. Custom accessors, missing attributes, replaced instance dictionaries and exhausted layout storage return control to Python before publishing the private result.

Within a read-only traversal the compiler tracks copies of the same reference. A second read can reuse an earlier result when both the receiver and selector still have the same values and execution necessarily passed the first check. Joins, loop headers and operations with unknown effects end this reuse. Indexed reads through nested objects validate each owner at the point of use. In particular, a nested dictionary requires a unicode key table.

A simple projection over the full input can reserve one buffer and perform all reads in a single helper. This requires one invariant field or constant nonnegative row index, or one table indexed by the incoming sequence. More complex traversals keep their individual guards. For batched dictionary gathers the runtime compares the number of entries requiring validation, including deleted ones, against the number of requested lookups. General tables with more than 16 entries and more entries than lookups fall back. This is a cost heuristic. A unicode-only key table has no scan cost.

### Trace a missed loop through its helpers

```powershell
$old = "dist/fields-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/scope-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --previous $old --launcher $new --suite field --suite standard --samples 5 --explain --output .cache/scope-suite.json
python $audit --previous $old --launcher $new --check-entry --check-mixed --check-references --samples 1 --output .cache/scope-controls.json
python $audit --previous $old --launcher $new --suite entry --case entry_float_plain --case entry_float_events --case entry_float_format --suite field --case scimark_fft --samples 9 --output .cache/scope-hot.json
```

For a rejected function, `--explain` replays compilation in a separate process. An inlined helper can reject a plan before the caller reaches its hot loop. When the compiler supplies the matching instruction stream, the replay includes the callee's qualified name and the line in the callee. An outer `CALL` alone can hide a failing operation in a helper. For a plan with zero hits, check the runtime argument and storage guards separately.

The regular runner and the session share `_StencilPlan.entry` and `_StencilPlan.regions`. The plan caches decoded bytecode and loop schedules, including an empty result. Each job resolves its own functions, argument types and module bindings. Callers still choose whether to look for a closed form before attempting whole-function compilation. If the function cannot run natively, a supported range loop can start after its first interpreted iteration.

The entry matrix now checks integer and floating-point outputs independently. Three forms of the same floating-point sum cover a full function, a Python setup that records an event, and a Python result conversion. The latter two require a region hit. They get no whole-function credit. Both routes use the same arithmetic conversions and instruction relocation. A reduction only replaces the index and accumulator after successful completion. Unsupported local types, overflow and division errors leave Python at the original loop backedge.
