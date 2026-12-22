"""Optional CUDA driver backend for independent, already bound FP64 recurrences.

Only the internal slot program reaches the emitter. Constants are kernel
arguments and no pointers are cached. A private context keeps stream and
allocation lifetimes independent of libraries using the primary context.
"""
import atexit
import ctypes as c
import os
from time import perf_counter_ns

_OPS = {"multiply": "mul.rn", "add": "add.rn", "subtract": "sub.rn",
        "divide": "div.rn", "square": "mul.rn", "negative": "neg",
        "absolute": "abs", "fabs": "abs", "sqrt": "sqrt.rn"}
_driver = None
_disabled = False


def supported(program):
    return (len(program.bindings) + program.buffers <= 32 and len(program.outputs) <= 4
            and 1 <= len(program.operations) <= 32
            and all(name in _OPS for name, _, _ in program.operations))


def _ptx(ops, kinds, outputs, scratch):
    # Round every operation separately. Never fuse a multiply and an add.
    params = [".param .u64 error", ".param .u32 count", ".param .u32 steps"]
    lines = []
    known = set()
    for slot, kind in enumerate(kinds):
        if kind == "empty":
            continue
        known.add(slot)
        if kind == "scalar":
            params.append(f".param .f64 s{slot}")
            lines.append(f"ld.param.f64 %v{slot}, [s{slot}];")
        else:
            params.append(f".param .u64 a{slot}")
            lines.extend([f"ld.param.u64 %addr, [a{slot}];",
                          "add.u64 %addr, %addr, %offset;",
                          f"ld.global.f64 %v{slot}, [%addr];"])
    lines.append("repeat_step:")
    for name, inputs, dest in ops:
        if not known.issuperset(inputs) or not 0 <= dest < len(kinds) + scratch:
            raise ValueError("uninitialized array operand")
        known.add(dest)
        if name == "square":
            inputs = inputs * 2
        src = ", ".join(f"%v{i}" for i in inputs)
        lines.append(f"{_OPS[name]}.f64 %v{dest}, {src};")
        if name not in ("absolute", "fabs", "negative"):
            # Even a subsequently overwritten exception must replay in Python.
            lines.extend([f"testp.finite.f64 %ok, %v{dest};", "@!%ok bra failed;"])
    lines.extend(["sub.u32 %left, %left, 1;", "setp.ne.u32 %ok, %left, 0;",
                  "@%ok bra repeat_step;"])
    for slot in range(outputs):
        if slot not in known:
            raise ValueError("uninitialized array output")
        params.append(f".param .u64 out{slot}")
        lines.extend([f"ld.param.u64 %addr, [out{slot}];",
                      "add.u64 %addr, %addr, %offset;",
                      f"st.global.f64 [%addr], %v{slot};"])
    body = "\n    ".join(lines)
    return f""".version 7.0
.target sm_70
.address_size 64
.visible .entry array_loop({', '.join(params)})
{{
    .reg .pred %ok;
    .reg .b32 %i, %left, %size, %block, %width;
    .reg .b64 %addr, %offset;
    .reg .f64 %v<{len(kinds) + scratch}>;
    mov.u32 %i, %tid.x;
    mov.u32 %block, %ctaid.x;
    mov.u32 %width, %ntid.x;
    mad.lo.u32 %i, %block, %width, %i;
    ld.param.u32 %size, [count];
    setp.ge.u32 %ok, %i, %size;
    @%ok bra done;
    mul.wide.u32 %offset, %i, 8;
    ld.param.u32 %left, [steps];
    {body}
done:
    ret;
failed:
    ld.param.u64 %addr, [error];
    atom.global.or.b32 %i, [%addr], 1;
    ret;
}}
""".encode("ascii")


def _check(code):
    if code:
        raise RuntimeError(f"CUDA driver error {code}")


class _Driver:
    def __init__(self):
        self.api = api = c.WinDLL("nvcuda.dll", winmode=0x800)
        self.context = c.c_void_p()
        self.modules = {}
        _check(api.cuInit(0))
        device = c.c_int()
        _check(api.cuDeviceGet(c.byref(device), 0))
        _check(api.cuCtxCreate_v2(c.byref(self.context), 0, device))
        _check(api.cuCtxPopCurrent_v2(c.byref(c.c_void_p())))
        atexit.register(self.close)

    def close(self):
        if self.context.value:
            self.api.cuCtxDestroy_v2(self.context)
            self.context.value = None
            self.modules.clear()

    def compile(self, key):
        if key in self.modules:
            return self.modules[key][1]
        api = self.api
        if len(self.modules) >= 16:
            old = next(iter(self.modules))
            api.cuModuleUnload(self.modules.pop(old)[0])
        module, kernel = c.c_void_p(), c.c_void_p()
        _check(api.cuModuleLoadData(c.byref(module), _ptx(*key)))
        try:
            _check(api.cuModuleGetFunction(c.byref(kernel), module, b"array_loop"))
        except BaseException:
            api.cuModuleUnload(module)
            raise
        self.modules[key] = module, kernel
        return kernel

    def execute(self, key, values, results, steps, start):
        api = self.api
        allocation = c.c_uint64()
        n = results[0].size
        size = n * 8
        blocks = key[1].count("array") + len(results)
        _check(api.cuCtxPushCurrent_v2(self.context))
        try:
            kernel = self.compile(key)
            setup = perf_counter_ns() - start
            _check(api.cuMemAlloc_v2(c.byref(allocation), c.c_size_t(blocks * size + 8)))
            _check(api.cuMemsetD32_v2(allocation, 0, c.c_size_t(1)))
            args = [allocation, c.c_uint(n), c.c_uint(steps)]
            ptr = allocation.value + 8
            for kind, value in zip(key[1], values):
                if kind == "array":
                    args.append(c.c_uint64(ptr))
                    _check(api.cuMemcpyHtoD_v2(args[-1], c.c_void_p(value.ctypes.data), c.c_size_t(size)))
                    ptr += size
                elif kind == "scalar":
                    args.append(c.c_double(value))
            args.extend(c.c_uint64(ptr + i * size) for i in range(len(results)))
            params = (c.c_void_p * len(args))(*(c.addressof(arg) for arg in args))
            _check(api.cuLaunchKernel(kernel, (n + 255) // 256, 1, 1, 256, 1, 1,
                                      0, None, params, None))
            failed = c.c_uint()
            _check(api.cuMemcpyDtoH_v2(c.byref(failed), allocation, c.c_size_t(4)))
            if failed.value:
                raise FloatingPointError("replay array loop")
            for i, value in enumerate(results):
                _check(api.cuMemcpyDtoH_v2(c.c_void_p(value.ctypes.data),
                                           c.c_uint64(ptr + i * size), c.c_size_t(size)))
            return setup
        finally:
            if allocation.value:
                api.cuMemFree_v2(allocation)
            api.cuCtxPopCurrent_v2(c.byref(c.c_void_p()))


def _signature(core, program, values):
    kinds = tuple("empty" if v is None else "array" if type(v) is core.ndarray
                  else "scalar" for v in values)
    return program.operations, kinds, len(program.outputs), program.buffers


def profitable(core, program, values, size, steps, workers, repeats):
    """Estimate milliseconds including cold JIT, copies and finite checks.

    Conservative rates measured on the Windows x64 release machine. Bound
    the reuse credit even for a long-running session with variable inputs.
    """
    if _disabled or not supported(program):
        return False
    key = _signature(core, program, values)
    setup = 0 if _driver is not None and key in _driver.modules else (300 if _driver is None else 100)
    operations = size * steps * len(program.operations)
    transfer = size * 8 * (key[1].count("array") + key[2])
    cpu_ms = operations / (7_000_000 * workers)
    gpu_ms = 0.4 + transfer / 8_000_000 + operations / 190_000_000
    return cpu_ms > 1.25 * (gpu_ms + setup / max(1, min(16, repeats)))


def run(core, program, values, shape, steps):
    global _driver, _disabled
    if _disabled or os.name != "nt" or not supported(program):
        return
    from .libraries.gpu import default_floating_mode
    if not default_floating_mode():
        return
    start = perf_counter_ns()
    n = next(v.size for v in values if type(v) is core.ndarray)
    if (not 1 <= steps <= 4096 or not 0 < n < 2**31
            or any(v.size != n or v.dtype.str != "<f8" or not v.flags.c_contiguous
                   for v in values if type(v) is core.ndarray)):
        return
    key = _signature(core, program, values)
    try:
        if _driver is None:
            _driver = _Driver()
        results = tuple(core.empty(shape, dtype="float64") for _ in program.outputs)
        if not results or results[0].size != n:
            return
        setup = _driver.execute(key, values, results, steps, start)
        return results, 0, steps, setup, 0
    except (OSError, AttributeError, RuntimeError, MemoryError, ValueError):
        _disabled = True
        return
