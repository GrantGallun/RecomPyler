"""Job-scoped Tier-0 entry. Only immutable decoding survives a fresh __main__."""
import sys
from time import perf_counter_ns
from types import CodeType, FunctionType, MethodType


def start_session(root):
    if sys.version_info[:2] != (3, 14) or sys._jit.is_enabled():
        return
    mon = sys.monitoring
    if mon.get_tool(4) is not None:
        return
    try:
        from _recompyler_adapter import adapter
        from _recompyler_run import _may_have_stencil_loop, _sources
    except ImportError:
        return
    if not hasattr(adapter, "install_stencil"):
        return
    # Inventory code identities, including local definitions and methods.
    # Resolve bindings only at real call sites in the current job.
    functions = [c for c in _sources(root) if c is not root and c.co_flags & 1]
    if not any(_may_have_stencil_loop(c) for c in functions):
        return
    return NativeSession(root, functions, adapter)


def _band(arg):
    # Only inspect exact builtins. Neither size nor type probes may call
    # script methods or retain arguments and their job globals.
    t = type(arg)
    if t is int:
        return "int", min(63, arg.bit_length()) // 4
    if t is list or t is tuple or t is bytes or t is str:
        return t.__name__, len(arg).bit_length() // 4
    return "other", 0


class Admission:
    """Back off after two unproductive jobs, then periodically re-probe."""

    def __init__(self):
        self.failures = self.wait = 0
        self.samples = []

    def allow(self):
        if self.wait:
            self.wait -= 1
            return False
        return True

    def observe(self, hits):
        if hits:
            self.failures = self.wait = 0
        else:
            self.samples.clear()
            self.failures = min(6, self.failures + 1)
            if self.failures >= 2:
                self.wait = 1 << self.failures

    def compare(self, elapsed, compile_ns):
        # For short, single-kernel jobs, compare one real interpreted job
        # against the faster of two native jobs including compilation time.
        if len(self.samples) == 2:
            if 5 * elapsed < 4 * min(self.samples):
                self.wait = 32
            self.samples.clear()
        elif elapsed < 1_500_000 and 4 * compile_ns >= elapsed:
            self.samples.append(elapsed)
        else:
            self.samples.clear()


class NativeSession:
    def __init__(self, root, functions, adapter):
        self.root = root
        self.adapter = adapter
        self.codes = {id(c): c for c in functions}
        self.plans = {}
        self.profiles = {}
        self.trials = {}
        self.watched = {}
        self.attempted = set()
        mon = sys.monitoring
        mon.use_tool_id(4, "recompyler session")
        try:
            mon.register_callback(4, mon.events.CALL, self.call)
            mon.set_local_events(4, root, mon.events.CALL)
        except BaseException:
            self.close()
            raise

    def begin(self, arguments):
        self.start = perf_counter_ns()
        self.request = hash(tuple(arguments))
        self.baseline = None
        self.compile_ns = self.installed = self.regions = 0
        self.hits = self.closed_forms = self.skipped = 0
        self.region_hits = 0
        self.region_trials = set()
        self.fusion_groups = self.fused_ops = self.loads_saved = self.stores_saved = 0
        self.carried_loops = self.simd_hits = 0
        self.remaining = 64

    def call(self, caller, offset, fn, arg):
        mon = sys.monitoring
        if self.remaining <= 0:
            return mon.DISABLE
        self.remaining -= 1
        if type(fn) is MethodType:
            fn, arg = fn.__func__, fn.__self__
        if type(fn) is not FunctionType:
            return mon.DISABLE
        code = fn.__code__
        key = id(code)
        if key not in self.codes:
            return mon.DISABLE
        if key in self.attempted:
            if type(arg) is MethodType:
                arg = arg.__func__
            # A higher-order wrapper can run a different callback at a
            # previously disabled CALL offset. Re-arm just this wrapper
            # when an unseen local function flows into its first argument.
            if type(arg) is FunctionType and key in self.watched:
                child = id(arg.__code__)
                if child in self.codes and child not in self.attempted:
                    mon.set_local_events(4, code, 0)
                    mon.set_local_events(4, code, mon.events.CALL)
                return
            return mon.DISABLE
        self.attempted.add(key)
        start = perf_counter_ns()
        try:
            from _recompyler_run import _may_have_stencil_loop, _indexed_region, _indexed_producers
            if _may_have_stencil_loop(code):
                band = _band(arg)
                bucket = key, band, self.request
                if bucket not in self.profiles:
                    if len(self.profiles) >= 128:
                        del self.profiles[next(iter(self.profiles))]
                    self.profiles[bucket] = Admission()
                profile = self.profiles[bucket]
                if len(profile.samples) == 2 and self.baseline is None:
                    self.baseline = profile
                    self.skipped += 1
                    return
                if not profile.allow():
                    self.skipped += 1
                    self.watch_wrapper(code, arg)
                    return
                self.trials[profile] = None
                self.small = band[0] != "other" and band[1] < 3
                handle = _indexed_region(self.adapter, fn)
                if handle is not None:
                    self.trials[profile] = handle
                    self.region_trials.add(profile)
                    self.regions += 1
                    for producer in _indexed_producers(fn):
                        child = id(producer.__code__)
                        if child in self.codes and child not in self.attempted and len(self.profiles) < 128:
                            sub = self.profiles.setdefault((child, ("producer", 0), self.request), Admission())
                            if not sub.allow():
                                continue
                            installed = _indexed_region(self.adapter, producer)
                            if installed is not None:
                                self.attempted.add(child)
                                self.trials[sub] = installed
                                self.region_trials.add(sub)
                                self.regions += 1
                    return
                from ._stencil_compile import _StencilPlan, install_numeric_variants
                if key not in self.plans:
                    self.plans[key] = _StencilPlan(code)
                plan = self.plans[key]
                result, closed_form = plan.entry(fn, None if arg is mon.MISSING else arg)
                if result is not None:
                    handle = install_numeric_variants(self.adapter, fn, result[0], plan)
                    if handle is not None:
                        self.trials[profile] = handle
                        self.installed += 1
                        return
                loops = plan.regions(fn)
                if loops:
                    # A regional entry only covers some backedges. A local
                    # CALL hook inhibits that entry, so choose one path per
                    # wrapper. Prefer live callees over setup comprehensions
                    # while retaining proven closed-form reductions.
                    if not closed_form and self.has_callee(fn, arg):
                        self.watch_wrapper(code, arg)
                        return
                    handle = self.adapter.install_listcomp_loops(fn, loops)
                    if handle is not None:
                        self.trials[profile] = handle
                        self.region_trials.add(profile)
                        self.regions += len(loops)
                        return
            self.watch_wrapper(code, arg)
        except Exception:
            # A declined compilation must leave the original call untouched.
            return
        finally:
            self.compile_ns += perf_counter_ns() - start

    def has_callee(self, fn, arg):
        # Resolve aliases in this job's globals. Do not invoke descriptors,
        # retain user functions, or specialize untaken branches.
        def candidate(value):
            if type(value) is MethodType:
                value = value.__func__
            if type(value) is not FunctionType:
                return False
            key = id(value.__code__)
            return key in self.codes and key not in self.attempted

        namespace = fn.__globals__
        return candidate(arg) or (type(namespace) is dict and any(
            candidate(namespace.get(name)) for name in fn.__code__.co_names))

    def watch_wrapper(self, code, arg):
        # Global events would prevent native function entry.
        if self.root.co_filename == code.co_filename and (
                code.co_names or type(arg) is FunctionType or type(arg) is MethodType
                or any(type(c) is CodeType for c in code.co_consts)):
            mon = sys.monitoring
            mon.set_local_events(4, code, mon.events.CALL)
            self.watched[id(code)] = code

    def end(self):
        mon = sys.monitoring
        for profile, handle in self.trials.items():
            if handle is None:
                profile.observe(0)
                continue
            try:
                owner = handle.owner
                hits = getattr(owner, "hits", 0)
                self.hits += hits
                if profile in self.region_trials:
                    self.region_hits += hits
                self.closed_forms += getattr(owner, "closed_forms", 0)
                self.carried_loops += getattr(owner, "carried_loops", 0)
                self.simd_hits += getattr(owner, "simd_hits", 0)
                fusion = getattr(owner, "fusion", None)
                if fusion:
                    self.fusion_groups += fusion[0]
                    self.fused_ops += fusion[1]
                    self.loads_saved += fusion[2]
                    self.stores_saved += fusion[3]
                profile.observe(hits)
                if (hits and self.small and not self.closed_forms and len(self.trials) == 1
                        and not self.skipped):
                    profile.compare(perf_counter_ns() - self.start, self.compile_ns)
            finally:
                handle.close()
        if self.baseline:
            if self.trials or self.skipped != 1:
                self.baseline.samples.clear()
            else:
                self.baseline.compare(perf_counter_ns() - self.start, 0)
        self.trials.clear()
        self.attempted.clear()
        for code in self.watched.values():
            mon.set_local_events(4, code, 0)
        self.watched.clear()
        # Reset per-offset DISABLE decisions even if the next request takes
        # a different branch or rebinds the callable at the same site.
        mon.set_local_events(4, self.root, 0)
        mon.set_local_events(4, self.root, mon.events.CALL)

    def stats(self):
        return (f" native_hits={self.hits} stencils={self.installed} regions={self.regions}"
                f" closed_forms={self.closed_forms} deferred={self.skipped}"
                f" baseline={int(self.baseline is not None)}"
                f" compile_ms={self.compile_ns / 1e6:.3f}"
                f" fusion_groups={self.fusion_groups} fused_ops={self.fused_ops}"
                f" slot_loads_saved={self.loads_saved} slot_stores_saved={self.stores_saved}"
                f" carried_loops={self.carried_loops} simd_hits={self.simd_hits}"
                f" stencil_hits={self.hits - self.region_hits} region_hits={self.region_hits}")

    def close(self):
        sys.monitoring.clear_tool_id(4)
        sys.monitoring.free_tool_id(4)
