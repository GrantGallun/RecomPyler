"""Experimental CPython 3.14 loop entry for independent NumPy recurrences.

Match the actual bytecode, then guard the live bindings at the range call.
Only the private arrays change during speculation. A declined entry leaves
the original loop in charge of errors, warnings and partial results.
"""
import os
import sys

_UNBOUND = object()
_RANGE = type(range(0))
_SIMD_OPS = frozenset(("add", "subtract", "multiply", "divide", "square", "sqrt",
                       "minimum", "maximum", "negative", "absolute", "fabs",
                       "rint", "floor", "ceil", "trunc", "reciprocal"))


def _operand(op, module, kind):
    if op.opname in ("LOAD_SMALL_INT", "LOAD_CONST") and type(op.argval) is kind:
        return op.argval
    if op.opname in (("LOAD_NAME",) if module else ("LOAD_FAST", "LOAD_FAST_BORROW")):
        return op.argval
    return None


def _match(ops, pos, module):
    """Match the range header, body and an unambiguous line for resuming Python."""
    header = ops[pos]
    if not header.starts_line or header.argval != "range":
        return
    if module:
        if header.opname != "LOAD_NAME" or ops[pos + 1].opname != "PUSH_NULL":
            return
    elif header.opname != "LOAD_GLOBAL" or not header.arg & 1:
        return
    start = pos + (2 if module else 1)
    limit, call, get, loop, index = ops[start:start + 5]
    steps = _operand(limit, module, int)
    if (steps is None or call.opname != "CALL" or call.arg != 1 or get.opname != "GET_ITER"
            or loop.opname != "FOR_ITER"):
        return
    store = "STORE_NAME" if module else "STORE_FAST"
    if index.opname != store:
        return
    stop = start + 5
    while stop < len(ops) and ops[stop].offset < loop.argval:
        stop += 1
    back, end, pop, after = ops[stop - 1:stop + 3]
    if (back.opname != "JUMP_BACKWARD" or back.argval != loop.offset
            or end.opname != "END_FOR" or end.offset != loop.argval or pop.opname != "POP_ITER"
            or not after.starts_line or not after.line_number
            or after.line_number <= header.line_number
            or any(op.line_number == after.line_number for op in ops[:stop + 2])):
        return
    from ._array_program import lower
    program = lower(ops[start + 5:stop - 1], index.argval)
    if program:
        return after.line_number, steps, index.argval, program


def plans(code):
    if ("range" not in code.co_names or len(code.co_code) > 16384
            or code.co_exceptiontable or code.co_cellvars or code.co_freevars
            or code.co_flags & (0x20 | 0x80 | 0x200)):
        return {}
    module = code.co_name == "<module>"
    if not module and not code.co_flags & 1:
        return {}
    import dis
    ops = tuple(dis.get_instructions(code))
    found = {}
    for pos, op in enumerate(ops):
        if op.opname in ("LOAD_NAME", "LOAD_GLOBAL") and op.argval == "range":
            try:
                plan = _match(ops, pos, module)
            except (ValueError, IndexError):
                continue
            if plan:
                found[op.offset] = plan
    return found


def _bind(frame, np, core, program, steps):
    """Resolve every source at entry, including read-only arrays and constants."""
    local, namespace = frame.f_locals, frame.f_globals

    def lookup(ref):
        if ref[0] == "constant":
            return ref[1]
        return (namespace if ref[0] == "global" else local).get(ref[1])

    from ._array_program import ALIASES
    for ref, name in program.calls:
        if lookup(ref) is not np or vars(np).get(name) is not vars(core).get(ALIASES.get(name, name)):
            return
    for key in program.outputs:
        if key in local and local[key] is not None and type(local[key]) is not core.ndarray:
            return

    values = []
    arrays = set()
    shape = None
    for slot, ref in enumerate(program.bindings):
        if ref is None:
            values.append(None)
            continue
        value = lookup(ref)
        if type(value) is core.ndarray:
            if (not value.ndim or value.dtype != np.dtype("float64")
                    or value.dtype.metadata is not None or not value.flags.c_contiguous
                    or not value.flags.aligned or value.size < 65536
                    or value.size * steps < 4_000_000
                    or (shape is not None and value.shape != shape)
                    or not core.isfinite(value).all()):
                return
            shape = value.shape
            arrays.add(slot)
            values.append(value.reshape(-1))
        elif slot < len(program.outputs):
            return
        elif ((type(value) is float and core.isfinite(value))
              or (type(value) is int and abs(value) <= 2**53)):
            values.append(value)
        else:
            return
    if shape is None:
        return
    instructions = []
    for name, inputs, output in program.operations:
        fn = vars(core).get(name)
        # A Python scalar-only subexpression has different promotion and
        # exception rules. Every lowered operation must consume an array.
        if type(fn) is not np.ufunc or arrays.isdisjoint(inputs):
            return
        arrays.add(output)
        instructions.append((fn, inputs, output))
    return shape, values, instructions


def _chunk(np, core, program, values, instructions, steps, start, stop):
    """Resolve buffer references once, outside the iteration loop."""
    nout = len(program.outputs)
    slots = []
    for i, value in enumerate(values):
        if value is None:
            value = core.empty(stop - start, dtype="float64")
        elif type(value) is core.ndarray:
            value = value[start:stop]
            if i < nout:
                value = value.copy()
        slots.append(value)
    slots.extend(core.empty(stop - start, dtype="float64") for _ in _RANGE(program.buffers))
    bound = [(fn, slots[args[0]], slots[args[1]] if len(args) == 2 else None, slots[out])
             for fn, args, out in instructions]
    # _evaluate admits only the default policy. Subnormal results are
    # observable, but underflow alone would not have emitted a warning.
    with np.errstate(all="raise", under="ignore"):
        for _ in _RANGE(steps):
            for fn, left, right, dest in bound:
                if right is None:
                    fn(left, out=dest)
                else:
                    fn(left, right, out=dest)
    return slots[:nout]


def _native(core, program, values, shape, steps, workers, split=None):
    """Use independent destinations so an FP failure can replay in Python."""
    if (len(values) + program.buffers > 64
            or any(name not in _SIMD_OPS for name, _, _ in program.operations)
            or os.environ.get("RECOMPYLER_ARRAY_SIMD") == "0"):
        return
    from _recompyler_adapter import adapter
    execute = getattr(adapter, "run_array_simd", None)
    if execute is None:
        return
    results = tuple(core.empty(shape, dtype="float64") for _ in program.outputs)
    prefix = 0
    ops = program.operations
    if split is not None and split.register_ops and getattr(adapter, "ARRAY_SIMD_PREFIX", 0):
        # The x64 emitter has six volatile registers. Wider schedules may
        # reload spilled values and cannot keep the prefix live for free.
        names = {op[0] for op in ops}
        masks = bool(names & {"absolute", "negative", "fabs"}) + ("reciprocal" in names)
        # A single cheap, independent instruction can overlap the recurrence.
        # Extending its live range slowed the arithmetic control in paired runs.
        costly = len(split.once) > 1 or split.register_ops[0][0] in ("sqrt", "divide", "reciprocal")
        if costly and len(values) + program.buffers + masks <= 6:
            prefix = len(split.once)
            ops = split.register_ops
    args = (ops, tuple(values), results, program.buffers, steps, workers, True)
    elapsed = execute(*args, prefix) if prefix else execute(*args)
    if elapsed is False:
        raise FloatingPointError("replay array loop")
    if elapsed is not None:
        return results, workers, steps, elapsed, prefix


def _split_run(np, core, program, values, instructions, shape, steps, workers, split):
    """Pay for invariant NumPy calls once, then retry SIMD on the recurrence."""
    body = split.repeat
    # Keep extra full-size arrays bounded. Charge only materialized edges
    # into the repeat loop, not named results already required at exit.
    extra = sum(ref < 0 and ref not in split.finals for ref in body.inputs)
    if extra + body.buffers > program.buffers + 1:
        return
    data = dict(enumerate(values))
    keep = set(body.inputs) | set(split.finals)
    named = {}
    with np.errstate(all="raise", under="ignore"):
        for i, args in split.once:
            # Allocate the original shape for named outputs so they own
            # their data. All internal buffers and input views are flat.
            result = core.empty(shape, dtype="float64")
            instructions[i][0](*(data[a] for a in args), out=result.reshape(-1))
            if ~i in split.finals:
                named[~i] = result
            if ~i in keep or ~i in split.free_after:
                data[~i] = result.reshape(-1)
            for a in set(args):
                if split.free_after.get(a) == i:
                    del data[a]
            del result
    inputs = [data[ref] for ref in body.inputs]
    ops = [(vars(core)[name], args, dest) for name, args, dest in body.operations]
    run = _native(core, body, inputs, shape, steps, workers)
    if run is None:
        run = _numpy(np, core, body, inputs, ops, shape, steps, workers)
    outputs, workers, steps, elapsed, _ = run
    named.update((split.finals[k], array) for k, array in zip(body.outputs, outputs))
    return [named[ref] for ref in split.finals], workers, steps, elapsed, len(split.once)


def _evaluate(frame, plan, repeats=1):
    _, steps, index, program = plan
    local, namespace = frame.f_locals, frame.f_globals
    # LOAD_NAME checks locals first and can invoke arbitrary mapping hooks.
    # Only use the module fast path for a single ordinary namespace.
    if frame.f_code.co_name == "<module>" and (local is not namespace or type(local) is not dict):
        return
    if type(steps) is str:
        steps = local.get(steps)
    if type(steps) is not int or not 8 <= steps <= 4096:
        return
    if (sys.gettrace() is not None or sys.getprofile() is not None
            or namespace.get("range", frame.f_builtins.get("range")) is not _RANGE
            or (index in local and type(local[index]) is not int)):
        return
    # A line jump initializes unbound fast locals. All writable slots are
    # populated before the jump, but other unbound locals must stay unbound.
    if local is not namespace and any(k != index and k not in program.outputs and k not in local
                                      for k in frame.f_code.co_varnames):
        return
    np = sys.modules.get("numpy")
    core = sys.modules.get("numpy._core._multiarray_umath")
    if (type(np) is not type(sys) or type(core) is not type(sys)
            or np.geterr() != dict(divide="warn", over="warn", under="ignore", invalid="warn")):
        return
    binding = _bind(frame, np, core, program, steps)
    if binding is None:
        return
    from threading import active_count, current_thread, main_thread
    if active_count() != 1 or current_thread() is not main_thread():
        return
    shape, values, instructions = binding
    n = next(v.size for v in values if type(v) is core.ndarray)
    workers = min(os.process_cpu_count() or 1, 8, n // 24576)
    from ._array_program import split_steps
    split = split_steps(program) if len(instructions) > 1 else None
    # Only compare equivalent schedules. The CPU may remove entire
    # invariant subgraphs and the GPU estimate must not count that work.
    if (split is None and os.name == "nt" and steps >= 64
            and n * steps * len(program.operations) >= 64_000_000
            and os.environ.get("RECOMPYLER_ARRAY_CUDA") != "0"
            and os.environ.get("RECOMPYLER_ARRAY_SIMD") != "0"):
        from . import _array_cuda
        if _array_cuda.profitable(core, program, values, n, steps, workers, repeats):
            result = _array_cuda.run(core, program, values, shape, steps)
            if result is not None:
                return result
    native = _native(core, program, values, shape, steps, workers, split)
    if native is not None:
        return native
    if split is not None:
        result = _split_run(np, core, program, values, instructions, shape, steps, workers, split)
        if result is not None:
            return result
    return _numpy(np, core, program, values, instructions, shape, steps, workers)


def _numpy(np, core, program, values, instructions, shape, steps, workers):
    n = next(v.size for v in values if type(v) is core.ndarray)
    # Each NumPy operation reacquires the GIL. As the number of workers
    # grows, give each worker a larger slice to amortize contention. Count
    # transcendental passes as additional work per slice.
    from math import isqrt
    heavy = sum(name not in _SIMD_OPS for name, _, _ in program.operations)
    workers = min(workers, 1 + isqrt((n * max(1, heavy) - 1) // 16384))
    args = np, core, program, values, instructions, steps
    if workers <= 1:
        pieces = [_chunk(*args, 0, n)]
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [pool.submit(_chunk, *args, n*i//workers, n*(i+1)//workers)
                    for i in _RANGE(workers)]
            pieces = [job.result() for job in jobs]
    arrays = []
    for parts in zip(*pieces):
        if len(shape) == 1:
            array = core.concatenate(parts) if workers > 1 else parts[0]
        else:
            array = core.empty(shape, dtype="float64")
            core.concatenate(parts, out=array.reshape(-1))
        arrays.append(array)
    return arrays, workers, steps, None, 0


def _enter(frame, plan, repeats=1):
    result = _evaluate(frame, plan, repeats)
    if result is None:
        return
    arrays, workers, steps, compile_ns, hoisted = result
    line, _, index, program = plan
    local = frame.f_locals
    # At module scope, globals() exposes the insertion order of new names.
    updates = {index: steps - 1}
    updates.update(zip(program.outputs, arrays))
    previous = {key: local.get(key, _UNBOUND) for key in updates}
    try:
        for key, value in updates.items():
            local[key] = value
        frame.f_lineno = line
    except BaseException:
        for key, value in previous.items():
            if value is _UNBOUND:
                if key in local:
                    del local[key]
            else:
                local[key] = value
        raise
    return workers, steps, compile_ns, hoisted


def arm_script(script, stats, *, compiled=None, repeats=1):
    """Install local events on supplied code or after the script's first PY_START."""
    if sys.version_info[:2] != (3, 14):
        return
    mon = sys.monitoring
    # Reserve the other private slot for ordinary feedback collection.
    tool = 3
    if mon.get_tool(tool) is not None or mon.get_tool(4) is not None:
        return
    by_id = {}
    hits = [0]

    def line(code, lineno):
        plan = by_id[id(code)].get(sys._getframe(1).f_lasti)
        if not plan:
            return mon.DISABLE
        try:
            entry = _enter(sys._getframe(1), plan, repeats)
        except Exception:
            return
        if entry:
            workers, steps, compile_ns, hoisted = entry
            hits[0] += 1
            if stats and hits[0] == 1:
                program = plan[3]
                backend = ("backend=numpy" if compile_ns is None else
                           f"backend=cuda setup_us={compile_ns / 1000:.1f}" if not workers else
                           f"backend=avx2 native_compile_us={compile_ns / 1000:.1f}")
                print(f"[recompyler] numpy_loop={program.operations[0][0]} steps={steps} workers={workers} "
                      f"ops={len(program.operations)} buffers={len(program.outputs)+program.buffers} "
                      f"{backend} hoisted={hoisted}",
                      file=sys.stderr)

    def start(code, offset):
        if code.co_name != "<module>" or code.co_filename != script:
            return mon.DISABLE
        mon.set_events(tool, 0)
        pending = [code]
        for item in pending:
            pending.extend(v for v in item.co_consts if type(v) is type(code))
        if "numpy" not in sys.modules and not any("numpy" in c.co_names for c in pending):
            pending.clear()
        for item in pending:
            try:
                entries = plans(item)
            except Exception:
                continue
            if entries:
                by_id[id(item)] = entries
                mon.set_local_events(tool, item, mon.events.LINE)
        if not by_id:
            mon.clear_tool_id(tool)
            mon.free_tool_id(tool)

    mon.use_tool_id(tool, "recompyler array loops")
    try:
        mon.register_callback(tool, mon.events.LINE, line)
        if compiled is None:
            mon.register_callback(tool, mon.events.PY_START, start)
            mon.set_events(tool, mon.events.PY_START)
        else:
            start(compiled, 0)
    except BaseException:
        disarm_script()
        raise
    return hits


def disarm_script():
    mon = sys.monitoring
    if mon.get_tool(3) == "recompyler array loops":
        mon.clear_tool_id(3)
        mon.free_tool_id(3)
