"""Offline fixed float-matrix representation for closed, nonescaping regions.

The grammar is deliberately structural. Outer rows cannot be replaced/resized;
row references exist only as loop bindings or immediate matrix subscriptions.
That proves a sliced row iteration observes the same frozen pointer sequence.
This backend constructs explicit raw programs, never admits Python functions.
"""
import ast
from dataclasses import dataclass,replace
from .heap_buffers import UnsupportedBufferKernel,_lower_buffer_kernel,_check_source_constants


@dataclass(frozen=True)
class _Scalar:
    code: str
    kind: str
    low: int = 0
    high: int = 0


class _Matrix:
    def __init__(self,node):
        self.lines=[];self.indent=1;self.serial=0;self.env={}
        body=node.body
        if body and isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and type(body[0].value.value) is str:body=body[1:]
        if len(body)<2 or not isinstance(body[0],ast.Assign) or len(body[0].targets)!=1 or not isinstance(body[0].targets[0],ast.Name):self.reject()
        first=body[0];comp=first.value
        if not isinstance(comp,ast.ListComp) or len(comp.generators)!=1 or not isinstance(comp.elt,ast.List):self.reject()
        gen=comp.generators[0]
        if gen.ifs or gen.is_async or not isinstance(gen.target,ast.Name):self.reject()
        call=gen.iter
        if not self.call(call,'range') or len(call.args)!=1 or not isinstance(call.args[0],ast.Constant) or type(call.args[0].value) is not int:self.reject()
        self.rows=call.args[0].value;self.cols=len(comp.elt.elts)
        if not 1<=self.rows<=4096 or not 1<=self.cols<=64:self.reject()
        self.root=first.targets[0].id
        if not isinstance(body[-1],ast.Return) or not isinstance(body[-1].value,ast.Name) or body[-1].value.id!=self.root:self.reject()
        self.total=3+self.rows+self.rows*(3+self.cols)
        # Every cell access uses this same compile-time layout. No header loads
        # or temporary heap lists are needed while the region is running.
        index=self.fresh();self.bind_integer(gen.target.id,index,0,self.rows-1)
        self.emit(f'for {index} in range({self.rows}):');self.indent+=1
        for col,element in enumerate(comp.elt.elts):
            value=self.scalar(element)
            if value.kind!='d':self.reject()
            self.emit(f'F[{self.offset(index,str(col))}] = {value.code}')
        self.indent-=1
        # A comprehension variable does not escape its Python scope.
        del self.env[gen.target.id]
        self.statements(body[1:-1])
        # All I writes are header stores at fixed offsets or from this bounded
        # row counter. They share the same arena capacity as the F cells.
        self.emit(f'I[0] = {self.rows}');self.emit(f'I[1] = {self.rows}');self.emit('I[2] = 3')
        index=self.fresh();header=self.fresh()
        self.emit(f'for {index} in range({self.rows}):');self.indent+=1
        self.emit(f'{header} = {3+self.rows} + {index} * {3+self.cols}')
        self.emit(f'I[3 + {index}] = {header}')
        self.emit(f'I[{header}] = {self.cols}');self.emit(f'I[{header} + 1] = {self.cols}');self.emit(f'I[{header} + 2] = {header} + 3')
        self.indent-=1;self.emit(f'top[0] = {self.total}');self.emit('return 0')

    @staticmethod
    def reject():raise UnsupportedBufferKernel('fixed float matrix proof unavailable')
    @staticmethod
    def call(node,name):return isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id==name and not node.keywords
    def fresh(self):self.serial+=1;return 'm'+str(self.serial)
    def emit(self,line):self.lines.append('    '*self.indent+line)
    def offset(self,row,col):
        # Initialization uses bounded induction variables. Later row and column
        # indices are normalized and checked, or are bounded row-loop counters.
        # Thus every generated F offset lies inside the checked arena extent.
        return f'({3+self.rows+3} + ({row}) * {3+self.cols} + ({col}))'
    def bind_integer(self,name,code,low,high):
        if name==self.root:self.reject()
        old=self.env.get(name)
        if old is not None and old.kind!='i':self.reject()
        self.env[name]=_Scalar(code,'i',low,high)
    def integer(self,code,low,high):
        if low<-(1<<63) or high>=(1<<63):self.reject()
        return _Scalar(code,'i',low,high)

    def scalar(self,node):
        if isinstance(node,ast.Constant) and type(node.value) in (int,float):
            return _Scalar(repr(node.value),'d') if type(node.value) is float else self.integer(repr(node.value),node.value,node.value)
        if isinstance(node,ast.Name):
            value=self.env.get(node.id)
            if value is None or value.kind=='row':self.reject()
            return value
        if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.USub,ast.UAdd)):
            value=self.scalar(node.operand);sign='-' if isinstance(node.op,ast.USub) else '+'
            if value.kind=='d':return _Scalar(f'({sign}{value.code})','d')
            low,high=(-value.high,-value.low) if sign=='-' else (value.low,value.high)
            return self.integer(f'({sign}{value.code})',low,high)
        if isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
            left=self.scalar(node.left);right=self.scalar(node.right)
            op={ast.Add:'+',ast.Sub:'-',ast.Mult:'*',ast.Div:'/'}[type(node.op)]
            if left.kind=='d' or right.kind=='d' or op=='/':
                a=left.code if left.kind=='d' else f'float({left.code})'
                b=right.code if right.kind=='d' else f'float({right.code})'
                return _Scalar(f'({a} {op} {b})','d')
            if op=='+':lo,hi=left.low+right.low,left.high+right.high
            elif op=='-':lo,hi=left.low-right.high,left.high-right.low
            else:
                products=[a*b for a in (left.low,left.high) for b in (right.low,right.high)];lo,hi=min(products),max(products)
            return self.integer(f'({left.code} {op} {right.code})',lo,hi)
        if isinstance(node,ast.Subscript):return _Scalar(f'F[{self.cell(node)}]','d')
        self.reject()

    def index(self,node,size):
        value=self.scalar(node)
        if value.kind!='i':self.reject()
        index=self.fresh();self.emit(f'{index} = {value.code}')
        self.emit(f'if {index} < 0:');self.indent+=1;self.emit(f'{index} += {size}');self.indent-=1
        self.emit(f'if {index} < 0 or {index} >= {size}:');self.indent+=1
        self.emit('st[0] = 1');self.emit('return -1');self.indent-=1
        return index

    def cell(self,node):
        if isinstance(node.value,ast.Name) and node.value.id in self.env and self.env[node.value.id].kind=='row':row=self.env[node.value.id].code
        elif isinstance(node.value,ast.Subscript) and isinstance(node.value.value,ast.Name) and node.value.value.id==self.root:
            row=self.index(node.value.slice,self.rows)
        else:self.reject()
        return self.offset(row,self.index(node.slice,self.cols))

    def slice_bound(self,node,default):
        if node is None:return str(default)
        value=self.scalar(node)
        if value.kind!='i':self.reject()
        name=self.fresh();self.emit(f'{name} = {value.code}')
        self.emit(f'if {name} < 0:');self.indent+=1;self.emit(f'{name} += {self.rows}');self.indent-=1
        self.emit(f'{name} = 0 if {name} < 0 else ({self.rows} if {name} > {self.rows} else {name})')
        return name

    def row_range(self,node):
        if isinstance(node,ast.Name) and node.id==self.root:return '0',str(self.rows)
        if isinstance(node,ast.Subscript) and isinstance(node.value,ast.Name) and node.value.id==self.root and isinstance(node.slice,ast.Slice):
            slice=node.slice
            if slice.step is not None and not (isinstance(slice.step,ast.Constant) and type(slice.step.value) is int and slice.step.value==1):self.reject()
            return self.slice_bound(slice.lower,0),self.slice_bound(slice.upper,self.rows)
        self.reject()

    def statements(self,body):
        for node in body:
            if isinstance(node,ast.Assign) and len(node.targets)==1:
                target=node.targets[0]
                # Evaluate RHS before the target, exactly as ordinary assignment.
                value=self.scalar(node.value);temp=self.fresh();self.emit(f'{temp} = {value.code}')
                if isinstance(target,ast.Name):
                    if target.id==self.root or self.env.get(target.id,_Scalar('','')).kind=='row':self.reject()
                    old=self.env.get(target.id)
                    if old is not None and old.kind!=value.kind:self.reject()
                    name='v_'+target.id
                    self.emit(f'{name} = {temp}');self.env[target.id]=replace(value,code=name)
                elif isinstance(target,ast.Subscript):
                    if value.kind!='d':self.reject()
                    self.emit(f'F[{self.cell(target)}] = {temp}')
                else:self.reject()
            elif isinstance(node,ast.AugAssign) and isinstance(node.target,ast.Subscript) and isinstance(node.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
                # The target and its old value precede the RHS for augmented assignment.
                cell=self.cell(node.target);old=self.fresh();self.emit(f'{old} = F[{cell}]')
                value=self.scalar(node.value);op={ast.Add:'+',ast.Sub:'-',ast.Mult:'*',ast.Div:'/'}[type(node.op)]
                rhs=value.code if value.kind=='d' else f'float({value.code})'
                self.emit(f'F[{cell}] = ({old} {op} {rhs})')
            elif isinstance(node,ast.For) and not node.orelse:
                counter=self.fresh();saved=dict(self.env)
                if self.call(node.iter,'range') and 1<=len(node.iter.args)<=2 and isinstance(node.target,ast.Name):
                    values=[self.scalar(arg) for arg in node.iter.args]
                    if any(v.kind!='i' for v in values):self.reject()
                    start,stop=(_Scalar('0','i',0,0),values[0]) if len(values)==1 else values
                    # Bounds carry through body arithmetic. Loop-carried scalar
                    # assignments need a fixed-point proof, so reject them below.
                    self.bind_integer(node.target.id,counter,min(start.low,stop.low),max(start.high,stop.high))
                    low,high=start.code,stop.code
                    bindings=[]
                else:
                    iterable=node.iter;bindings=[]
                    if self.call(iterable,'enumerate') and len(iterable.args)==1:
                        iterable=iterable.args[0]
                        if not isinstance(iterable,ast.Name) or iterable.id!=self.root or not isinstance(node.target,ast.Tuple) or len(node.target.elts)!=2 or any(not isinstance(e,ast.Name) for e in node.target.elts):self.reject()
                        index,row=node.target.elts
                        if index.id==row.id:self.reject()
                        self.bind_integer(index.id,counter,0,self.rows-1);rowname=row.id
                    elif isinstance(node.target,ast.Name):rowname=node.target.id
                    else:self.reject()
                    low,high=self.row_range(iterable)
                    if rowname==self.root or self.env.get(rowname,_Scalar('','row')).kind!='row':self.reject()
                    rowcode='v_'+rowname;self.env[rowname]=_Scalar(rowcode,'row');bindings=[f'{rowcode} = {counter}']
                # Loop bindings get dedicated copies: rebinding an index in the
                # body must not change the range iterator's hidden counter.
                if self.env.get(getattr(node.target,'id',''),_Scalar('','')).kind=='i':
                    target=node.target.id;code='v_'+target;value=self.env[target];self.env[target]=replace(value,code=code);bindings.append(f'{code} = {counter}')
                elif isinstance(node.target,ast.Tuple):
                    target=node.target.elts[0].id;value=self.env[target];code='v_'+target;self.env[target]=replace(value,code=code);bindings.append(f'{code} = {counter}')
                self.emit(f'for {counter} in range({low}, {high}):');self.indent+=1
                for binding in bindings:self.emit(binding)
                self.statements(node.body);self.indent-=1
                # No scalar reductions with widening integer bounds are proved.
                for name,value in saved.items():
                    if value.kind=='i' and self.env.get(name)!=value and name not in {getattr(node.target,'id',None)}:self.reject()
                    current=self.env.get(name)
                    if value.kind=='i' and current is not None and current.kind=='i':
                        self.env[name]=replace(current,low=min(value.low,current.low),high=max(value.high,current.high))
            else:self.reject()


def lower_fixed_float_matrix(program):
    _check_source_constants(program.entry.node)
    matrix=_Matrix(program.entry.node)
    source='def run(F, I, top, st):\n'+'\n'.join(matrix.lines)+'\n'
    from .fixed_float_domain import prove_float_domain
    proved=prove_float_domain(matrix,program.entry.node)
    kernel = _lower_buffer_kernel(source, 'run', 'LLf', proved, fixed_matrix_capacity=matrix.total)
    return replace(kernel, representation='fixed-float-matrix-v1')
