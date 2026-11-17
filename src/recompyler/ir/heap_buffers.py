"""Offline lowering of generated, checked scalar/heap source to native buffer IR.

This is a raw kernel backend, not Python function admission. Callers own buffer
validity and source/PC/lifetime/materialization proofs. No source is executed or
installed here. Unknown syntax and nonuniform scalar representations decline.
"""
import ast
from dataclasses import dataclass
import hashlib
from llvmlite import binding, ir
from .numeric_ops import FloatOps


class UnsupportedBufferKernel(ValueError):
    pass


_WORD=ir.IntType(64)
_DOUBLE=ir.DoubleType()
_ARRAYS={'F':_DOUBLE,'I':_WORD,'top':_WORD,'st':ir.IntType(8)}


def _type(kind):
    if kind in _ARRAYS:
        return ir.LiteralStructType([_ARRAYS[kind].as_pointer(),_WORD])
    return _DOUBLE if kind=='d' else _WORD


def _join(left,right):
    if left==right:return left
    if left in ('i','u') and right in ('i','u'):raise UnsupportedBufferKernel('mixed signedness requires a proof')
    if left in ('i','u','d') and right in ('i','u','d'):return 'd'
    raise UnsupportedBufferKernel('incompatible raw representations')


@dataclass(frozen=True)
class BufferKernel:
    module: object
    symbol: str
    function_count: int
    source_digest: str
    result_schema_code: str = ''
    representation: str = 'checked-heap-v1'
    float_domain_proved: bool = False


class _Function:
    def __init__(self, compiler, node, kinds):
        self.compiler,self.node=compiler,node
        arguments=node.args
        if (arguments.posonlyargs or arguments.vararg or arguments.kwonlyargs or arguments.kwarg
                or arguments.defaults or len(arguments.args)!=len(kinds)):
            raise UnsupportedBufferKernel('fixed positional raw signature required')
        self.params=tuple(arg.arg for arg in arguments.args)
        if len(set(self.params))!=len(self.params):raise UnsupportedBufferKernel('duplicate argument')
        self.kinds=dict(zip(self.params,kinds))
        self.result=None
        self.calls={}
        self.infer(node.body)
        if self.result not in ('i','u','d'):raise UnsupportedBufferKernel('scalar return required')
        self.function=ir.Function(compiler.module,ir.FunctionType(_type(self.result),[_type(k) for k in kinds]),
                                  compiler.prefix+node.name+'_'+str(len(compiler.functions)))
        self.function.linkage='internal'

    def expression(self,node):
        if isinstance(node,ast.Constant) and type(node.value) in (bool,int,float):
            if type(node.value) is int and not -(1<<63)<=node.value<(1<<63):
                raise UnsupportedBufferKernel('constant outside raw 64-bit representation')
            return 'd' if type(node.value) is float else 'i'
        if isinstance(node,ast.Name):
            if node.id not in self.kinds:raise UnsupportedBufferKernel('unproved local '+node.id)
            return self.kinds[node.id]
        if isinstance(node,ast.Subscript):
            kind=self.expression(node.value)
            if kind not in _ARRAYS or self.expression(node.slice) not in ('i','u'):
                raise UnsupportedBufferKernel('scalar integer buffer index required')
            return 'd' if kind=='F' else 'i'
        if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub,ast.Not,ast.Invert)):
            if isinstance(node.op,ast.USub) and isinstance(node.operand,ast.Constant) and type(node.operand.value) is int and node.operand.value==1<<63:return 'i'
            kind=self.expression(node.operand)
            if kind not in ('i','u','d') or isinstance(node.op,ast.Invert) and kind=='d':
                raise UnsupportedBufferKernel('scalar unary operation required')
            return 'i' if isinstance(node.op,ast.Not) else kind
        if isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Add,ast.Sub,ast.Mult,ast.Div,ast.BitXor,ast.BitAnd,ast.BitOr)):
            kind=_join(self.expression(node.left),self.expression(node.right))
            if kind not in ('i','u','d') or isinstance(node.op,ast.Div) and kind!='d':
                raise UnsupportedBufferKernel('unsupported raw arithmetic')
            if kind=='d' and isinstance(node.op,(ast.BitXor,ast.BitAnd,ast.BitOr)):
                raise UnsupportedBufferKernel('integer bit operation required')
            return kind
        if isinstance(node,ast.Compare) and len(node.ops)==1 and isinstance(node.ops[0],(ast.Eq,ast.NotEq,ast.Lt,ast.LtE,ast.Gt,ast.GtE)):
            if _join(self.expression(node.left),self.expression(node.comparators[0])) not in ('i','u','d'):
                raise UnsupportedBufferKernel('scalar comparison required')
            return 'i'
        if isinstance(node,ast.BoolOp):
            for value in node.values:
                if self.expression(value)!='i':raise UnsupportedBufferKernel('signed integer boolean condition required')
            return 'i'
        if isinstance(node,ast.IfExp):
            if self.expression(node.test) not in ('i','u'):raise UnsupportedBufferKernel('integer condition required')
            return _join(self.expression(node.body),self.expression(node.orelse))
        if isinstance(node,ast.Call) and not node.keywords:
            kinds=tuple(self.expression(arg) for arg in node.args)
            name=node.func.id if isinstance(node.func,ast.Name) else None
            if isinstance(node.func,ast.Attribute) and isinstance(node.func.value,ast.Name) and node.func.value.id=='np':
                if node.func.attr in ('int64','uint64') and len(kinds)==1 and kinds[0] in ('i','u'):
                    return 'u' if node.func.attr=='uint64' else 'i'
            if name=='len' and len(kinds)==1 and kinds[0] in _ARRAYS:return 'i'
            if name=='float' and len(kinds)==1 and kinds[0] in ('i','u','d'):return 'd'
            if name in self.compiler.nodes:
                callee=self.compiler.analyse(name,kinds)
                self.calls[id(node)]=callee
                return callee.result
        raise UnsupportedBufferKernel('unsupported raw expression: '+ast.dump(node,include_attributes=False)[:160])

    def bind(self,target,kind):
        if not isinstance(target,ast.Name) or kind not in ('i','u','d'):
            raise UnsupportedBufferKernel('scalar local assignment required')
        previous=self.kinds.get(target.id)
        if previous is not None and previous!=kind:
            raise UnsupportedBufferKernel('changing raw scalar representation')
        if previous in _ARRAYS:raise UnsupportedBufferKernel('buffer rebinding')
        self.kinds[target.id]=previous or kind

    def infer(self,statements):
        for node in statements:
            if isinstance(node,ast.Assign) and len(node.targets)==1:
                target=node.targets[0]
                if isinstance(target,ast.Tuple) and isinstance(node.value,ast.Tuple) and len(target.elts)==len(node.value.elts):
                    kinds=[self.expression(value) for value in node.value.elts]
                    for part,kind in zip(target.elts,kinds):self.bind(part,kind)
                    continue
                kind=self.expression(node.value)
                if isinstance(target,ast.Subscript):
                    destination=self.expression(target)
                    if destination=='i' and kind not in ('i','u'):raise UnsupportedBufferKernel('integer buffer store required')
                else:self.bind(target,kind)
            elif isinstance(node,ast.AugAssign):
                if not isinstance(node.target,ast.Name):raise UnsupportedBufferKernel('augmented buffer targets require a single-evaluation proof')
                kind=self.expression(ast.BinOp(node.target,node.op,node.value))
                if isinstance(node.target,ast.Name):self.bind(node.target,kind)
                else:self.expression(node.target)
            elif isinstance(node,ast.Return):
                kind=self.expression(node.value)
                self.result=kind if self.result is None else _join(self.result,kind)
            elif isinstance(node,ast.If):
                self.expression(node.test);self.infer(node.body);self.infer(node.orelse)
            elif isinstance(node,ast.While) and not node.orelse:
                self.expression(node.test);self.infer(node.body)
            elif isinstance(node,ast.For) and not node.orelse:
                call=node.iter
                if not isinstance(call,ast.Call) or not isinstance(call.func,ast.Name) or call.func.id!='range' or call.keywords or not 1<=len(call.args)<=3:
                    raise UnsupportedBufferKernel('raw range loop required')
                if any(self.expression(a)!='i' for a in call.args):raise UnsupportedBufferKernel('signed integer range required')
                self.bind(node.target,'i');self.infer(node.body)
            elif isinstance(node,(ast.Break,ast.Continue,ast.Pass)):
                pass
            else:raise UnsupportedBufferKernel('unsupported raw statement: '+type(node).__name__)


class _Compiler:
    def __init__(self,source,schema_code,float_domain_proved,fixed_matrix_capacity):
        self.module=ir.Module(name='checked_heap_buffers')
        self.digest=hashlib.sha256(source.encode()+(b'\0result-schema-v1:'+schema_code.encode() if schema_code else b'')).hexdigest()
        self.float_domain_proved=float_domain_proved
        if float_domain_proved:self.digest=hashlib.sha256(bytes.fromhex(self.digest)+b'finite-domain-v1').hexdigest()
        self.fixed_matrix_capacity = fixed_matrix_capacity
        if fixed_matrix_capacity is not None:
            proof_key = f'fixed-float-arena-v1:{fixed_matrix_capacity}'.encode()
            self.digest = hashlib.sha256(bytes.fromhex(self.digest) + proof_key).hexdigest()
        self.prefix='rph_'+self.digest[:16]+'_'
        tree=ast.parse(source)
        self.nodes={}
        for node in tree.body:
            if isinstance(node,ast.FunctionDef):
                if node.name in self.nodes:raise UnsupportedBufferKernel('duplicate raw function')
                self.nodes[node.name]=node
        self.functions={};self.active=set();self.floats=FloatOps()

    def analyse(self,name,kinds):
        key=(name,kinds)
        if key in self.active:raise UnsupportedBufferKernel('recursive raw calls need a budget proof')
        if key not in self.functions:
            if name not in self.nodes:raise UnsupportedBufferKernel('missing raw entry')
            self.active.add(key)
            try:self.functions[key]=_Function(self,self.nodes[name],kinds)
            finally:self.active.remove(key)
        return self.functions[key]


class _Emitter:
    def __init__(self,info):
        self.info=info;self.compiler=info.compiler;self.function=info.function
        self.builder=ir.IRBuilder(self.function.append_basic_block('entry'))
        self.locals={name:self.builder.alloca(_type(kind),name=name) for name,kind in info.kinds.items()}
        self.initialized=set(info.params);self.loops=[]
        for name,value in zip(info.params,self.function.args):self.builder.store(value,self.locals[name])
        if info.kinds.get('st')!='st':raise UnsupportedBufferKernel('status buffer parameter required')
        self.failure=self.function.append_basic_block('raw.failure')
        self.statements(info.node.body)
        if not self.builder.block.is_terminated:raise UnsupportedBufferKernel('raw function may fall through')
        self.builder.position_at_end(self.failure)
        status=self.builder.load(self.locals['st'])
        pointer=self.builder.extract_value(status,0);size=self.builder.extract_value(status,1)
        store=self.function.append_basic_block('raw.failed.status');done=self.function.append_basic_block('raw.failed.return')
        self.builder.cbranch(self.builder.icmp_signed('>',size,self.word(0)),store,done)
        self.builder.position_at_end(store)
        # Preserve a helper's more specific arena-growth exit.
        old=self.builder.load(pointer)
        self.builder.store(self.builder.select(self.builder.icmp_unsigned('==',old,ir.Constant(old.type,0)),ir.Constant(old.type,1),old),pointer)
        self.builder.branch(done);self.builder.position_at_end(done)
        self.builder.ret(ir.Constant(_type(info.result),-1))

    def word(self,value):return ir.Constant(_WORD,value)

    def coerce(self,value,kind,source_kind=None):
        target=_type(kind)
        if value.type==target:return value
        if target==_DOUBLE and isinstance(value.type,ir.IntType):
            # CPython integer conversion rounds explicitly. Admit only exact
            # conversions, independent of the caller's hardware rounding mode.
            upper=self.builder.icmp_unsigned('<=',value,self.word(1<<53)) if source_kind=='u' else self.builder.icmp_signed('<=',value,self.word(1<<53))
            lower=ir.Constant(ir.IntType(1),1) if source_kind=='u' else self.builder.icmp_signed('>=',value,self.word(-(1<<53)))
            self.checked(self.builder.and_(lower,upper))
            return (self.builder.uitofp if source_kind=='u' else self.builder.sitofp)(value,target)
        if target==_WORD and isinstance(value.type,ir.IntType):return self.builder.zext(value,target)
        raise UnsupportedBufferKernel('unsupported raw conversion')

    def truth(self,value):
        if isinstance(value.type,ir.IntType):return self.builder.icmp_unsigned('!=',value,ir.Constant(value.type,0))
        raise UnsupportedBufferKernel('integer raw condition required')

    def checked(self,condition):
        good=self.function.append_basic_block('raw.checked')
        self.builder.cbranch(condition,good,self.failure);self.builder.position_at_end(good)

    def at(self,node):
        array=self.expression(node.value);pointer=self.builder.extract_value(array,0)
        index=self.expression(node.slice)
        # The fixed-matrix frontend emits absolute cell and header offsets
        # within the checked extent. Its Python row/column checks still run.
        if self.compiler.fixed_matrix_capacity is not None and self.info.expression(node.value) in ('F', 'I'):
            return self.builder.gep(pointer,[index])
        length=self.builder.extract_value(array,1)
        if self.info.expression(node.slice)!='u':
            index=self.builder.select(self.builder.icmp_signed('<',index,self.word(0)),self.builder.add(index,length),index)
        self.checked(self.builder.icmp_unsigned('<',index,length))
        return self.builder.gep(pointer,[index])

    def binary(self,node,left,right):
        kind=self.info.expression(node);left=self.coerce(left,kind,self.info.expression(node.left));right=self.coerce(right,kind,self.info.expression(node.right))
        if kind=='d':
            code={ast.Add:0,ast.Sub:10,ast.Mult:5,ast.Div:11}[type(node.op)]
            return self.compiler.floats.emit_unboxed_binary(self.builder,code,left,right,self.failure,_domain_proved=self.compiler.float_domain_proved)
        operation={ast.Add:self.builder.add,ast.Sub:self.builder.sub,ast.Mult:self.builder.mul,
                   ast.BitAnd:self.builder.and_,ast.BitOr:self.builder.or_,ast.BitXor:self.builder.xor}[type(node.op)]
        return operation(left,right)

    def expression(self,node):
        if isinstance(node,ast.Constant):return ir.Constant(_type(self.info.expression(node)),int(node.value) if type(node.value) is bool else node.value)
        if isinstance(node,ast.Name):
            if node.id not in self.initialized:raise UnsupportedBufferKernel('possibly unbound raw local '+node.id)
            return self.builder.load(self.locals[node.id])
        if isinstance(node,ast.Subscript):
            value=self.builder.load(self.at(node))
            return self.builder.zext(value,_WORD) if value.type==ir.IntType(8) else value
        if isinstance(node,ast.UnaryOp):
            if isinstance(node.op,ast.USub) and isinstance(node.operand,ast.Constant) and type(node.operand.value) is int and node.operand.value==1<<63:return self.word(-(1<<63))
            value=self.expression(node.operand)
            if isinstance(node.op,ast.UAdd):return value
            if isinstance(node.op,ast.Not):return self.builder.zext(self.builder.not_(self.truth(value)),_WORD)
            if isinstance(node.op,ast.Invert):return self.builder.not_(value)
            return self.builder.fneg(value) if value.type==_DOUBLE else self.builder.neg(value)
        if isinstance(node,ast.BinOp):return self.binary(node,self.expression(node.left),self.expression(node.right))
        if isinstance(node,ast.Compare):
            left=self.expression(node.left);right=self.expression(node.comparators[0])
            kind=_join(self.info.expression(node.left),self.info.expression(node.comparators[0]))
            left=self.coerce(left,kind,self.info.expression(node.left));right=self.coerce(right,kind,self.info.expression(node.comparators[0]))
            operator={ast.Eq:'==',ast.NotEq:'!=',ast.Lt:'<',ast.LtE:'<=',ast.Gt:'>',ast.GtE:'>='}[type(node.ops[0])]
            if kind=='d':
                result=self.compiler.floats.emit_unboxed_compare(self.builder,operator,left,right,self.failure)
            else:
                compare=self.builder.icmp_unsigned if kind=='u' else self.builder.icmp_signed
                result=compare(operator,left,right)
            return self.builder.zext(result,_WORD)
        if isinstance(node,ast.BoolOp):
            end=self.function.append_basic_block('raw.boolean.done');incoming=[]
            for value in node.values[:-1]:
                result=self.expression(value);here=self.builder.block;incoming.append((result,here))
                following=self.function.append_basic_block('raw.boolean.next')
                yes,no=(following,end) if isinstance(node.op,ast.And) else (end,following)
                self.builder.cbranch(self.truth(result),yes,no);self.builder.position_at_end(following)
            result=self.expression(node.values[-1]);incoming.append((result,self.builder.block));self.builder.branch(end)
            self.builder.position_at_end(end);merged=self.builder.phi(_WORD)
            for value,block in incoming:merged.add_incoming(value,block)
            return merged
        if isinstance(node,ast.IfExp):
            yes=self.function.append_basic_block('raw.select.yes');no=self.function.append_basic_block('raw.select.no');done=self.function.append_basic_block('raw.select.done')
            self.builder.cbranch(self.truth(self.expression(node.test)),yes,no);incoming=[]
            for block,expression in [(yes,node.body),(no,node.orelse)]:
                self.builder.position_at_end(block);value=self.coerce(self.expression(expression),self.info.expression(node));incoming.append((value,self.builder.block));self.builder.branch(done)
            self.builder.position_at_end(done);merged=self.builder.phi(_type(self.info.expression(node)))
            for value,block in incoming:merged.add_incoming(value,block)
            return merged
        if isinstance(node,ast.Call):
            arguments=[self.expression(arg) for arg in node.args]
            name=node.func.id if isinstance(node.func,ast.Name) else None
            if name=='len':return self.builder.extract_value(arguments[0],1)
            if name=='float':return self.coerce(arguments[0],'d',self.info.expression(node.args[0]))
            if isinstance(node.func,ast.Attribute):return arguments[0]
            callee=self.info.calls[id(node)]
            return self.builder.call(callee.function,[self.coerce(value,callee.kinds[param]) for value,param in zip(arguments,callee.params)])
        raise UnsupportedBufferKernel('unsupported expression during raw emission')

    def assign(self,target,value):
        if isinstance(target,ast.Name):
            self.builder.store(self.coerce(value,self.info.kinds[target.id]),self.locals[target.id]);self.initialized.add(target.id)
        else:
            pointer=self.at(target);kind=pointer.type.pointee
            value=self.coerce(value,'d' if kind==_DOUBLE else 'i')
            if kind==ir.IntType(8):value=self.builder.trunc(value,kind)
            self.builder.store(value,pointer)

    def statements(self,statements):
        for node in statements:
            if self.builder.block.is_terminated:break
            if isinstance(node,ast.Assign):
                if isinstance(node.targets[0],ast.Tuple):
                    values=[self.expression(value) for value in node.value.elts]
                    for target,value in zip(node.targets[0].elts,values):self.assign(target,value)
                else:self.assign(node.targets[0],self.expression(node.value))
            elif isinstance(node,ast.AugAssign):
                self.assign(node.target,self.binary(ast.BinOp(node.target,node.op,node.value),self.expression(node.target),self.expression(node.value)))
            elif isinstance(node,ast.Return):self.builder.ret(self.coerce(self.expression(node.value),self.info.result))
            elif isinstance(node,ast.If):
                yes=self.function.append_basic_block('raw.if.yes');no=self.function.append_basic_block('raw.if.no');done=self.function.append_basic_block('raw.if.done')
                self.builder.cbranch(self.truth(self.expression(node.test)),yes,no)
                before=set(self.initialized);reaching=[]
                for block,body in [(yes,node.body),(no,node.orelse)]:
                    self.initialized=set(before);self.builder.position_at_end(block);self.statements(body)
                    if not self.builder.block.is_terminated:reaching.append(set(self.initialized));self.builder.branch(done)
                self.initialized=set.intersection(*reaching) if reaching else before
                self.builder.position_at_end(done)
                if not reaching:self.builder.unreachable()
            elif isinstance(node,(ast.While,ast.For)):
                before=set(self.initialized);head=self.function.append_basic_block('raw.loop.head');body=self.function.append_basic_block('raw.loop.body');step=self.function.append_basic_block('raw.loop.step');done=self.function.append_basic_block('raw.loop.done')
                if isinstance(node,ast.For):
                    values=[self.expression(arg) for arg in node.iter.args]
                    start,stop,stride=(self.word(0),values[0],self.word(1)) if len(values)==1 else (values[0],values[1],values[2] if len(values)==3 else self.word(1))
                    self.checked(self.builder.icmp_signed('!=',stride,self.word(0)))
                    counter=self.builder.alloca(_WORD);self.builder.store(start,counter)
                self.builder.branch(head);self.builder.position_at_end(head)
                if isinstance(node,ast.While):condition=self.truth(self.expression(node.test))
                else:
                    current=self.builder.load(counter)
                    condition=self.builder.select(self.builder.icmp_signed('>',stride,self.word(0)),self.builder.icmp_signed('<',current,stop),self.builder.icmp_signed('>',current,stop))
                self.builder.cbranch(condition,body,done);self.builder.position_at_end(body)
                if isinstance(node,ast.For):self.assign(node.target,current)
                self.loops.append((done,step));self.statements(node.body);self.loops.pop()
                if not self.builder.block.is_terminated:self.builder.branch(step)
                self.builder.position_at_end(step)
                if isinstance(node,ast.For):
                    result=self.builder.sadd_with_overflow(self.builder.load(counter),stride)
                    self.checked(self.builder.not_(self.builder.extract_value(result,1)));self.builder.store(self.builder.extract_value(result,0),counter)
                self.builder.branch(head);self.builder.position_at_end(done);self.initialized=before
            elif isinstance(node,(ast.Break,ast.Continue)):
                if not self.loops:raise UnsupportedBufferKernel('loop control outside loop')
                self.builder.branch(self.loops[-1][0 if isinstance(node,ast.Break) else 1])
            elif isinstance(node,ast.Pass):pass
            else:raise UnsupportedBufferKernel('unsupported statement during raw emission')


def lower_buffer_kernel(source,entry,*,_result_schema_code='',_float_domain_proved=False):
    """Lower a trusted generated four-arena entry; never execute/install source.

    Public native signature is int64(F*,Flen,I*,Ilen,top*,toplen,st*,stlen).
    F and I MUST alias the same writable backing with equal lengths; top has at
    least four words and st at least one byte. Data/top/status spans must be
    disjoint (guarded before any body access). A private call scope gives only
    top/status noalias attributes after these guards; F/I retain full aliasing.
    The caller pins all buffers and holds the GIL. Status 0 is success; 1 declines
    and 2 requests arena growth. Partially written private arenas are discarded.
    """
    return _lower_buffer_kernel(source, entry, _result_schema_code, _float_domain_proved)


def _lower_buffer_kernel(source, entry, schema_code, float_domain_proved, *, fixed_matrix_capacity=None):
    # Only the fixed-matrix frontend supplies capacity. That frontend proves
    # each generated F/I offset is in [0, capacity), before calling this emitter.
    if type(source) is not str or type(entry) is not str:raise TypeError('literal source and entry strings required')
    if type(schema_code) is not str or len(schema_code)>32 or (schema_code and (not schema_code.startswith('L') or any(c!='L' for c in schema_code[:-1]) or schema_code[-1] not in 'fib')):
        raise UnsupportedBufferKernel('closed list result schema required')
    if type(float_domain_proved) is not bool:raise TypeError('literal float-domain proof flag required')
    compiler=_Compiler(source,schema_code,float_domain_proved,fixed_matrix_capacity);info=compiler.analyse(entry,('F','I','top','st'))
    if info.result not in ('i','u'):raise UnsupportedBufferKernel('integer handle result required')
    for item in compiler.functions.values():_Emitter(item)
    arguments=[]
    for kind in ('F','I','top','st'):arguments.extend([_ARRAYS[kind].as_pointer(),_WORD])
    symbol=compiler.prefix+'entry'
    wrapper=ir.Function(compiler.module,ir.FunctionType(_WORD,arguments),symbol)
    builder=ir.IRBuilder(wrapper.append_basic_block('entry'));values=[]
    valid=ir.Constant(ir.IntType(1),1)
    for number,kind in enumerate(('F','I','top','st')):
        pointer,length=wrapper.args[2*number:2*number+2]
        valid=builder.and_(valid,builder.icmp_unsigned('!=',pointer,ir.Constant(pointer.type,None)))
        valid=builder.and_(valid,builder.icmp_signed('>=',length,ir.Constant(_WORD,4 if kind=='top' else 1 if kind=='st' else 0)))
    valid=builder.and_(valid,builder.icmp_unsigned('==',builder.bitcast(wrapper.args[0],wrapper.args[2].type),wrapper.args[2]))
    valid=builder.and_(valid,builder.icmp_unsigned('==',wrapper.args[1],wrapper.args[3]))
    # Per-invocation separation, not a global type/lifetime assumption.
    # F/I alias. Top/status must be disjoint from data and each other.
    spans=[]
    for number,width in ((0,8),(2,8),(3,1)):
        base=builder.ptrtoint(wrapper.args[2*number],_WORD)
        length=wrapper.args[2*number+1]
        valid=builder.and_(valid,builder.icmp_unsigned('<=',length,ir.Constant(_WORD,((1<<64)-1)//width)))
        size=builder.shl(length,ir.Constant(_WORD,3)) if width==8 else length
        summed=builder.uadd_with_overflow(base,size)
        valid=builder.and_(valid,builder.not_(builder.extract_value(summed,1)))
        spans.append((base,builder.extract_value(summed,0)))
    for left,right in ((0,1),(0,2),(1,2)):
        a,ae=spans[left];b,be=spans[right]
        valid=builder.and_(valid,builder.or_(builder.icmp_unsigned('<=',ae,b),builder.icmp_unsigned('<=',be,a)))
    ready=wrapper.append_basic_block('buffers.valid');bad=wrapper.append_basic_block('buffers.invalid')
    builder.cbranch(valid,ready,bad);builder.position_at_end(bad);builder.ret(ir.Constant(_WORD,-1));builder.position_at_end(ready)
    if fixed_matrix_capacity is not None:
        # Validate pointer spans, aliasing and status length before writing a
        # growth status. The private fixed-matrix body is dominated by this test.
        enough = builder.icmp_signed('>=', wrapper.args[1], ir.Constant(_WORD, fixed_matrix_capacity))
        ready = wrapper.append_basic_block('matrix.arena.ready')
        grow = wrapper.append_basic_block('matrix.arena.grow')
        builder.cbranch(enough, ready, grow)
        builder.position_at_end(grow)
        builder.store(ir.Constant(ir.IntType(8), 2), wrapper.args[6])
        builder.ret(ir.Constant(_WORD, -1))
        builder.position_at_end(ready)
    scope=ir.Function(compiler.module,wrapper.function_type,symbol+'_checked')
    scope.linkage='internal'
    for index in (0,2,4,6):scope.args[index].attributes.add('nonnull')
    for index in (4,6):scope.args[index].attributes.add('noalias')
    builder.ret(builder.call(scope,list(wrapper.args)))
    builder=ir.IRBuilder(scope.append_basic_block('entry'))
    for number,kind in enumerate(('F','I','top','st')):
        value=ir.Constant(_type(kind),ir.Undefined)
        value=builder.insert_value(value,scope.args[2*number],0);value=builder.insert_value(value,scope.args[2*number+1],1);values.append(value)
    builder.ret(builder.call(info.function,values))
    binding.parse_assembly(str(compiler.module)).verify()
    return BufferKernel(compiler.module,symbol,len(compiler.functions),compiler.digest,schema_code,float_domain_proved=float_domain_proved)


def _check_source_constants(node):
    # Python's code object owns constants folded when the function was defined.
    # Recomputing a literal binary expression in the caller's current FP mode
    # is not equivalent. Until bytecode-position witnesses are carried through
    # this frontend, decline the region rather than recompute such expressions.
    def literal(part):
        if isinstance(part,ast.Constant):return type(part.value) in (bool,int,float,complex)
        if isinstance(part,ast.UnaryOp):return literal(part.operand)
        if isinstance(part,ast.BinOp):return literal(part.left) and literal(part.right)
        return False
    if any(isinstance(part,ast.BinOp) and literal(part) for part in ast.walk(node)):
        raise UnsupportedBufferKernel('constant-folded source arithmetic needs a bytecode constant witness')


def lower_heap_program(program):
    """Seal the generated return representation of a closed zero-argument region.

    This is explicit native program construction, not source-function admission.
    Ordinary source guards, current-PC state and exact GC/lifetime proofs remain
    separate. Build-only heap inference is never imported by the native caller.
    """
    from recompyler import heap
    if type(program) is not heap._Program:raise TypeError('canonical heap program required')
    if program.entry.params or program.global_objects or not heap._buffer_stamp_compatible(program):
        raise UnsupportedBufferKernel('closed zero-argument numeric/list region required')
    _check_source_constants(program.entry.node)
    kind=program.entry.ret;code='';seen=set()
    while type(kind) is heap.ListT:
        cell=heap._find(kind.cell)
        if id(cell) in seen:raise UnsupportedBufferKernel('recursive list result requires a separate representation')
        seen.add(id(cell));code+='L';kind=cell.elem
        if len(code)>=32:raise UnsupportedBufferKernel('list result schema is too deep')
    if not code or type(kind) is not str or kind not in (heap.FLOAT,heap.INT,heap.BOOL):
        raise UnsupportedBufferKernel('closed numeric list result required')
    if code+kind=='LLf':
        from .fixed_lists import lower_fixed_float_matrix
        try:return lower_fixed_float_matrix(program)
        except UnsupportedBufferKernel:pass
    return lower_buffer_kernel(program.source,program.entry.name,_result_schema_code=code+kind)
