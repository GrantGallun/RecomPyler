"""Opt-in import delivery. Cold and unverified functions remain original Python."""
import importlib.machinery
import os
from pathlib import Path
import sys
import types
import weakref
from .cache import DecisionCache

_active = None


def _function_references(module):
    # Finish callback-free discovery before cache I/O or compilation. Only weak
    # function identities survive; snapshots must not pin incidental resources.
    references=[];seen=set()
    module_name=vars(module).get('__name__')
    if type(module_name) is not str: return references
    def visit(value):
        if type(value) in (staticmethod,classmethod): value=value.__func__
        if type(value) is property:
            for function in (value.fget,value.fset,value.fdel):
                if function is not None: visit(function)
        elif (type(value) is types.FunctionType and type(value.__module__) is str
              and value.__module__==module_name and id(value) not in seen):
            seen.add(id(value));references.append(weakref.ref(value))
    for value in tuple(vars(module).values()):
        if issubclass(type(value),type):
            members=type.__dict__['__dict__'].__get__(value)
            if type(members.get('__module__')) is str and members['__module__']==module_name:
                for member in tuple(members.values()): visit(member)
        else: visit(value)
    return references


def _functions(module):
    for reference in _function_references(module):
        function=reference()
        if function is not None: yield function


class _Loader:
    def __init__(self, original, session): self.original,self.session = original,session
    def __getattr__(self, name): return getattr(self.original,name)
    def create_module(self, spec):
        spec.loader = self.original
        try: return self.original.create_module(spec)
        finally: spec.loader = self
    def exec_module(self, module):
        module.__loader__ = self.original
        module.__spec__.loader = self.original
        self.original.exec_module(module)
        self.session.process_module(module)


class _Finder:
    def __init__(self, session): self.session = session
    def find_spec(self, fullname, path=None, target=None):
        if not self.session.selected(fullname): return None
        spec = importlib.machinery.PathFinder.find_spec(fullname,path,target)
        if spec is not None and isinstance(spec.loader,importlib.machinery.SourceFileLoader):
            spec.loader = _Loader(spec.loader,self.session)
            return spec
        return None


class LibrarySession:
    def __init__(self, packages, cache, profile, *, program_context=None, trial_receipt=None):
        self.packages = tuple(packages)
        self.cache = cache
        self.profile = profile
        self.program_context = program_context
        self._trial_receipt = trial_receipt
        self._program = None
        self._program_checked = False
        self._admission_failed = False
        self._pending = {}
        self.finder = _Finder(self)
        self.handles = []
        self.installations = weakref.WeakKeyDictionary()
        self.codes = {}
        self.counts = {}
        self.tool_id = None
        self.closed = False
        self.report = {'eligible':0,'prepared':0,'installed':0,'declined':[],'artifact_cache':'whole-program-approved native DLL; unsupported bodies remain Python'}

    def selected(self, name):
        return type(name) is str and not (name == 'recompyler' or name.startswith('recompyler.')) and (
            not self.packages or any(name == p or name.startswith(p+'.') for p in self.packages))

    def _enroll(self, function):
        code = function.__code__
        key = id(code)
        if key not in self.codes:
            def remove(reference):
                if self.codes.get(key) is reference:
                    self.codes.pop(key,None);self.counts.pop(key,None)
            self.codes[key] = weakref.ref(code,remove)
            self.counts[key] = 0

    def hotness(self, function):
        code = function.__code__
        reference = self.codes.get(id(code))
        return self.counts.get(id(code),0) if reference and reference() is code else 0

    def _start(self):
        if self.profile:
            monitoring = getattr(sys,'monitoring',None)
            if monitoring is None: raise RuntimeError('library hotness profiling requires sys.monitoring')
            for tool_id in range(5,-1,-1):
                try: monitoring.use_tool_id(tool_id,'recompyler-library-hotness')
                except ValueError: continue
                self.tool_id = tool_id;break
            if self.tool_id is None: raise RuntimeError('no free monitoring tool ID')
            def started(code,offset):
                key = id(code)
                reference = self.codes.get(key)
                if reference and reference() is code: self.counts[key] += 1
            monitoring.register_callback(self.tool_id,monitoring.events.PY_START,started)
            monitoring.set_events(self.tool_id,monitoring.events.PY_START)
        if not self.profile:
            self._program = self._trial_receipt or self.cache.program_receipt(self.program_context)
            self._program_checked = True
            modules=tuple(sorted({m['module'] for m in self._program['members']})) if self._program else ()
            if not modules:return
            from recompyler import _rploader
            self.finder=_rploader.module_filter(modules,self.finder.find_spec)
        index = next((i for i,finder in enumerate(sys.meta_path) if finder is importlib.machinery.PathFinder),len(sys.meta_path))
        sys.meta_path.insert(index,self.finder)

    def _install_artifact(self,function,receipt):
        # Keep source-code witnesses scoped to this operation. The returned
        # native handle borrows its source identities and does not extend life.
        from .artifacts import ArtifactCache
        from recompyler.ir.entry import install_frame_entry
        artifacts=ArtifactCache(self.cache.directory/'native',compiler_tag=self.cache.compiler_tag)
        loaded=artifacts.load(function)
        if loaded is None: raise ValueError('verified native artifact unavailable')
        self.report['prepared'] += 1
        if (loaded['key']!=receipt['key'] or loaded['object_digest']!=receipt['artifact_digest']
                or loaded['manifest_digest']!=receipt.get('artifact_manifest_digest')):
            raise ValueError('measurement refers to different native artifact provenance')
        code,owner,prepared=loaded['_code'],loaded['_owner'],loaded['_prepared']
        if owner.abi=='callback-free-vectorcall':
            from recompyler.ir import _entry_native
            from recompyler.ir.compiler import _frameless_candidates
            candidate=_frameless_candidates.get(function)
            if (_entry_native._compilation_handle(function) is not prepared or candidate is None
                    or candidate.owner is not owner or not candidate.source_matches(function)):
                raise ValueError('cached frameless owner changed')
            candidate.install()
            if not candidate.active:raise ValueError('canonical cached frameless entry declined')
            return candidate
        handle=install_frame_entry(function,owner.body_address,owner,
            seed_arguments=(None,)*code.co_argcount,entry_offset=owner.entry_offset,
            expected_code=code,expected_prepared=prepared)
        if handle is not prepared or not handle.active:
            raise ValueError('canonical artifact entry declined')
        return handle

    def process_module(self, module):
        if type(module) is not types.ModuleType or self.closed: return
        module_name=vars(module).get('__name__')
        if not self.selected(module_name): return
        if not self.profile and self.program_context is None and self._trial_receipt is None: return
        for function in _functions(module):
            self.process_function(function)

    def process_function(self, function):
        """Apply the normal receipt policy to an actual factory result.

        Returns the original function. No wrapper, compilation or invocation is
        introduced; missing and slower cache receipts leave its entry unchanged.
        """
        if self.closed or self._admission_failed or type(function) is not types.FunctionType:
            return function
        if not self.selected(function.__module__) or type(function.__qualname__) is not str: return function
        existing = self.installations.get(function)
        if existing is not None and existing.active: return function
        if not self.profile and self.program_context is None and self._trial_receipt is None: return function
        if self.profile:self._enroll(function)
        try:
            from .admission import member_identity, policy_stamp
            if not self._program_checked:
                self._program = self._trial_receipt or self.cache.program_receipt(self.program_context)
                self._program_checked = True
            if self._program is None:
                self.report['declined'].append(dict(function=function.__qualname__,reason='whole-program measured receipt required'))
                return function
            identity = member_identity(function,policy_stamp(self.cache))
            member = next((item for item in self._program['members']
                           if item['identity']==identity['identity']),None)
            if member is None:return function
            if member['key']!=identity['key']:
                raise ValueError('whole-program member code changed')
            previous=self._pending.get(member['identity'])
            if previous is not None and previous() is not function:
                raise ValueError('whole-program member function replaced')
            def retired(reference):
                if not self.closed:self._retire_set()
            self._pending[member['identity']]=weakref.ref(function,retired)
            if len(self._pending)!=len(self._program['members']):return function
            # Keep only weak refs while waiting for factories/imports. Once all
            # arrive, validate the entire set before attaching any entry.
            sources=[]
            for expected in self._program['members']:
                source=self._pending[expected['identity']]()
                if source is None or member_identity(source,policy_stamp(self.cache))['key']!=expected['key']:
                    raise ValueError('whole-program pending member changed or disappeared')
                sources.append((source,expected))
            from recompyler import _rploader
            for source,expected in sources:
                self.report['eligible'] += 1
                handle=_rploader.attach(source,self._program['artifact']['path'],expected['entry'])
                if handle is None or not handle.active:
                    raise ValueError('native DLL source/ABI admission declined; set retired')
                self.handles.append(handle)
                self.installations[source]=handle
                self.report['prepared'] += 1
            if not all(handle.active for handle in self.handles):
                raise ValueError('whole-program member retired during attachment')
            self.report['installed']=len(self.handles)
        except Exception as exc:
            self._retire_set()
            self.report['declined'].append({'function':function.__qualname__,'reason':type(exc).__name__+': '+str(exc)})
        return function

    def _retire_set(self):
        self._admission_failed = True
        self._pending.clear()
        for handle in reversed(self.handles): handle.close()
        self.handles.clear()
        self.installations.clear()
        self.report['installed'] = 0

    def installation_snapshot(self):
        """Active owned handles, including factory functions, without a compiler import."""
        if self.handles and not all(handle.active for handle in self.handles):self._retire_set()
        identities = set(); count = 0
        for function, handle in tuple(self.installations.items()):
            if not handle.active: continue
            module, name, code = function.__module__, function.__qualname__, function.__code__
            if not handle.active: continue
            count += 1
            if type(module) is str and type(name) is str:
                identities.add(module+':'+name+':'+str(code.co_firstlineno))
        return count, sorted(identities)

    def close(self):
        if self.closed: return
        self.closed = True
        if self.finder in sys.meta_path: sys.meta_path.remove(self.finder)
        if self.tool_id is not None:
            monitoring = sys.monitoring
            monitoring.set_events(self.tool_id,0)
            monitoring.register_callback(self.tool_id,monitoring.events.PY_START,None)
            monitoring.free_tool_id(self.tool_id)
        for handle in reversed(self.handles): handle.close()
        self.installations.clear()
        self.handles.clear()
        self._pending.clear()


def enable(*, packages=(), cache_dir=None, cache=None, profile=False, program_context=None):
    """Enable only verified hot library decisions; returns a closable session.

    Eligible receipts must name the exact verified relocatable native object.
    Missing or stale artifacts remain Python; this path never compiles a body.
    Persistent decisions never supply raw process addresses or invented timings.
    """
    global _active
    if _active is not None and not _active.closed: return _active
    if isinstance(packages,str): packages = (packages,)
    if cache is None:
        directory = cache_dir if cache_dir is not None else os.environ.get('RECOMPYLER_LIBRARY_CACHE') or Path(os.environ.get('RECOMPYLER_CACHE','.recompyler-cache'))/'libraries'
        cache = DecisionCache(directory)
    session = LibrarySession(packages,cache,profile,program_context=program_context)
    try:
        session._start()
        for name,module in tuple(sys.modules.items()):
            if type(module) is types.ModuleType and session.selected(name): session.process_module(module)
    except BaseException:
        session.close();raise
    _active = session
    return session


def disable():
    global _active
    if _active is not None: _active.close()
    _active = None

