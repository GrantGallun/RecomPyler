"""Original-code function creation with real, shared CPython closure cells."""
import ast
import types

from . import provenance
from ._call_bridge import CallRegion, UnsupportedCall
from ._structures import _StructureCompiler
from ._managed_frames import Frame as _Frame
from ._managed_cells import CellAccess
from ._text_owners import observers_clear


def _closure_at(frame,names):return tuple(frame.cells[name] for name in names)


def _read_free(frame,name):
    if name not in frame:
        raise NameError(f"cannot access free variable '{name}' where it is not associated with a value in enclosing scope",name=name)
    return frame[name]


class _FunctionCompiler(CellAccess,_StructureCompiler):
    allow_closure_cells=True

    def __init__(self,fn):
        super().__init__(fn)
        self.names+=list(fn.__code__.co_cellvars)+list(fn.__code__.co_freevars)
        self.constants+=list(fn.__code__.co_cellvars)+list(fn.__code__.co_freevars)
        self.free_names=set(fn.__code__.co_freevars)
        self.configure_cells(fn.__code__.co_cellvars+fn.__code__.co_freevars,fn.__code__.co_freevars)

    def original_code(self,node):
        code=self.binding.nested_codes.get(provenance.site(node))
        if type(code) is not types.CodeType:raise UnsupportedCall('original nested code site is not uniquely bound')
        return code

    def lower(self,lines):
        return super().lower(self.cell_prefix(lines))

    def name(self,name):
        if name in self.cell_slots:return self.read_cell(name)
        return super().name(name)

    def assign(self,target,value):
        if isinstance(target,ast.Name) and target.id in self.cell_slots:return self.write_cell(target.id,value)
        return super().assign(target,value)

    def function_value(self,node):
        if not isinstance(node,(ast.FunctionDef,ast.GeneratorExp)):
            raise UnsupportedCall('unsupported function-creation scope')
        site=provenance.site(node)
        code=self.original_code(node)
        from ._managed_calls import function_object
        self.intrinsics['_function_object']=function_object
        if code.co_freevars:
            closure=self.operation('_tuple_object',*[self.cell_slots[name] for name in code.co_freevars])
        else:closure=self.pooled(None)
        defaults=self.pooled(None);keywords=self.pooled(None)
        if isinstance(node,ast.FunctionDef):
            args=node.args
            if node.returns is not None or getattr(node,'type_params',()) or any(arg.annotation is not None for arg in args.posonlyargs+args.args+args.kwonlyargs+([args.vararg] if args.vararg else [])+([args.kwarg] if args.kwarg else [])):
                raise UnsupportedCall('lazy annotations/type parameters require function annotation creation')
            constant_defaults=self.binding.definition_defaults.get(site)
            if constant_defaults is not None:defaults=self.pooled(constant_defaults)
            elif args.defaults:defaults=self.operation('_tuple_object',*[self.expression(value) for value in args.defaults])
            items=[]
            for index,value in enumerate(args.kw_defaults):
                if value is None:continue
                name=code.co_varnames[code.co_argcount+index]
                candidates=[key for key in self.binding.definition_keywords.get(site,()) if key==name]
                if not candidates or any(key is not candidates[0] for key in candidates):
                    raise UnsupportedCall('original keyword-default key owner is not uniquely bound')
                items += [self.pooled(candidates[0]),self.expression(value)]
            if items:keywords=self.operation('_dict_object',*items)
        return self.operation('_function_object',self.pooled(code),'_namespace',closure,defaults,keywords)

    def expression(self,node):
        if isinstance(node,ast.GeneratorExp):
            if any(gen.is_async for gen in node.generators):raise UnsupportedCall('async generator construction')
            function=self.function_value(node)
            iterator=self.operation('_getiter_object',self.expression(node.generators[0].iter))
            return self.runtime_call(function,[iterator],counted=True)
        if isinstance(node,(ast.ListComp,ast.SetComp,ast.DictComp)):
            raise UnsupportedCall('inline comprehension cell scope requires shared frame support')
        return super().expression(node)

    def statements(self,body):
        for node in body:
            if isinstance(node,ast.FunctionDef):
                decorators=[self.expression(value) for value in node.decorator_list]
                function=self.function_value(node)
                for decorator in reversed(decorators):function=self.runtime_call(decorator,[function],counted=True)
                self.assign(ast.Name(id=node.name,ctx=ast.Store()),function)
            else:super().statements([node])



class FunctionRegion(CallRegion):
    compiler_type=_FunctionCompiler

    def admit_entry(self,passed):
        fn=self.original
        if not observers_clear((fn,)) or not provenance._inert_namespaces(fn):return False
        return True

    def make_frame(self,passed):
        return _Frame(self.original,zip(self.entry.names,passed))


def lift_functions(fn):return FunctionRegion(fn)
