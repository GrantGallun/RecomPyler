# Persistent native engine

The portable Windows x64 launcher accepts multiple applications over one private pair of pipes. A host starts `recompyler.exe engine` once. The worker has no listening socket and does not initialize Python. Stop it by closing its input. Each instance handles one request at a time.

## Try it

In the extracted bundle, save the following as `driver.py` next to the executable. Run `.\runtime\python.exe -I driver.py` from the bundle directory. The Python client is optional. Other hosts can speak the binary protocol directly.

```python
import os
from pathlib import Path
from recompyler.engine import NativeEngine

root = Path(__file__).resolve().parent
env = dict(os.environ, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
with NativeEngine(root / "recompyler.exe", env=env) as engine:
    for script, args in [
        ("sum.py", ["10"]),
        ("text_scan.py", ["map-42", "100"]),
        ("calibrate.py", ["135", "3"]),
        ("calibrate.py", ["112", "3"]),
        ("sum.py", ["20"]),
        ("sum.py", ["1_0"]),
        ("sum.py", ["30"]),
    ]:
        r = engine.run(script, args, cwd=root / "examples", timeout=10)
        print(script, r.route, r.returncode, r.stdout, r.stderr)
```

A host can share the client across threads. Requests serialize on a lock. Use distinct workers for concurrent execution or different trust or environment settings. A timeout in seconds starts after acquiring the lock. It terminates the worker and closes the connection. A transport failure also closes the connection. The client never replays a potentially completed request. Inspect any external effects before deciding whether to run it again.

## Execution and state

| Route | Meaning |
| --- | --- |
| child | A fresh process handles planning, unsupported code or an argument guard failure. Cold planning can execute a new native plan inside that child. |
| native | The worker loaded a verified plan and built a native image for this call. |
| reused | The worker executed an existing image with new request data. |
| error | Invalid request, child startup failure or output capture failure. Application side effects may already have occurred. |

The same [native admission and fallback rules](NATIVE-RUN-2026-12-14.md) apply as for `run --native`. Use trusted noninteractive scripts that can skip Python startup hooks. Custom Python settings such as `PYTHONPATH` can force the Python path. The worker inherits its environment at launch. The client accepts an optional replacement environment via `env=`. Relative cache roots resolve from the worker startup directory.

The worker reads the main file and checks its full content and compiler ABI every time it considers native execution. File names, sizes and timestamps alone cannot qualify a hit. The worker checks protection and integrity on admission and keeps up to 16 verified plans, evicting the least recently used. Matching sources may share code across directories. Editing the source changes the key and reverting may reuse a resident image. Deleting the disk cache does not revoke verified resident code. Close the worker to discard it. A new worker verifies disk contents independently.

Each native invocation gets fresh argument slots, lists, dictionaries, recursion state, memoization and vector data bindings. Only executable code and plan metadata survive. Native execution buffers checked output, including supported sequences of unconditional print calls. An unsuccessful guard hands the original request to Python before publishing output.

On a cache miss, the planning child can keep the protected plan file open across publication. The launcher checks the source again, verifies that the cache path still names that file, and authenticates the stored bytes before execution. If the file has changed or the filesystem cannot confirm its identity, the launcher uses the ordinary lookup. This shortcut ends before execution.

## Which scripts can stay native?

Both the engine and `run --native` use the same planner. It can lift setup expressions, private mutations, branches and loops ending in a print. It can also resolve fixed calls with keywords in parameter order and stateless methods whose receiver never escapes or supplies data. Numeric results can include multiple scalar print arguments and supported `float.hex()` returns. The typed compiler must still prove the entire program.

Plain function declarations can follow closed setup expressions when the compiler proves that binding order is unobservable. A single call to a closed zero-argument entry function can use the same argument and output handling as module code. Both forms can use a final `if __name__ == "__main__"` guard.

Generators, comprehensions and unary callbacks share numeric iteration and materialization. For example, `list(map(float, values))` and `[float(x) for x in values]` use the same conversion. A generator can read a captured local with one stable binding. A stored iterator keeps its original input alive across reassignment and sees later mutations of that input. Unproven captures, multiple consumers and possible replay in a loop require Python.

Direct calls, stateless methods, closed local functions and immediately invoked factories can use keywords in parameter order. The planner checks the original signature before introducing private parameters. A numeric reduction can consume a single-use `map` or `filter` over a supported sequence or range. A named callback must meet the same binding checks as a direct helper call. The compiler preserves the distinction between a floating-point left fold and Python's compensated `sum`.

The standalone engine and hosted adapter share checked integer exponentiation. Negative exponents and results outside signed 64-bit range transfer control to Python, including within a comprehension or helper.

For example, the following script takes an immutable snapshot, changes the original list and reads the snapshot through a helper. Try positive, zero and negative arguments. A zero step, invalid argument or other failed check sends the original request to Python before any output.

```python
import sys

def measure(xs):
    return sum(xs[1:]) + min(xs)

values = list(i + 7 for i in range(int(sys.argv[1])))
snapshot = tuple(values)
values[0] = -1
print(measure(snapshot))
```

Homogeneous Boolean, integer and floating-point lists support checked repetition and reductions over columns and slices. Floating-point sums retain the correction term. Unsupported starting values use Python. The compiler may decline when aliases can change a slice during iteration. An empty minimum or maximum and integer overflow trigger Python fallback.

Mixed numeric streams carry a type tag with each value. On the integer fast path, `sum` adds the first float to the integer subtotal before starting compensated addition. On Windows, an integer start or individual integer operand outside the signed 32-bit range can end that fast path before the first float. A subtotal built from smaller integers can still use the full signed 64-bit range. A float start uses compensation immediately. A Boolean start uses ordinary addition. An empty stream preserves the start value. Mixed `min` and `max` keep the first value on ties, including its type and the sign of a floating zero. Comparisons with a float preserve the order of integers above 2⁵³. Unordered comparisons can still require Python.

Comparison results can cross helper calls, stream callbacks and sequence boundaries. For example, if `flags` is a nonempty Boolean list, `sum(flags)` counts true values as an integer and `min(flags)` returns a Boolean. Indexing and printing preserve `True` and `False`. A generator passed to `any` or `all` can stop at the first decisive value. A list comprehension must finish evaluating its elements, including any later exceptions. When a short-circuit expression returns operands of incompatible types, the planner can leave it to Python.

Try `examples/calibrate.py`. Its argument parsing, call into `rp_signals.transform`, relative import from `baseline.py` and arithmetic share one native plan. Run it twice with different arguments. A new worker with an empty cache uses a child to plan the first call.

Local package linking requires `PYTHONNOUSERSITE=1` at both planning and execution. This keeps a host with user-installed import hooks from reusing a plan that assumed standard imports. The setting also disables user-site packages in fallback children. Use a separate worker with the original environment for jobs that need them. Keep the bundled runtime and its startup configuration unchanged.

Local imports must resolve under the script directory to ordinary UTF-8 source files with simple names. Helpers may contain fixed functions, numeric constants and other closed imports. Initializers may be empty, contain a docstring or explicitly re-export names from child modules with relative imports. Aliases and relative imports are supported. Use at most 16 dependency files, 256 KiB each and 1 MiB total. The launcher checks the current import candidates and reads and hashes every dependency on each native hit, including package initializers. Unchanged copies in other directories can reuse the same code. A change invalidates the linked plan as a unit. Keep the files stable while a request is in flight.

Dynamic imports, import effects, ambiguous module resolution, competing extension modules and matching cached Python bytecode can require a child. For a clean source tree, setting `PYTHONDONTWRITEBYTECODE=1` before starting the engine avoids creating bytecode during fallback. Use ordinary Python execution if import hooks, bytecode generation or module state are part of the desired behavior.

## Closed calls and numeric sequences

Private nested sequences can have rows of different lengths, including empty rows, with one common numeric element type. Fixed-width rows can instead mix integers, floats and Booleans when each field keeps its type across rows. Unpacking and constant field selection preserve the individual types. All rows must use the same container type.

A fresh row comprehension can write directly into one flat column. Per-row end offsets preserve boundaries. Reads and writes check negative indices against the selected row. Two empty lists at the same offset still have distinct identities. A selected list stays live through supported helper calls and returns. Element replacement must preserve its type. A copied list or tuple keeps the values observed when the copy was made. A homogeneous list row can grow or shrink through `append`, `insert`, `pop` and `clear`. Saved references identify a row by its ordinal, so moving its data still updates every alias. Edits near the front can move the remaining data and update all later offsets. Resizing mixed rows or changing a row during an active traversal of its elements can require Python.

An integer index supplied at runtime can select an integer, float or Boolean field. The engine carries its type alongside the value through supported arithmetic, comparisons, casts, helper returns and collected columns. A store checks the selected type before changing the row. Sums can combine integers and Booleans or accumulate floats. A change between integer and floating accumulation runs the original script in Python.

Fixed collections that refer to existing lists keep their original owners. Selecting or iterating a row can preserve updates through repeated references. When the compiler cannot prove ownership, shape or mutation behavior it can run the program in Python. The same applies to output that exceeds the private result buffer.

A helper can read a module value initialized once during closed setup. Fixed calls pass the current value along every direct or indirect call path. An alias of a mutable list still refers to the same storage. Rebinding the name, exposing the function or observing identity can require Python.

Use `reversed()` directly in a loop over a range, numeric sequence or supported slice. Immediate numeric reductions can also consume a reverse iterator. Saving the iterator or changing the underlying sequence during traversal can require Python.

Helpers can return a fresh numeric list or tuple, including eligible eager comprehensions. Returning an input list preserves its identity. A copy of a named list gets separate storage. The planner can transfer a fresh helper result into a list or tuple constructor when there is no surviving alias.

A helper can receive a conditionally selected list and an independently selected numeric value. The planner tracks possible destinations and numeric writes separately for each argument. Selecting an immutable tuple from equal-width records projects its scalar fields and preserves references to its lists. A later edit through one of those references affects the original list. Unsupported layouts and unproven mutations still use Python.

A loop can retain earlier numeric lists and tuples while constructing new ones at the same site. When the old value is dead, the next iteration can reuse its storage directly. Otherwise eligible local bindings share an allocation until a new construction needs a distinct buffer. Mutations and length changes stay visible through all aliases of the same list. The planner uses a bounded pool of eight sequence descriptors, including temporary bindings. Unsupported layouts and active cursors that could change owners use Python.

At a checked local read, the compiler follows all incoming paths, including zero iterations, `continue` and `break`. Where a scalar or owned numeric sequence binding remains uncertain, the engine checks it at the read. A missing binding abandons the private computation before output and reruns the original program in Python. This preserves exception ordering and the distinction between a missing global and an unassigned local. A binding check alone cannot protect a virtual record from reuse, so those cases still require Python.

Fixed lists and tuples can hold a mix of integers, floats, Booleans, `None` and supported nested containers. Constant indices and slices preserve the type of each field. Shallow copies retain references to nested lists. A write to a fixed list must preserve the scalar type at that position. The compiler can also prove some identity checks involving list aliases, `None` and bare `object()` markers. Runtime indexing also works on fixed collections of numeric fields. Arbitrary objects and unproven identity can still require Python.

The last print can display a numeric sequence or a supported mixed result. The complete representation is checked before writing. If it exceeds 4,607 bytes before the newline, the original program runs in Python.

```python
import sys

def row(n):
    values = [i * i for i in range(n)]
    return [n, 0.25, True, values]

current = row(int(sys.argv[1]))
saved = current.copy()
current[0] += 1
current[3].append(-1)
print((current, saved, current[3] is saved[3]))
```

```python
import sys

samples = list(range(int(sys.argv[1])))

def differences():
    for i in reversed(range(1, len(samples))):
        samples[i] -= samples[i - 1]
    return samples

print(differences())
```

The planner can inline fixed nested functions and immediately invoked factories when every use is visible. It can bind keyword-only arguments, discard unused inert arguments and handle unobserved variadic parameters after checking the original signature. Calls with ambiguous scope, escaping closures or observable unused arguments can require a child.

Small numeric tuples keep separate integer, float and Boolean fields through helper calls. Immediate zip loops can read unequal-length columns and clipped slices with signed steps. Named windows can share their source across helper calls when every path to a read preserves the snapshot, including later loop iterations. A write that could reach a borrowed read requires fallback. Ordered numeric filters on eager list and tuple generators are supported for simple scalar captures. A guarded float hexadecimal round trip can stay in binary form.

## Fallback and isolation

General imports and arbitrary Python effects still require a child. Eligible Python children can use published function packs, native regions and foreground optimization. They skip detached feedback training. When native launch is disabled by the environment, the child uses ordinary interpreter startup.

A child has its own working directory, interpreter, process globals, standard handles and environment. The worker supplies EOF on stdin and collects stdout and stderr separately. Each child runs in a Windows job. Descendant processes are stopped when the child finishes or the worker terminates. Background services, interactive input and detached work are unsuitable.

By default each child has a hidden Windows console. For pipe-only applications, set `RECOMPYLER_ENGINE_CONSOLE=0` in the worker environment before starting it to skip console creation. Standard streams, exit status and job containment stay the same. Programs that use console APIs, open `CONOUT$` or launch other console applications can observe the difference. Leave the default in place for those programs.

This provides application state isolation for trusted jobs. It is not a security sandbox. Files, network, user credentials, installed packages, caches and OS permissions remain shared. A native crash can interrupt the entire worker. Independent worker lifetimes are appropriate when failures must be isolated too.

## Repeated rows and captured values

Repeating an outer list saves its length at multiplication. Later additions to the original outer list do not change the repeated list. Each selected row still refers to the same underlying object, including after a resize. The planner can reuse a stored range in multiple reductions and capture a loop target inside an immediately consumed generator. Escaping iterators and operations that would expose an unsupported container representation use Python.

An inlined reduction that starts with integer zero can use floating-point arithmetic after the compiler proves the first update always runs on a nonempty traversal. If the traversal is empty, Python preserves the integer result.

The engine can scan slices of numeric rows, construct checked byte sequences from integer streams and build private sets for integer membership and size queries. Python handles byte mutations, direct byte output and iteration that would reveal set order.

On a cold miss the planning child can skip a second lookup of the missing plan. Before any native output, the launcher still validates the current script, dependencies and published plan.

## Application setup and record ownership

The planner can keep private setup statements in order when helpers and data-only classes appear between them. It checks the original declaration site of each reachable method and helper before moving a definition. A factory with a proven return owner can pass that ownership to the driver. The planner never runs class bodies to discover their effects.

Closed records support scalar method defaults, including `None`, and an explicit builtin `object` base. An initialized field can retain another private record or list. Mutations through aliases remain visible. Rebinding reference fields, arbitrary inheritance, observable class initialization and unsupported lifetimes use Python.

Lists of fresh records with numeric or Boolean fields share the indexing, iteration and shallow repetition rules for nested sequences. Record identity follows the original list and normalized position. Repeated copies observe changes to an existing field but keep the length captured at multiplication.

The portable release includes checked-hash bytecode for bundled Python standard-library sources. CPython verifies the source at import, including after relocation. A read-only installation can reuse that bytecode on its first request.

## Ordered effects

An unconditional print can precede a later mutation, declaration or another print. The planner evaluates all arguments in order and takes a snapshot at the call. For example, `print(items, items.pop())` observes the shortened list. A later append cannot change a snapshot. Fixed ASCII separators and intermediate endings are supported. The last output must end in a newline. The wire format limits the complete observation to 512 encoded bytes and 12 fields. Explicit flushing, alternate streams, conditional output and unsupported observations use Python.

A private list, mapping, set or record may be updated by a discarded call or a simple setup loop when binding order and all effects are known. Aliased private maps share their original storage. Numeric conditional expressions can carry their selected type through a comprehension, a copy and subsequent indexed reads and writes.

Before any plan is resident, a worker can skip the initial script hash if the recipe directory is absent. It rechecks that condition on the next lookup. The planning child and the native retry still verify the current source before running a plan.

## Binary protocol v1

All numbers are unsigned 32-bit little endian. Read and write complete frames. The worker sends no greeting. Use binary pipes without text or newline conversion.

- Request header `<4sII` contains ASCII `RPE1`, body length in bytes and string count. The body consists of exactly that many NUL-terminated UTF-8 strings. Send the absolute working directory, absolute script path and zero or more arguments. Empty arguments are valid. The body limit is 1 MiB and the count must be 2 through 4,096. Fallback also has the Windows command-line length limit.
- Reply header `<4sIIII` contains ASCII `RPR1`, Windows exit status, route, stdout size and stderr size. Route values 0 through 3 follow the table above. Read stdout bytes first, then stderr bytes. Each stream is limited to 16 MiB. Overflow fails the request and discards partial output.
- A malformed or truncated header or an incomplete body terminates the worker. Bad strings in a bounded complete frame produce an error reply. Clean EOF between requests closes the worker normally.
