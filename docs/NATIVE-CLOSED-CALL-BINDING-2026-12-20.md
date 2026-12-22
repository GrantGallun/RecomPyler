# Shared argument binding in closed programs

December 20, 2026. Isolated experiment following [bounded output](NATIVE-CLOSED-OUTPUT-FIELDS-2026-12-20.md). TrainReach remains the verified release.

## What changed

The source rewriter could normalize a simple keyword-only function by removing unobservable bindings. A function with a live variadic parameter, shared mutable default or effectful default needed its original call semantics. The closed frame path rejected keyword-only parameters before it could inspect the body.

The [patch](../.cache/publishcost/binding.patch) adds one argument binder in _native_tree.py. It accepts values already supplied by the caller, assigns positional and keyword-only parameters, applies defaults and collects extra positional and named values. A positional-only name can also appear in the extra keyword dictionary. That occurrence cannot satisfy a missing positional argument. Duplicate assignments, non-string keys and missing or unexpected parameters decline.

The source pass keeps values in caller order. It still checks whether unused arguments can be erased, rejects observable changes to evaluation order and avoids recreating a live object default. The bytecode pass stores positional and keyword-only defaults when executing the definition. It then lays out evaluated arguments in the callee's local order, before the optional variadic tuple and dictionary. Methods bind the receiver first. Calls supplying exactly the fixed positional arguments reuse their evaluated list, with the frame still creating separate locals.

Only the closed frame implementation opts into prebound keyword-only and variadic slots. The ordinary scalar frame keeps its restriction. The planner records top-level keyword-only declarations during its existing traversal. A module with a single final print must also make an actual module-level call to a keyword-only function to qualify for the new program path. An unused declaration or unreachable call alone does not qualify.

## Evidence

| Check | Result |
| --- | --- |
| [12 valid and nine invalid snippets](../.cache/publishcost/bindingcheck.py) | The [parent](../.cache/publishcost/binding-before.log) planned two valid programs through other passes. The [candidate](../.cache/publishcost/binding-final.log) planned all 12. All closed outputs matched Python across 34 hosted field calls. Both versions declined all nine invalid calls. |
| [Binding matrix](../.cache/publishcost/bindmatrix.py) | [440 comparisons](../.cache/publishcost/bindmatrix.log) across eight signatures, five positional argument counts and 11 keyword orders. The frame layout and the source pass agreed with CPython 3.14.4 on 132 valid calls and 308 argument errors. The source check also verified which extra arguments it proposed to erase. |
| [Direct integer-return cases](../.cache/publishcost/binddirect.py) | The [parent](../.cache/publishcost/bind-direct-before.log) declined all 16. The [candidate](../.cache/publishcost/bind-direct.log) ran the unmodified integer-return rows through the bundled adapter. All 16 recorded native hits with exact values. |
| [Independent cases](../.cache/publishcost/bindfresh.py) | [Nine exact results and two guard exits](../.cache/publishcost/bind-fresh.log) across 42 hosted calls. Cases included generator defaults shared between suspended instances, redefinition, closures, method receivers and keyword order. An overflow and a division by zero exited before output. Five fixed calls in the mixed loop reused the input list. |
| [Bundled private parser](../.cache/publishcost/private-binding.log) | All 104 earlier recipes were byte-identical. The 18 membership and nine output examples retained their selections. All ten new call plans selected the closed program path. |
| Tests | [106 focused tests](../.cache/publishcost/binding-tests.log) and [114 earlier source and lazy binding tests](../.cache/publishcost/bind-legacy.log) passed. The runs excluded 39 worker and three portable checks. |

The [hosted field harness](../.cache/publishcost/outfields.py) executes guarded machine arithmetic and assembles output in Python. An invalid call declined at planning still needs to raise at the original point on Python replay. The targeted results do not establish application reach or launch speed.

## Integration

[Manifest](../.cache/publishcost/binding.json) for SHA-256 `7bd2270f3c690bd14ae518406e0074d13a977dd1b39acfa55d6a7beffb9a9ec9`. The [disposable replay](../.cache/publishcost/bindingstack.py) applied ten patches in stack-595712 and checked 29 normalized hashes and Python syntax. This patch changes tools/_native_run.py, src/recompyler/_native_tree.py, _native_bindings.py, _native_closed_frames.py, _stencil_frames.py and _native_programs.py. It adds tests/test_closed_call_binding.py.

On a matching package, check the 12 worker examples through first child, native and reused routes. Include errors after earlier output, side effects in omitted defaults, duplicate keys across unpacked dictionaries and an unstarted generator with a missing argument. Compare the parent and candidate on successful mixed calls, failed binding, fixed calls and unrelated scripts. The declaration check and common binder can add planning cost. Verify cold and populated process launches against stock, bundled Python and prior releases, with resident reuse and drain reported separately.
