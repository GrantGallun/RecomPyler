"""Nonescaping local visitors compiled through the shared managed frontend."""
import ast
import builtins
import types
from . import provenance
from ._call_bridge import CallRegion, UnsupportedCall
from ._structures import _StructureCompiler
from ._managed_recursion import recursive_descent, recursion_budget_clear
from ._text_owners import observers_clear
from .managed import _admitted_arguments

_AST = ast.AST
_AST_NAME = ast.Name
_ITER_CHILDREN = ast.iter_child_nodes
_ITER_FIELDS = ast.iter_fields
_ITER_CODES = (_ITER_CHILDREN.__code__, _ITER_FIELDS.__code__)
_AST_CLASSES = frozenset(value for value in vars(ast).values()
    if type(value) is type and _AST in type.__dict__['__mro__'].__get__(value))
_AST_FIELDS = {kind: vars(kind).get('_fields', ()) for kind in _AST_CLASSES}
_AST_DICT = vars(_AST)['__dict__']
_AST_GETATTRIBUTE = vars(_AST)['__getattribute__']
_FIELD_NAMES = {'_fields', '__class__'} | {name for names in _AST_FIELDS.values()
    if type(names) is tuple for name in names if type(name) is str}
_MISSING = object()


def _activation(names, values):
    return dict(zip(names, values))


def _read_free(frame, name):
    if name not in frame:
        raise NameError(f"cannot access free variable '{name}' where it is not associated with a value in enclosing scope", name=name)
    return frame[name]


def _ast_graph(values, physical_fields=(), attributes=()):
    """Only bounded inert syntax trees enter structural native recursion."""
    if not _admitted_arguments(values, _FIELD_NAMES|set(attributes),physical_fields):return False
    pending=list(values);seen=set();budget=4096
    while pending:
        value=pending.pop();budget-=1
        if budget<0:return False
        cls=type(value)
        if type(cls) is not type:return False
        if cls in (str,bytes,int,float,complex,bool,type(None)):continue
        if id(value) in seen:continue
        seen.add(id(value))
        if cls in (list,tuple):pending.extend(value);continue
        if cls not in _AST_CLASSES:return False
        if vars(cls).get('_fields', ()) is not _AST_FIELDS[cls]:return False
        data=_AST_DICT.__get__(value,cls)
        if '_fields' in data:return False
        if cls is _AST_NAME and 'id' in data and type(data['id']) is not str:return False
        pending.extend(data.values())
    return True


class _VisitorCompiler(_StructureCompiler):
    allow_closure_cells = True

    def __init__(self, fn, root=None):
        super().__init__(fn)
        extra_names=list(fn.__code__.co_cellvars)+list(fn.__code__.co_freevars)
        self.names += extra_names
        self.constants += extra_names
        self.parameters = list(fn.__code__.co_varnames[:fn.__code__.co_argcount+fn.__code__.co_kwonlyargcount])
        self.root = self if root is None else root
        self.is_child = root is not None
        if self.is_child:
            self.pool = root.pool
            self.helper_name = root.helper_name
            self.parameters = list(fn.__code__.co_varnames[:fn.__code__.co_argcount])
            self.free_names = set(fn.__code__.co_freevars)-{self.helper_name}
            return
        if fn.__closure__:raise UnsupportedCall('external closure cells are not yet supported by native visitors')
        definitions=[part for part in self.node.body if isinstance(part,ast.FunctionDef)]
        all_definitions=[part for part in ast.walk(self.node) if isinstance(part,ast.FunctionDef) and part is not self.node]
        if len(definitions)!=1 or len(all_definitions)!=1:
            raise UnsupportedCall('native visitor requires one statically nonescaping local helper')
        definition=definitions[0];self.helper_name=definition.name;self.definition=definition
        args=definition.args
        if definition.returns is not None or any(arg.annotation is not None for arg in args.posonlyargs+args.args+args.kwonlyargs):raise UnsupportedCall('local visitor annotations require function creation')
        if definition.decorator_list or args.defaults or any(value is not None for value in args.kw_defaults) or args.vararg or args.kwarg or args.kwonlyargs or getattr(definition,'type_params',()):
            raise UnsupportedCall('local visitor decorators/defaults/variadics require function creation')
        if any(arg.arg==self.helper_name for arg in args.posonlyargs+args.args):
            raise UnsupportedCall('local helper binding is shadowed')
        parents={child:parent for parent in ast.walk(self.node) for child in ast.iter_child_nodes(parent)}
        for part in ast.walk(self.node):
            if isinstance(part,ast.Name) and part.id==self.helper_name:
                parent=parents.get(part)
                if not isinstance(part.ctx,ast.Load) or not isinstance(parent,ast.Call) or parent.func is not part:
                    raise UnsupportedCall('local helper must be statically nonescaping and unrebound')
                if part.lineno<definition.lineno:raise UnsupportedCall('local helper is read before its definition')
        matches=[code for code in fn.__code__.co_consts if type(code) is types.CodeType and code.co_name==self.helper_name]
        if len(matches)!=1:raise UnsupportedCall('original local helper code is not unique')
        code=matches[0]
        child_fn=types.FunctionType(code,fn.__globals__,closure=tuple(types.CellType(None) for _ in code.co_freevars) or None)
        if child_fn.__builtins__ is not fn.__builtins__:
            raise UnsupportedCall('nested builtin context requires interpreter fallback')
        self.child=_VisitorCompiler(child_fn,self)
        self._guards=[]
        self._builtin_binding=fn.__globals__.get('__builtins__',_MISSING)
        self._prove_calls()
        proof=recursive_descent(self.child.node,self.child.parameters,
            lambda target:isinstance(target,ast.Name) and target.id==self.helper_name,
            lambda target:self._iterator_call(target,self.child))
        if proof is None:raise UnsupportedCall('native visitor recursive progress is not proved')
        self.recursive=proof[1]
        self.guard_fields=set(proof[0])
        root_proof=recursive_descent(self.node,self.parameters,
                lambda target:isinstance(target,ast.Name) and target.id==self.helper_name,
                lambda target:self._iterator_call(target,self),root_calls=True) if self.recursive else (set(),False)
        if root_proof is None:
            raise UnsupportedCall('recursive visitor root arguments are not proved in the admitted graph')
        self.guard_fields.update(root_proof[0])

    def _resolve(self, name):
        namespace=self.fn.__globals__ if name in self.fn.__globals__ else self.fn.__builtins__
        if name not in namespace:raise UnsupportedCall('visitor binding is absent: '+name)
        value=namespace[name]
        self._guards.append((namespace,name,value))
        return value

    def _iterator_call(self, target, scope=None):
        scope=scope or self
        if not isinstance(target,ast.Attribute) or target.attr!='iter_child_nodes' or not isinstance(target.value,ast.Name):return False
        if target.value.id in scope.locals or target.value.id in scope.fn.__code__.co_freevars:return False
        namespace=self.fn.__globals__ if target.value.id in self.fn.__globals__ else self.fn.__builtins__
        return namespace.get(target.value.id) is ast

    @staticmethod
    def _scope_nodes(node):
        pending=list(reversed(node.body))
        while pending:
            part=pending.pop()
            yield part
            if isinstance(part,(ast.FunctionDef,ast.ClassDef,ast.Lambda)):continue
            pending.extend(reversed(list(ast.iter_child_nodes(part))))

    def _prove_calls(self):
        scopes=(self,self.child)
        builders={}
        for scope in scopes:
            owned=set();unknown=set()
            for part in self._scope_nodes(scope.node):
                if isinstance(part,ast.For):
                    for target in ast.walk(part.target):
                        if isinstance(target,ast.Name):unknown.add(target.id);owned.discard(target.id)
                if isinstance(part,ast.Assign):
                    safe=isinstance(part.value,ast.List) and all(isinstance(item,ast.Constant) for item in part.value.elts)
                    if isinstance(part.value,ast.Call) and isinstance(part.value.func,ast.Name) and not part.value.args and not part.value.keywords:
                        name=part.value.func.id
                        if name in scope.locals or name in scope.fn.__code__.co_freevars:
                            safe=False
                        else:
                            value=self._resolve(name)
                            safe=value is set or value is list
                    for target in part.targets:
                        if not isinstance(target,ast.Name):raise UnsupportedCall('native visitor cannot mutate the input graph')
                        if safe and target.id not in unknown:owned.add(target.id)
                        else:unknown.add(target.id);owned.discard(target.id)
                if isinstance(part,(ast.AugAssign,ast.Delete,ast.Global,ast.Nonlocal,ast.With,ast.Try)):
                    raise UnsupportedCall('visitor effects need an explicit continuation')
            builders[scope]=owned
        for scope in scopes:
            owned=builders[scope] | (builders[self] & scope.free_names if scope.is_child else set())
            for part in self._scope_nodes(scope.node):
                if isinstance(part,ast.Call):
                    target=part.func
                    if isinstance(target,ast.Name):
                        if target.id==self.helper_name:continue
                        if target.id in scope.locals or target.id in scope.fn.__code__.co_freevars:
                            raise UnsupportedCall('visitor callee binding is shadowed')
                        value=self._resolve(target.id)
                        if not any(value is allowed for allowed in (builtins.isinstance,set,list)):
                            raise UnsupportedCall('recursive visitor call is not proved read-only')
                    elif isinstance(target,ast.Attribute) and isinstance(target.value,ast.Name):
                        if target.value.id in owned and target.attr in ('add','append'):continue
                        if self._iterator_call(target,scope):
                            module=self._resolve(target.value.id)
                            self._guards.append((vars(module),target.attr,_ITER_CHILDREN));continue
                        raise UnsupportedCall('recursive visitor capture/method binding is not proved')
                    else:raise UnsupportedCall('visitor callee requires general function creation')
                if isinstance(part,ast.Attribute) and isinstance(part.value,ast.Name):
                    if part.value.id in scope.locals or part.value.id in scope.fn.__code__.co_freevars:continue
                    namespace=self.fn.__globals__ if part.value.id in self.fn.__globals__ else self.fn.__builtins__
                    if namespace.get(part.value.id) is ast:
                        value=vars(ast).get(part.attr,_MISSING)
                        if part.attr!='iter_child_nodes' and type(value) is not type:
                            raise UnsupportedCall('visitor AST dependency is not a class')
                        self._guards.append((vars(ast),part.attr,value))

    def name(self, name):
        if self.is_child and name in self.free_names:
            original=next(value for value in self.fn.__code__.co_freevars if value==name)
            return self.runtime_call(self.pooled(_read_free),['_scope',self.pooled(original)])
        return super().name(name)

    def expression(self, node):
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id==self.helper_name:
            child=self.root.child
            if any(isinstance(arg,ast.Starred) for arg in node.args) or any(key.arg is None for key in node.keywords):
                raise UnsupportedCall('expanded local visitor arguments are not supported')
            parameters=child.parameters
            if len(node.args)>len(parameters):raise UnsupportedCall('local visitor argument binding requires interpreter fallback')
            values={name:self.expression(arg) for name,arg in zip(parameters,node.args)}
            for key in node.keywords:
                if key.arg in parameters[:child.fn.__code__.co_posonlyargcount] or key.arg not in parameters or key.arg in values:raise UnsupportedCall('local visitor argument binding requires interpreter fallback')
                values[key.arg]=self.expression(key.value)
            if set(values)!=set(parameters):raise UnsupportedCall('local visitor arguments are incomplete')
            packed=self.operation('_tuple_object',*[values[name] for name in parameters])
            frame=self.runtime_call(self.pooled(_activation),[self.pooled(tuple(parameters)),packed])
            scope='_scope' if self.is_child else '_frame'
            result=self.fresh()
            self.line('_counts[1] += 1')
            self.line(result+',_ok = _helper0(_pool,'+frame+',_namespace,_builtins,_errors,_counts,'+scope+')')
            self.line('if not _ok: return _errors,False')
            return result
        return super().expression(node)

    def statements(self, body):
        for statement in body:
            if isinstance(statement,ast.FunctionDef):
                if self.is_child or statement is not self.definition:raise UnsupportedCall('additional local function scope is not supported')
                self.line('pass')
            else:super().statements([statement])

    def compile(self):
        from numba import njit,types as ntypes
        from ._managed_native import managed
        child=self.child
        child.statements(child.node.body)
        child.line('return '+child.pooled(None)+',True')
        child_source='def _helper0(_pool,_frame,_namespace,_builtins,_errors,_counts,_scope):\n'+'\n'.join(child.lines)+'\n'
        self.statements(self.node.body)
        self.line('return '+self.pooled(None)+',True')
        root_source='def _run(_pool,_frame,_namespace,_builtins,_errors,_counts):\n'+'\n'.join(self.lines)+'\n'
        source=child_source+'\n'+root_source
        namespace=self.native_namespace()
        exec(compile(source,'<recompyler native visitor>','exec'),namespace)
        array=ntypes.Array(ntypes.int64,1,'C')
        result_type=ntypes.Tuple((managed,ntypes.boolean))
        helper_signature=result_type(*([managed]*5+[array,managed]))
        helper=njit(helper_signature)(namespace['_helper0']);namespace['_helper0']=helper
        root_signature=result_type(*([managed]*5+[array]))
        run=njit(root_signature)(namespace['_run'])
        self.helper_dispatcher=helper
        return next(iter(run.overloads.values())).entry_point,tuple(self.pool),source

    def entry_guard(self, passed):
        if self.recursive and not recursion_budget_clear():return False
        if not observers_clear((self.fn,self.child.fn)):return False
        if not provenance._inert_namespaces(self.fn):return False
        if self.fn.__globals__.get('__builtins__',_MISSING) is not self._builtin_binding:return False
        for namespace,name,value in self._guards:
            if namespace.get(name,_MISSING) is not value:return False
            if namespace is self.fn.__builtins__ and name in self.fn.__globals__:return False
        if ast.iter_child_nodes is not _ITER_CHILDREN or ast.iter_fields is not _ITER_FIELDS:return False
        if (_ITER_CHILDREN.__code__,_ITER_FIELDS.__code__)!=_ITER_CODES:return False
        if _ITER_CHILDREN.__globals__.get('iter_fields') is not _ITER_FIELDS:return False
        for namespace in (_ITER_CHILDREN.__globals__,_ITER_FIELDS.__globals__):
            if any(type(key) is not str for key in namespace):return False
            for name,value in (('AST',_AST),('isinstance',builtins.isinstance),('list',list),('getattr',getattr),('AttributeError',AttributeError)):
                if namespace.get(name,self.fn.__builtins__.get(name,_MISSING)) is not value:return False
        if vars(_AST).get('__getattribute__') is not _AST_GETATTRIBUTE:return False
        return _ast_graph(passed,self.guard_fields,self.fn.__code__.co_names+self.child.fn.__code__.co_names)


class VisitorRegion(CallRegion):
    compiler_type=_VisitorCompiler
    counter_slots=2

    def __init__(self,fn,*,call_kinds=False):
        self.native_helper_calls=0
        self.compiler=None
        super().__init__(fn,call_kinds=call_kinds)

    def make_compiler(self,fn):
        self.compiler=self.compiler_type(fn)
        return self.compiler

    def admit_entry(self,passed):
        return self.compiler.entry_guard(passed)

    def record_counters(self,counts):
        super().record_counters(counts)
        self.native_helper_calls+=int(counts[1])

    @property
    def whole_function_fallback_calls(self):return self.fallback_calls


def lift_visitors(fn,*,call_kinds=False):
    return VisitorRegion(fn,call_kinds=call_kinds)
