# Searching for missed native execution

Use `tools/kernel_lab/coverage_search.py` with a trusted, self-contained Python script that prints a deterministic result. The search locates high-cost functions, tries source changes in temporary files, and saves a candidate and a diff if the measurements support it. A later replay asks whether the original script benefits from a compiler change.

### Check end-to-end parity against stock CPython

Run the auditor with stock CPython 3.14.4 on Windows x64. The interpreter running the auditor is the stock control. Use the unmodified pyperformance 1.14.0 corpus and the same line endings. With one launcher and no `--paired`, the auditor alternates stock-first and native-first launches for each script. Both use new processes. Native timing includes startup, loading, compilation, diagnostics, execution and shutdown.

```powershell
$exe = ".cache/caller-1216/release/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
$baseline = "tools/kernel_lab/native-work-159.json"
python $audit --launcher $exe --suite standard --suite field --suite numeric --suite planner --suite external --suite changing --suite indexed --suite ref_external --suite gather --suite scan --suite variants --suite views --suite slice_examples --check-mixed --check-entry --check-references --check-flow --check-consumers --samples 8 --require-whole --check-parity $baseline --output .cache/stock-parity.json
```

`--check-parity` takes a prior audit JSON or a compact snapshot. The included snapshot comes from `complete-g`. Each case must run native code, match both SHA-256 hashes and preserve or exceed each function's whole completions and stream steps. Regions must also meet the baseline unless every profiled call of that same region-only function now completes at entry (see below). A missing case, an extra case or a slower process median fails the command. There is no tolerance band. A tie passes and does not count as a pair win. Inspect `parity_checks` for wins, medians and failures. The gate requires at least four samples. Use more repetitions for small differences.

### Compare the same runtime with and without native entry

Use `--paired` on the coverage auditor. For each build and input, it alternates adjacent fresh processes running `session --native` and `session --no-jit`. Both must reproduce the stock stdout. A separate instrumented run verifies entry counts. One pair is a screen. Repeat every apparent loss before drawing conclusions.

```powershell
$exe = "dist/session-d/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --launcher $exe --paired --suite standard --suite field --samples 6 --explain --output .cache/session-review.json
python $audit --launcher $exe --paired --suite indexed --suite variants --suite views --check-consumers --samples 6 --output .cache/index-review.json
```

For the last five drivers, the following comparison checks both stdout and the measured work in each target function. Keep the previous and current launchers in separate folders.

```powershell
$old = "dist/walk-b/recompyler-0.2.0-win-amd64/recompyler.exe"
python $audit --previous $old --launcher $exe --paired --suite field --check-references --check-consumers --case barnes_hut --case tree --case decimal_pi --case ref_fallback --case ref_sparse --samples 16 --output .cache/five-review.json
```

The reference cases keep their historical names and input data. The expected completions rose from zero to 48 each. Collision, custom equality, overflow and custom operator behavior are tested in `tests/test_native_paths.py`. For recursive functions with more native completions than outer calls, the audit counts all entries and applies the estimated fraction to the function's own baseline time only. The time spent in children is accounted for separately.

To isolate the stateful regions, measure the unchanged field drivers. Counts exclude Python work before entering each region.

```powershell
python $audit --launcher $exe --paired --suite field --case scimark_mc --case deltablue --case richards --check-consumers --samples 16 --output .cache/stateful-review.json
```

The work checks require 119,999 native range iterations in `MonteCarlo`, 50,000 ordered transfers over 500 regions in `Plan.execute` and 106,603 predicate checks over 65,790 regions in `schedule`. A hit in a different function cannot satisfy either check.

For repeatable, deterministic scripts with a trained cache and saved layouts, `tune` also tries restoring layouts alone. The script is executed repeatedly. Only use this with workloads where that is safe. Each trial verifies stdout. Five paired wins select layouts over the current function pack. A second five-pair comparison with passthrough determines whether to save the winner. Mixed final timings preserve the previous choice. The route belongs to the same source, cache generation, arguments and environment as the other tuning decisions.

For the ten scripts that had no native completion in `methods-g`, run the targeted replay below. The report includes the first rejected global, attribute or known constructor where available. Review the script line and the hottest unresolved functions together. A successful prefix followed by a Python operator counts as a region.

```powershell
$exe = "dist/session-d/recompyler-0.2.0-win-amd64/recompyler.exe"
python $audit --launcher $exe --paired --suite field --suite numeric --suite references --suite mixed --suite consumers --suite planner --case richards --case deltablue --case decimal_pi --case tree --case scimark_mc --case barnes_hut --case ref_fallback --case ref_sparse --case mixed_custom --case escaping_windows --check-mixed --check-consumers --check-references --samples 8 --explain --output .cache/remaining-review.json
```

To check stateful method reductions and tuple-key updates, use the local pyperformance corpus with the matching launcher. The first command repeats the two affected cases. The second screens every case once.

```powershell
$exe = "dist/session-d/recompyler-0.2.0-win-amd64/recompyler.exe"
python $audit --launcher $exe --paired --suite external --suite slice_examples --check-consumers --case float --case bpe_pairs --samples 14 --output .cache/reductions.json
python $audit --launcher $exe --paired --suite standard --suite field --suite numeric --suite planner --suite external --suite changing --suite indexed --suite ref_external --suite gather --suite scan --suite variants --suite views --suite slice_examples --check-mixed --check-entry --check-references --check-flow --check-consumers --samples 1 --output .cache/coverage-screen.json
```

The consumer checks include `maximize` and `count` when selected. They verify the number of input items processed in the target function so unrelated hits elsewhere in the same script cannot hide a lost reduction. The BPE fixture extracts the counting loop and supplies a repeated vocabulary. Full tokenizer training is outside this test.

In `session_comparisons`, a positive `delta_ms` means native execution added time. The auditor reports a slowdown when at least three quarters of four or more pairs lose and the median paired loss is at least 0.1 ms and 5% of the plain median. This is a screening rule, not a significance test. It applies independently to process time and the job inside that process. The older `performance_flags` comparison remains between two releases.

- A process loss with a fast job points to launch and initialization costs.
- The native session reports time spent finding, compiling and installing plans. The auditor subtracts this timer within each job pair to obtain `residual_ms`. A positive residual can include dispatch, Python work and guards. It does not measure the kernel in isolation.
- A slower job without a completion warrants inspection of admission and guard failures. A slower job with completions needs a targeted comparison of its hot operations.
- A whole call covers a function. It can coexist with uncompiled callers, setup and other functions in the same case. A regional completion earns no whole-call credit.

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

### Measure whole calls and regional execution separately

Use two portable builds with matching Python versions. Supply the local pyperformance corpus with `--corpus` if it is outside the default checkout.

```powershell
$old = "dist/scope-final-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$new = "dist/coverage-checked-1215/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --previous $old --launcher $new --suite standard --suite field --suite numeric --suite planner --suite external --suite changing --suite indexed --suite ref_external --suite gather --suite scan --suite variants --suite views --suite slice_examples --check-mixed --check-entry --check-references --check-flow --check-consumers --samples 1 --output .cache/coverage-suite.json
python $audit --previous $old --launcher $new --suite field --suite mixed --suite references --case pidigits --case widgets --case mixed_uniform --case mixed_fallback --case mixed_three_items --case mixed_custom --case ref_any --case ref_all --samples 11 --output .cache/coverage-hot.json
```

The JSON `execution` array follows launcher order. Each case appears once per build. A case with a completed function counts under `whole` even if the rest of the program ran in Python. A case with only loop completions counts under `region_only`. Other successful cases count under `no_hits`. Errors stay separate. For an individual kernel compare `hits` with `calls`. The time-weighted `coverage` field estimates baseline time inside completed calls and can round to 100% while Python still runs setup and output.

#### When fixed numeric layouts run out

The original mixed suite above describes the earlier build. The current suite retains the name `mixed_fallback` to compare results with that build. It now requires 32 completions for two heterogeneous columns, and `mixed_three_items` requires 32 for three. `mixed_custom` inserts an integer subclass near the end of a list. Its multiplication method returns a literal. The current check requires 32 whole completions and all 1,048,576 pairs. A changed body, reflected subclass or callback can still require a handoff. The negative controls in `tests/test_native_paths.py` check the exact committed prefix and the number of callbacks.

For eligible read-only reductions, a final layout can use the original numeric objects if a fixed representation would lose information. It shares the eight-layout budget. The compiler preserves the primary and uniform layouts, tries proven conversions first, and can use an otherwise redundant slot for references. Exact list and tuple inputs are checked before arithmetic. The native loop calls built-in numeric operations for addition, subtraction and multiplication. Temporaries own their values and loop locals keep results alive across iterations. A plain item read can borrow from its input. No retry changes layout after the loop starts. A nonfinite arithmetic result returns control to Python so its specialized bytecode can determine NaN propagation.

Straight-line code can also unpack several exact tuples at entry. The projection records each source argument, field index and expected width. Integer operations can use arbitrary precision, and a tuple result retains repeated references. The native code still depends on CPython's object runtime.

#### Predicate guards

Session discovery can follow a local class's initializer to a method containing a reduction. A read-only `any` or `all` generator can skip false records, compare numeric fields with literals or other fields, and short-circuit compound tests. Only a consumer that immediately tests truth can merge different operands into a boolean slot. Accessors, overloaded comparisons and user-defined truth tests must run through Python. Generated tests compare results and exceptions across 256 expressions and 70 inputs each.

### Whole functions with a loop fallback

The `outer-1215` launcher can register an indexed reduction at both function entry and the loop backedge. On an entry miss, Python can still run setup and the first iteration, then use the original backedge. An iterator that runs Python is advanced only on that path.

The owner reports total completions in `hits` and the subset that returned directly from function entry in `whole_hits`. The session and the audit subtract this subset when reporting regional completions. In the JSON rows, `hits` is exclusively whole-function completions. A fully native reduction over 100 rows reports one hit, zero regions and work across all 100 rows. A one-view reduction that first runs one iteration in Python and then completes every remaining row natively reports zero hits, 99 regions and 99 views.

The compiler can skip a temporary slice allocation when the entire function proves that the local is only consumed by the reduction. It still verifies exact outer list or tuple storage, built-in bindings and the original bounds. If arithmetic overflows, an input needs Python, or a callback becomes pending, it restores the unbound loop variable and discards the tentative result. It publishes work counters only for successful execution. The loop path materializes snapshots for later reads when the rest of the function still runs in Python.

The range planner shares polynomial coefficients and the exact integer sum implementation between the backedge and whole-call paths. Whole-call admission checks accumulator initialization, bound loads and the return. A custom index, zero step or empty range goes through Python to preserve callbacks, exceptions or the original accumulator object. The session still reports a closed form when that formula completes at entry.

For scalar recursion, the same native call helpers handle one or two integer arguments with an optional invariant receiver. Method dispatch requires ordinary attribute lookup, the current Python function on the type, and no instance override. The compiler only accepts a receiver used to call that method. It does not use this rule for recursive walks through changing child objects.

Reproduce the full audit above with `$old` set to the checked launcher and `$new` set to `dist/outer-1215/recompyler-0.2.0-win-amd64/recompyler.exe`. The current entry, consumer and flow checks require the new whole-function results.

### Checking a region that moved to function entry

Use the current launcher for the [December 16 results](BENCHMARK-2026-12-16.md). The older builds above reproduce their historical measurements. The pinned `native-work-159.json` still describes the original regions.

Add `--require-whole` to `--check-parity BASELINE` to detect a return to regional execution. This covers 40 target functions across the original 38 region-only scripts. It checks each function against its own profile count. It leaves the existing mixed case, `tree`, subject to its original whole-call and region floors. Omit this flag when reproducing a historical regional build.

A region count can fall to zero when every profiled call of the same function returns from native entry. The parity check accepts that change only if the original profile had regions and no whole calls, the new whole count equals the positive profile call count, and all other tracked work meets its old floor. A partial conversion, a missing call count, or a hit in another function cannot replace lost regions. Separate consumer checks assert the new whole counts on the promoted shapes. Source and output hashes must still match.

Parse a producer and the uses of its result independently. For instance, a projection can feed a subscript reduction or a tuple hash. Prove the outer setup and return around the existing inner plan. Validate even unused indices before dropping a temporary. If code can observe the result, build it with owned references or decline before committing any work. For closed forms the scan counter measures logical updates, including repeated operations eliminated by the formula.

### Measuring suspended generators

The worker reports `native_yields` and `native_resumes` independently of `hits` and `regions`. Count a whole generator activation only when native execution runs from entry or normal resume to the next yield or final return. A region entered at a backedge can suspend without completing a whole activation. Do not add suspension counters to the number of calls.

For both board sizes, require one projection, yield and normal resume per permutation, including the first tuple. Require one more completed activation than yields for final exhaustion. Check the filtering consumer independently for all rows tested, each matching yield, and exhaustion. Neither function may leave any regions in this check. The pair-counting check also includes the first row, both views per row, and every increment. The original source, output and work baseline stays fixed.

The `escaping_windows` check requires all 25,600 logical windows and zero bound lists. Independent scalar cells preserve the observed snapshot values. Tests that return entire windows still require independent materialized objects. The `deltablue` check counts both callers of `Plan.execute` and includes empty actions in the 60,800 logical steps.

### Ranking execution cost and counting instructions

Use a CPython 3.14 host with the remote unwinder and a matching portable runtime. Run trusted, deterministic, single-threaded scripts. Each diagnostic pass re-executes the script. For example, run these commands from the repository root.

```powershell
$exe = ".cache/work-final/release/recompyler-0.2.0-win-amd64/recompyler.exe"
$prev = ".cache/caller-1216/release/recompyler-0.2.0-win-amd64/recompyler.exe"
$audit = "tools/kernel_lab/coverage_audit.py"
python $audit --launcher $exe --work-profile --samples 6 --output .cache/profile.json .cache/parity-1215/fixtures/meteor.py
python $audit --launcher $exe --previous $prev --suite reuse --paired --samples 12 --fail-regressions --output .cache/reuse.json
```

The `--work-profile` switch includes paired measurements and adds two independent passes for the current build. Read `cases[case].work_profile` in the JSON output.

- Start with the median native job time. `saved_ms` subtracts it from the same runtime's no-JIT job median. A negative result means native entry cost more on this measurement. The compile timer is part of the native job. The process residual includes everything outside the job timer.
- `bytecodes` records dynamic CPython INSTRUCTION events by code identity, baseline opcode and source line. The counter runs without native entry because monitoring can disable the optimized path. A builtin may read a million elements in one CALL. These events cannot be interpreted as retired processor instructions or as the number of instructions removed.
- `returns` groups exact builtin container sizes by producer and caller location. This measures logical result volume. An alias counts again. Check escape, identity, exception and mutation behavior before replacing any allocation.
- `native.locations` samples the active stack of a separate native worker. Each sample goes to the innermost script frame, with an external Python callee marked separately. The worker must match stdout and native entry counts. A native routine can leave its frame at an entry instruction while executing. Treat the line as the observed frame location. The sample share and `job_weight_ms` prioritize investigation only. The weight scales the share by the job median, includes setup and is not an exclusive timer. Samples outside the script stack are excluded. Very short jobs can have no samples.
- In the existing per-function `builds[-1].rows`, inspect `view_reads` for source values examined by successful scalar view plans (including prefix setup), `reused_views` for queries served by summaries, and `widened_hits` for successful bounded conversions. Logical views and stream work remain independent. These counters default to zero for older builds.

The separate `reuse` suite includes increasing, reversed and scattered windows, unique and tiny controls, and mixed arithmetic with and without a late bound failure. It leaves the pinned 159-case baseline intact.

### Return demand and physical work

Run the independent consumers against two portable builds with the same launcher flags.

```powershell
$exe = ".cache/demand/release/recompyler-0.2.0-win-amd64/recompyler.exe"
$prev = ".cache/work-final/release/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/coverage_audit.py --launcher $exe --previous $prev --suite demand --paired --samples 12 --output .cache/demand/results.json
```

Inspect the producer row in the latest build. The fixed work baseline still tracks logical stream steps and native completions. These additional counters describe the whole-call pair producer only. Older builds report zero for unavailable counters. Neither a regional fallback nor an interpreted call contributes to these materialization counts.

| Counter | Meaning |
|---|---|
| `projected_calls` | Directly consumed lengths, pairs or fields |
| `reused_calls` | Calls returning a complete, privately owned previous list |
| `checked_pairs` | Pair comparisons attempted during validation, including mismatches |
| `prefix_pairs` | Previously verified tuples reused in newly built output lists |
| `materialized_pairs` | New pair tuples in completed whole-call results |

Check the caller and the producer separately. A fused return does not establish native execution of the rest of the caller. A discarded speculative allocation is outside the successful-result counters. These counts measure program operations, not processor instructions.

### Measuring data dependencies

The independent `dependencies` suite uses unchanged data, sparse writes through an alias, changes on every iteration, nested rows, zipped arithmetic and indexed numeric kernels. For example, run the following from the repository root.

```powershell
$exe = ".cache/deps/release/recompyler-0.2.0-win-amd64/recompyler.exe"
$prev = ".cache/demand/release/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/coverage_audit.py --launcher $exe --previous $prev --suite dependencies --paired --samples 12 --output .cache/deps/recheck.json
```

Read the dependency counters on each function's current build row.

| Counter | Meaning |
|---|---|
| `dependency_hits` | Accepted snapshots. A stencil can accept more than one packed argument per call. An indexed hit covers a complete dependency group. |
| `dependency_invalidations` | Content, shape or layout mismatches, including those successfully repaired |
| `dependency_slots` | Ordered leaf references and row boundaries covered by clean hits |
| `dependency_epoch_hits` | Clean storage generations accepted for individual spans |
| `dependency_epoch_slots` | Pointer slots whose direct comparisons were skipped by those span checks |
| `dependency_repairs` | Successful repairs. Each pack counts independently and a reduction counts once for the whole argument group. |
| `dependency_changed_slots` | Changed input positions in repaired dependencies. Repeated aliases contribute once for each occurrence. |
| `dependency_recomputed` | Reconverted pack entries, distinct updated product indices or affected windows in successful repairs |
| `dependency_dirty_spans` | Spans successfully checked using a known set of written pages |
| `dependency_dirty_slots` | Live pointer slots covered by those pages, including unchanged slots on the same page |
| `dependency_skipped_slots` | Live pointer slots outside those pages. Excludes entire spans skipped by a clean generation. |

These are logical verification counts. Failed comparison prefixes, capture and release are outside the slot count. Keep them separate from full tuple inspections, materializations and dynamic baseline bytecodes. Check actual job time and process time as well. A new native completion is counted even when it returns a cached scalar, and stream steps continue to measure logical iterations.


For a paired experiment on the write-watch fork, use the same executable on both sides. The switch applies only to the candidate, including its counter worker. The report records the request in `list_epochs_requested`. Check the generation counters for actual use. An older fork still runs with direct comparisons. A span can pass before a later argument fails, so the span counters also include work avoided on partial matches.

```powershell
python tools/kernel_lab/coverage_audit.py --previous $exe --launcher $exe --list-epochs --suite dependencies --samples 12 --output .cache/epochs/comparison.json
```


The `dependencies` suite includes dense reversals, overlapping edits, changing float columns and repeated aliased rows. To measure incremental updates on the same PGO runtime with page tracking disabled, compare the previous adapter with the current one.

```powershell
$prev = ".cache/epochs/compatible/recompyler-0.2.0-win-amd64/recompyler.exe"
$exe = ".cache/delta/release/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/coverage_audit.py --previous $prev --launcher $exe --suite dependencies --samples 12 --output .cache/delta/recheck.json
```

To isolate the benefit of dirty pages, enable generation tracking on both sides. Use the same executable so the allocator, compiler and code under test stay fixed. The previous side uses generation checks followed by full comparisons on writes. The candidate requests dirty pages. Both flags record the request, so check the counters to confirm that the fork actually provided the feature.

```powershell
$exe = ".cache/ranges/release/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/coverage_audit.py --previous $exe --launcher $exe --compare-dirty-pages --suite dependencies --samples 12 --output .cache/ranges/recheck.json
```

## Automated operation coverage

Use the [native coverage loop](NATIVE-COVERAGE-LOOP.md) to compare portable releases on generated stream variants, replay trusted scripts, rank remaining fallbacks and check the pinned application panel.
