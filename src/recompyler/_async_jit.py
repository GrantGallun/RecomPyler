"""Opt-in live delivery of trained images on the GIL-enabled Windows fork.

One broker owns all registrations. The compiler never sees live Python
objects. A pipe transfers ownership of a single bounded mapping, including
the sequence number and digest of the immutable bytes to consume.
"""
import marshal
import mmap
import os
import struct
import sys
from _sha2 import sha256

_CAPACITY = 4 << 20
_HEADER = struct.Struct("<QI32s")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _send(pipe, slot, sequence, data):
    if len(data) > _CAPACITY:
        raise ValueError("oversized compiler message")
    slot[:len(data)] = data
    pipe.write(_HEADER.pack(sequence, len(data), sha256(data).digest()))
    pipe.flush()


def _receive(pipe, slot, sequence):
    header = pipe.read(_HEADER.size)
    if len(header) != _HEADER.size:
        raise EOFError
    generation, length, digest = _HEADER.unpack(header)
    if generation != sequence or length > _CAPACITY:
        raise ValueError("invalid compiler message")
    data = slot[:length]
    if len(data) != length or sha256(data).digest() != digest:
        raise ValueError("corrupt compiler message")
    return data


def _worker():
    # -I -S and a fixed package root. Never import the application's main
    # module, run its initialization, or search its working directory.
    import site
    sys.path.insert(0, _ROOT)
    sys.path.extend(site.getsitepackages())
    if "--user-site" in sys.argv:
        sys.path.append(site.getusersitepackages())
    from recompyler._run_cache_worker import _compile_snapshot

    reader, writer = sys.stdin.buffer, sys.stdout.buffer
    nonce = reader.read(32)
    if len(nonce) != 32:
        return
    tag = nonce.hex()
    with mmap.mmap(-1, _CAPACITY, tagname=tag) as slot:
        generation = 0
        while True:
            generation += 1
            try:
                request = _receive(reader, slot, generation)
            except EOFError:
                return
            name, functions, bindings = marshal.loads(request)
            output = []
            try:
                _compile_snapshot(name, functions, bindings, sink=output.append)
                reply = output[0] if output else b""
                if len(reply) > _CAPACITY:
                    reply = b""
            except Exception:
                reply = b"!"
            _send(writer, slot, generation, reply)


if __name__ == "__main__":
    _worker()
    sys.exit(0)


import atexit
import threading
from time import perf_counter
from types import FunctionType, ModuleType
from weakref import ref

from _recompyler_run import file_stamp
from ._run_training import _MAX_CODE, _is_internal_file, _is_internal_module, _snapshot
from .ir import typed_loader

_INTERVAL = 0.025
_MIN_SAMPLES = 3
_MAX_JOBS = 16


def _locations(code, pc):
    # Only request backedges whose loops enclose a sampled instruction.
    # Starts also cover later calls to an already running function.
    from dis import get_instructions
    entries = {(1, None): 1}
    for op in get_instructions(code):
        if op.opname.startswith("JUMP_BACKWARD") and op.argval <= pc <= op.offset:
            entries[4, op.offset] = 1
    return entries


def _sample(thread_id):
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return
    code = frame.f_code
    name = frame.f_globals.get("__name__")
    if (code.co_name == "<module>" or code.co_flags & 0x3a0 or
            len(code.co_code) > _MAX_CODE or _is_internal_module(name)
            or _is_internal_file(code.co_filename)):
        return
    module = sys.modules.get(name)
    if type(module) is ModuleType and vars(module) is frame.f_globals:
        return module, code, frame.f_lasti


def _target(module, code):
    return next((fn for fn in typed_loader._functions(module) if fn.__code__ is code), None)


def _prepare(script, module, code, pc):
    fn = _target(module, code)
    if fn is None:
        return
    name = module.__name__
    counts = {id(code): (ref(code), _locations(code, pc))}
    job = _snapshot(counts, 1, script, modules={name: module})
    if name not in job:
        return
    source, stamp, functions, bindings = job[name]
    if id(fn) not in functions or functions[id(fn)][0] is not code:
        return
    request = marshal.dumps((name, functions, bindings))
    if len(request) > _CAPACITY:
        return
    # Capture the function bindings actually used for inlining. Live
    # descriptors and runtime guards still validate at link and execution.
    dependencies = tuple((key, value, value.__code__)
                         for key in bindings
                         if type(value := vars(module).get(key)) is FunctionType)
    return request, (name, source, stamp, module, fn, code, dependencies)


def _install(ticket, reply):
    name, source, stamp, module, fn, code, dependencies = ticket
    try:
        if file_stamp(source) != stamp:
            return
    except OSError:
        return
    if (sys.modules.get(name) is not module or module.__name__ != name
            or fn.__code__ is not code or _target(module, code) is not fn
            or any(vars(module).get(key) is not value or value.__code__ is not original
                   for key, value, original in dependencies)):
        return
    return typed_loader._install_snapshot(module, reply, target=(fn, code))


class _Optimizer:
    def __init__(self, adapter, script, show_stats):
        self.adapter = adapter
        self.script = script
        self.show_stats = show_stats
        self.executable = sys.executable
        self.thread_id = threading.get_ident()
        self.ready = threading.Event()
        self.tool = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="RecomPyler", daemon=True)
        self.process = self.slot = None
        self.sessions = []
        self.pending = False
        self.samples = self.sent = self.stale = self.declined = self.errors = 0
        self.started = perf_counter()
        self.first_install_ms = None

    def _disarm(self):
        tool, self.tool = self.tool, None
        if tool is not None and sys.monitoring.get_tool(tool) == "recompyler async":
            sys.monitoring.clear_tool_id(tool)
            sys.monitoring.free_tool_id(tool)

    def _warm(self, code, *_):
        # A single local event keeps the short-run path free of LLVM support
        # imports and compiler file hashing. Reading those files on a broker
        # competes with the application for the GIL after every IO operation.
        if self.tool is None or threading.get_ident() != self.thread_id:
            return
        self._disarm()
        try:
            # Preload the modules used by _prepare and _launch here as well.
            import dis
            import subprocess
            from . import _native_discovery
            if typed_loader._runtime() is None:
                self.errors += 1
                self.stop.set()
            else:
                typed_loader._bindings()
        except Exception:
            self.errors += 1
            self.stop.set()
        finally:
            self.ready.set()

    def _warm_at_entry(self, code):
        monitor = sys.monitoring
        tool = next((i for i in (4, 3) if monitor.get_tool(i) is None), None)
        if tool is None:
            return False
        monitor.use_tool_id(tool, "recompyler async")
        self.tool = tool
        events = monitor.events
        monitor.register_callback(tool, events.JUMP, self._warm)
        monitor.register_callback(tool, events.PY_START, self._warm)
        monitor.set_local_events(tool, code, events.JUMP | events.PY_START)
        # A sampled call can finish before instrumentation reaches it.
        if not self.ready.wait(0.25):
            self._disarm()
            return False
        return not self.stop.is_set()

    def _launch(self):
        import site
        import subprocess
        tag = os.urandom(32)
        self.slot = mmap.mmap(-1, _CAPACITY, tagname=tag.hex())
        command = [self.executable, "-I", "-S", "-B", __file__]
        if site.ENABLE_USER_SITE and site.getusersitepackages() in sys.path:
            command.append("--user-site")
        self.process = subprocess.Popen(
            command,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.process.stdin.write(tag)

    def _submit(self, request, ticket):
        if self.process is None:
            self._launch()
        if self.stop.is_set():
            return
        self.sent += 1
        self.pending = True
        _send(self.process.stdin, self.slot, self.sent, request)
        reply = _receive(self.process.stdout, self.slot, self.sent)
        if self.stop.is_set():
            return
        self.pending = False
        if reply == b"!":
            self.errors += 1
            return
        if not reply:
            self.declined += 1
            return
        session = _install(ticket, reply)
        if self.stop.is_set() and session is not None:
            session.close()
            return
        if session is None:
            self.stale += 1
        elif session.stats["registered"]:
            self.sessions.append(session)
            if self.first_install_ms is None:
                self.first_install_ms = (perf_counter() - self.started) * 1000
        else:
            self.declined += 1

    def _run(self):
        heat = {}
        attempted = set()
        try:
            while len(attempted) < _MAX_JOBS and not self.stop.wait(_INTERVAL):
                sample = _sample(self.thread_id)
                if sample is None:
                    continue
                self.samples += 1
                module, code, pc = sample
                key = id(code)
                if key in attempted:
                    continue
                if len(heat) >= 256 and key not in heat:
                    heat.clear()
                weak, count = heat.get(key, (None, 0))
                count = count + 1 if weak and weak() is code else 1
                heat[key] = ref(code), count
                if count < _MIN_SAMPLES:
                    continue
                attempted.add(key)
                if not self.ready.is_set() and not self._warm_at_entry(code):
                    continue
                try:
                    prepared = _prepare(self.script, module, code, pc)
                except (AttributeError, LookupError, OSError, RuntimeError, TypeError, ValueError):
                    self.errors += 1
                    continue
                if prepared and not self.stop.is_set():
                    self._submit(*prepared)
        except Exception:
            self.pending = False
            if not self.stop.is_set():
                self.errors += 1
        finally:
            self._disarm()
            if self.process is not None:
                with self.process:
                    if self.process.poll() is None:
                        self.process.kill()
            if self.slot is not None:
                self.slot.close()

    def close(self):
        self.stop.set()
        self.ready.set()
        proc = self.process
        if proc is not None and proc.poll() is None:
            proc.kill()
        # A user audit hook may be blocked waiting for the main thread.
        self.thread.join(timeout=1.0)
        self._disarm()
        loaded = rejected = 0
        for session in self.sessions:
            loaded += session.stats["loaded"]
            rejected += session.stats["rejected"]
            session.close()
        if self.show_stats:
            stats = self.adapter.runtime_stats()
            print(f"[recompyler] mode=async samples={self.samples} sent={self.sent}"
                  f" installed={len(self.sessions)} loaded={loaded} rejected={rejected}"
                  f" stale={self.stale} declined={self.declined} pending={int(self.pending)} errors={self.errors}"
                  f" hits={stats['completions']} deopts={stats['deopts']}"
                  f" first_ms={self.first_install_ms or 0:.1f} wall={(perf_counter() - self.started) * 1000:.1f}ms", file=sys.stderr)


def arm_async(adapter, script, show_stats):
    if sys.platform != "win32" or not sys._is_gil_enabled():
        return
    optimizer = _Optimizer(adapter, script, show_stats)
    try:
        optimizer.thread.start()
    except RuntimeError:
        return
    atexit.register(optimizer.close)
