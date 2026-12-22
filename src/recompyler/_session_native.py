"""Job-scoped Tier-0 entry. Only immutable decoding survives a fresh __main__."""
import sys
from time import perf_counter_ns
try:
    from _types import CodeType, FunctionType, MethodType, ModuleType
except ImportError:
    from types import CodeType, FunctionType, MethodType, ModuleType

from ._native_discovery import (
    _FunctionAnalysis, _indexed_candidate, _indexed_producers, _indexed_region, _sources,
)


def start_session(root, packages=()):
    if sys.version_info[:2] != (3, 14) or sys._jit.is_enabled():
        return
    mon = sys.monitoring
    if mon.get_tool(4) is not None:
        return
    try:
        from _recompyler_adapter import adapter
    except ImportError:
        return
    if not hasattr(adapter, "install_stencil"):
        return
    # Inventory script code and import paths without executing dependencies.
    functions = [c for c in _sources(root) if c is not root and c.co_flags & 1]
    automatic = not packages
    bindings = {}
    if 73 in root.co_code[::2]:  # IMPORT_NAME
        from ._library_plan import binding_plan
        bindings, packages = binding_plan(root, functions, packages)
    analyses = {}

    def candidates_for_session():
        for code in functions:
            facts = analyses[id(code)] = _FunctionAnalysis(code)
            if facts.candidate:
                yield facts

    candidates = candidates_for_session()
    first = next(candidates, None)
    if first is None and not packages:
        return
    # A sole sequence can bind from code alone. Its native entry checks the
    # actual arguments and any named dependencies on every call. Keep CALL
    # discovery for stateful ranges and possible generator producers.
    direct = None
    if (not packages and len(first.ops) <= 64 and 70 in first.ops
            and "range" not in first.code.co_names and hasattr(adapter, "install_indexed_reduction")
            and next(candidates, None) is None
            and not (first.code.co_names and any(c.co_flags & 0x20 for c in functions))):
        direct = first.code
    return NativeSession(root, functions, adapter, analyses, direct, packages, bindings, automatic)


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


def _calls_only(facts, arg):
    """Recognize wrappers whose own body has no supported loop entry."""
    code, ops = facts.code, facts.ops
    if 78 in ops:  # LIST_APPEND may still have a regional entry.
        return False
    if 115 in ops:  # STORE_GLOBAL precludes a whole-function stencil.
        # Leave range reductions and indexed consumers to their planners.
        return not _indexed_candidate(code, ops) and bytes((44, 0, 0, 0, 0, 0, 112, 75)) not in ops
    # A non-arithmetic while loop calling another user-defined method
    # on the receiver can only expose its callees to this compiler.
    if (70 in ops or 101 in ops or 44 in ops or 80 not in ops or 52 not in ops or 75 not in ops
            or type(type(arg)) is not type or code.co_name in code.co_names):
        return False
    cls = type(arg)
    if not cls.__flags__ & (1 << 9):
        return False
    namespace = vars(cls)
    if any(type(key) is not str for key in namespace):
        return False
    return any(type(namespace.get(name)) is FunctionType for name in code.co_names)


def _literal_constants(code):
    # Decoded LOAD_CONST operands can otherwise pin child code or even a
    # function injected via CodeType.replace. Avoid user equality and hashes.
    constants = code.co_consts
    if type(constants) is not tuple:
        return False
    for value in constants:
        t = type(value)
        if (value is not None and value is not Ellipsis and t is not int and t is not float
                and t is not bool and t is not complex and t is not str and t is not bytes):
            return False
    return True


class NativeSession:
    def __init__(self, root, functions, adapter, analyses, direct=None, packages=(),
                 bindings=None, automatic=False):
        self.root = root
        self.adapter = adapter
        self.cache = None
        self.cache_checked = False
        self.codes = {id(c): c for c in functions}
        self.analyses = analyses
        self.packages = frozenset(packages)
        self.automatic = automatic
        self.prefixes = tuple(name + "." for name in self.packages)
        self.library_codes = set()
        self.library_plans = {}
        self.library_trials = set()
        self.bindings = bindings or {}
        self.references = {}
        self.direct_trials = set()
        self.profiles = {}
        self.trials = {}
        self.watched = {}
        self.attempted = set()
        self.direct = direct
        self.direct_handle = None
        self.monitoring = False
        if direct is None:
            self.watch_root()

    def selected(self, fn, *, dependency=False):
        # A re-export still belongs to its defining module. Never import or
        # walk modules, call descriptors, or accept a forged __module__ alone.
        if not self.packages or len(self.library_codes) >= 32:
            return False
        name = fn.__module__
        if type(name) is not str or name.partition(".")[0] in ("recompyler", "__main__"):
            return False
        # A resolved dependency can cross a package the script never imports.
        # An explicit filter still bounds the graph.
        if not (dependency and self.automatic or name in self.packages or name.startswith(self.prefixes)):
            return False
        module = sys.modules.get(name)
        return type(module) is ModuleType and vars(module) is fn.__globals__

    def enroll(self, fn, *, dependency=False):
        if not self.selected(fn, dependency=dependency):
            return False
        code = fn.__code__
        if not code.co_flags & 1:
            return False
        self.library_codes.add(id(code))
        self.codes[id(code)] = code
        return True

    def analysis(self, code):
        key = id(code)
        facts = self.analyses.get(key)
        if facts is None:
            # A rebound producer may have the same filename as the root.
            # Only retain identities pinned by this session.
            if key not in self.codes:
                return None
            facts = self.analyses[key] = _FunctionAnalysis(code)
            plan = self.library_plans.get(key)
            if plan is not None:
                if plan.code_ref() is code:
                    facts._plan = plan
                else:
                    del self.library_plans[key]
        return facts

    def watch_root(self):
        mon = sys.monitoring
        mon.use_tool_id(4, "recompyler session")
        self.monitoring = True
        try:
            mon.register_callback(4, mon.events.CALL, self.call)
            self.root_events = mon.events.CALL
            if self.bindings:
                mon.register_callback(4, mon.events.INSTRUCTION, self.bind_dependencies)
                self.root_events |= mon.events.INSTRUCTION
            mon.set_local_events(4, self.root, self.root_events)
        except BaseException:
            self.close()
            raise

    def begin(self, arguments):
        self.start = perf_counter_ns()
        self.baseline = None
        self.compile_ns = self.installed = self.regions = 0
        self.hits = self.closed_forms = self.skipped = 0
        self.region_hits = 0
        if self.cache:
            self.cache.reused = self.cache.saved = self.cache.hits = 0
        self.library_whole_hits = self.folded_calls = self.retained_calls = 0
        self.direct_hits = self.library_direct_hits = 0
        self.pending_bindings = set(self.bindings)
        self.fusion_groups = self.fused_ops = self.loads_saved = self.stores_saved = 0
        self.carried_loops = self.simd_hits = 0
        if self.direct is not None:
            self.bind_direct()
            if self.direct_handle is not None:
                return
        self.request = hash(tuple(arguments))
        self.region_trials = set()
        self.remaining = 64
        self.library_remaining = 32
        self.late_loops = 4

    def profile_for(self, key, band, fn):
        bucket = key, band, self.request
        profile = self.profiles.get(bucket)
        library = key in self.library_codes
        if profile is not None and library and (
                profile.code_ref() is not self.codes[key] or profile.function_ref() is not fn):
            # Fresh modules can execute the same compiled body with new
            # bindings. Backoff belongs to the live function and code pair.
            profile = None
        if profile is None:
            if len(self.profiles) >= 128:
                del self.profiles[next(iter(self.profiles))]
            profile = self.profiles[bucket] = Admission()
            if library:
                from _weakref import ref
                profile.code_ref = ref(self.codes[key])
                profile.function_ref = ref(fn)
        return profile

    def bind_direct(self):
        key = id(self.direct)
        try:
            handle = self.adapter.install_indexed_reduction(self.direct)
        except (ValueError, RuntimeError, TypeError, MemoryError):
            handle = None
        if handle is None:
            self.direct = None
            self.watch_root()
        else:
            self.direct_handle = handle
            self.attempted.add(key)
            self.regions = 1
        self.compile_ns = perf_counter_ns() - self.start

    def active_entries(self):
        """Expose actual installed owners to the coverage audit before end()."""
        if self.direct_handle is not None:
            yield id(self.direct), self.direct_handle.owner, True
            return
        for (key, _, _), profile in self.profiles.items():
            handle = self.trials.get(profile)
            if handle is not None:
                yield key, handle.owner, profile in self.region_trials

    def bind_dependencies(self, code, offset):
        mon = sys.monitoring
        if offset not in self.pending_bindings:
            return mon.DISABLE
        self.pending_bindings.remove(offset)
        start = perf_counter_ns()
        try:
            entry = self.bindings[offset]
            if type(entry) is CodeType:
                main = sys.modules.get("__main__")
                fn = vars(main).get(entry.co_name) if type(main) is ModuleType else None
                if (type(fn) is FunctionType and fn.__code__ is entry
                        and id(entry) not in self.attempted):
                    self.compile_entry(fn, mon.MISSING, early=True)
            else:
                from ._library_plan import dependencies
                for fn in dependencies(*entry, self.selected, self.references):
                    if len(self.library_codes) >= 24:  # Leave space for dynamic targets.
                        break
                    if id(fn.__code__) not in self.codes and self.enroll(fn, dependency=True):
                        self.compile_entry(fn, mon.MISSING, early=True)
        except Exception:
            # A dynamic binding can still be discovered at CALL.
            pass
        finally:
            self.compile_ns += perf_counter_ns() - start
        if not self.pending_bindings:
            mon.set_local_events(4, code, mon.events.CALL)
        else:
            return mon.DISABLE

    def call(self, caller, offset, fn, arg):
        mon = sys.monitoring
        if id(caller) in self.library_codes:
            # A busy imported initializer must not starve script discovery.
            if not self.library_remaining:
                return mon.DISABLE
            self.library_remaining -= 1
        elif self.remaining <= 0:
            # Nested constructors can exhaust discovery before a short
            # dispatcher runs. Keep a separate bounded probe for such loops.
            if (not self.late_loops or type(fn) is not FunctionType
                    or id(fn.__code__) not in self.codes or id(fn.__code__) in self.attempted):
                return mon.DISABLE
            if not self.analysis(fn.__code__).method_loop:
                return mon.DISABLE
            self.late_loops -= 1
        else:
            self.remaining -= 1
        if type(fn) is type:
            # CALL sees the class, not the implicit call to its initializer.
            # Follow local constructors without invoking user descriptors.
            init = vars(fn).get("__init__")
            if type(init) is FunctionType and (id(init.__code__) in self.codes or self.enroll(init)):
                code = init.__code__
                if id(code) not in self.attempted:
                    self.attempted.add(id(code))
                    self.watch_wrapper(code, arg)
            return mon.DISABLE
        if type(fn) is MethodType:
            fn, arg = fn.__func__, fn.__self__
        if type(fn) is not FunctionType:
            return mon.DISABLE
        code = fn.__code__
        key = id(code)
        if key not in self.codes and not self.enroll(fn):
            return mon.DISABLE
        if key in self.attempted:
            if type(arg) is MethodType:
                arg = arg.__func__
            # A higher-order wrapper can run a different callback at a
            # previously disabled CALL offset. Re-arm just this wrapper
            # when an unseen local function flows into its first argument.
            if type(arg) is FunctionType and key in self.watched:
                child = id(arg.__code__)
                if child not in self.attempted and (child in self.codes or self.selected(arg)):
                    mon.set_local_events(4, code, 0)
                    mon.set_local_events(4, code, mon.events.CALL)
                return
            return mon.DISABLE
        self.attempted.add(key)
        start = perf_counter_ns()
        try:
            self.compile_entry(fn, arg)
        finally:
            self.compile_ns += perf_counter_ns() - start

    def compile_entry(self, fn, arg, *, early=False):
        """Share all planners. A speculative miss leaves CALL discovery armed."""
        mon = sys.monitoring
        code = fn.__code__
        key = id(code)
        profile = None
        try:
            facts = self.analysis(code)
            if facts.candidate and not _calls_only(facts, arg):
                band = ("direct", 0) if early else _band(arg)
                profile = self.profile_for(key, band, fn)
                if len(profile.samples) == 2 and self.baseline is None:
                    self.baseline = profile
                    self.skipped += 1
                    return
                if not profile.allow():
                    self.skipped += 1
                    self.attempted.add(key)
                    self.watch_wrapper(code, arg)
                    return
                self.trials[profile] = None
                if key in self.library_codes:
                    self.library_trials.add(profile)
                self.small = not early and band[0] != "other" and band[1] < 3
                handle = _indexed_region(self.adapter, fn, facts)
                if handle is not None:
                    self.trials[profile] = handle
                    self.region_trials.add(profile)
                    self.regions += 1
                    for producer, child_facts in _indexed_producers(fn, self.analysis):
                        child = id(producer.__code__)
                        if child not in self.attempted and len(self.profiles) < 128:
                            sub = self.profile_for(child, ("producer", 0), producer)
                            if not sub.allow():
                                continue
                            installed = _indexed_region(self.adapter, producer, child_facts)
                            if installed is not None:
                                self.attempted.add(child)
                                self.trials[sub] = installed
                                if child in self.library_codes:
                                    self.library_trials.add(sub)
                                self.region_trials.add(sub)
                                self.regions += 1
                    return
                if not self.cache_checked:
                    from ._stencil_cache import open_cache
                    self.cache = open_cache(self.adapter)
                    self.cache_checked = True
                if self.cache:
                    handle = self.cache.restore(fn)
                    if handle is not None:
                        self.trials[profile] = handle
                        self.installed += 1
                        return
                plan = facts.plan()
                if plan.wrapper_only(fn, arg):
                    if not early:
                        self.watch_wrapper(code, arg)
                    return
                result, closed_form = plan.entry(fn, None if arg is mon.MISSING else arg)
                if result is not None:
                    if closed_form:
                        # A complete polynomial returns an exact Python integer.
                        # There are no scalar or array layout variants to install.
                        handle = self.adapter.install_stencil(fn, *result[0])
                        if self.cache and handle is not None:
                            self.cache.stage(fn, handle, (result[0],))
                    else:
                        from ._stencil_compile import install_numeric_variants
                        handle = install_numeric_variants(self.adapter, fn, result[0], plan,
                                                          cache=self.cache)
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
                        if not early:
                            self.watch_wrapper(code, arg)
                        return
                    handle = self.adapter.install_listcomp_loops(fn, loops)
                    if handle is not None:
                        self.trials[profile] = handle
                        self.region_trials.add(profile)
                        self.regions += len(loops)
                        return
            if not early:
                self.watch_wrapper(code, arg)
        except Exception:
            # A declined compilation must leave the original call untouched.
            return
        finally:
            if early and profile in self.trials:
                if self.trials[profile] is not None:
                    self.attempted.add(key)
                    self.direct_trials.add(profile)
                else:
                    del self.trials[profile]
                    self.library_trials.discard(profile)

    def has_callee(self, fn, arg):
        # Resolve aliases in this job's globals. Do not invoke descriptors,
        # retain user functions, or specialize untaken branches.
        def candidate(value):
            if type(value) is MethodType:
                value = value.__func__
            if type(value) is not FunctionType:
                return False
            key = id(value.__code__)
            return key not in self.attempted and (key in self.codes or self.selected(value))

        namespace = fn.__globals__
        return candidate(arg) or (type(namespace) is dict and any(
            candidate(namespace.get(name)) for name in fn.__code__.co_names))

    def watch_wrapper(self, code, arg):
        # Global events would prevent native function entry.
        # No CALL, CALL_KW or CALL_FUNCTION_EX means no callee to discover.
        # Avoid instrumenting field-only initializers on every construction.
        if not self.analysis(code).has_calls:
            return
        if (id(code) in self.library_codes or self.root.co_filename == code.co_filename) and (
                code.co_names or type(arg) is FunctionType or type(arg) is MethodType
                or any(type(c) is CodeType for c in code.co_consts)):
            mon = sys.monitoring
            mon.set_local_events(4, code, mon.events.CALL)
            self.watched[id(code)] = code

    def count_calls(self, owner):
        self.folded_calls += getattr(owner, "folded_calls", 0)
        self.retained_calls += getattr(owner, "retained_calls", 0)

    def end(self, *, final=False):
        if self.direct_handle is not None:
            # Direct bindings are always indexed regions. Their owner has
            # whole and partial counters, and no admission or SIMD feedback.
            handle, self.direct_handle = self.direct_handle, None
            try:
                self.hits = handle.owner.hits
                self.direct_hits = handle.owner.whole_hits
                self.count_calls(handle.owner)
                self.region_hits = self.hits - handle.owner.whole_hits
            finally:
                handle.close()
                self.attempted.clear()
            return
        mon = sys.monitoring
        for profile, handle in self.trials.items():
            if handle is None:
                profile.observe(0)
                continue
            try:
                owner = handle.owner
                hits = getattr(owner, "hits", 0)
                if self.cache:
                    self.cache.finish(handle, hits)
                self.hits += hits
                self.count_calls(owner)
                whole = getattr(owner, "whole_hits", 0) if profile in self.region_trials else hits
                self.region_hits += hits - whole
                if profile in self.library_trials:
                    self.library_whole_hits += whole
                if profile in self.direct_trials:
                    self.direct_hits += whole
                    if profile in self.library_trials:
                        self.library_direct_hits += whole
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
        if self.cache:
            self.cache.flush()
        if self.baseline:
            if self.trials or self.skipped != 1:
                self.baseline.samples.clear()
            else:
                self.baseline.compare(perf_counter_ns() - self.start, 0)
        self.trials.clear()
        self.attempted.clear()
        self.direct_trials.clear()
        if self.library_codes:
            # Keep bytecode-only range proofs, schedules and decoded bodies
            # under the planner's bounded weak identity cache. The analysis
            # itself holds code strongly and must still die with this job.
            for key in self.library_codes:
                del self.codes[key]
                facts = self.analyses.pop(key, None)
                if (facts is not None and facts._plan is not None
                        and key not in self.library_plans and _literal_constants(facts.code)):
                    facts._plan.remember(self.library_plans)
            self.library_codes.clear()
            self.library_trials.clear()
        # close() clears all local events. There is no next request to
        # re-instrument on the last fixed-count job.
        if final or not self.monitoring:
            self.watched.clear()
            return
        for code in self.watched.values():
            mon.set_local_events(4, code, 0)
        self.watched.clear()
        # Reset per-offset DISABLE decisions even if the next request takes
        # a different branch or rebinds the callable at the same site.
        mon.set_local_events(4, self.root, 0)
        mon.set_local_events(4, self.root, self.root_events)

    def stats(self):
        return (f" native_hits={self.hits} stencils={self.installed} regions={self.regions}"
                f" closed_forms={self.closed_forms} deferred={self.skipped}"
                f" baseline={int(self.baseline is not None)}"
                f" compile_ms={self.compile_ns / 1e6:.3f}"
                f" cache_reused={self.cache.reused if self.cache else 0}"
                f" cache_saved={self.cache.saved if self.cache else 0}"
                f" cache_hits={self.cache.hits if self.cache else 0}"
                f" fusion_groups={self.fusion_groups} fused_ops={self.fused_ops}"
                f" slot_loads_saved={self.loads_saved} slot_stores_saved={self.stores_saved}"
                f" carried_loops={self.carried_loops} simd_hits={self.simd_hits}"
                f" library_whole_hits={self.library_whole_hits}"
                f" direct_hits={self.direct_hits} library_direct_hits={self.library_direct_hits}"
                f" folded_calls={self.folded_calls} retained_calls={self.retained_calls}"
                f" stencil_hits={self.hits - self.region_hits} region_hits={self.region_hits}")

    def close(self):
        self.library_plans.clear()
        if self.direct_handle is not None:
            self.end(final=True)
        if self.monitoring:
            sys.monitoring.clear_tool_id(4)
            sys.monitoring.free_tool_id(4)
            self.monitoring = False
