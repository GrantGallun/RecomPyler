"""Bounded offline proof of finite float operands and normal divisors.

Intervals use integer dyadics at 2**-80 resolution. Each operation widens by a
full binary64 ulp bound plus one grid unit, covering every rounding mode and
subnormal flushing. No floating-point operation executes during this proof.
The proof is optional; any failure leaves the ordinary checked lane intact.
"""
import ast
from dataclasses import dataclass

_Q=1<<80
_LIMIT=(1<<1000)*_Q  # deliberately far inside binary64's finite boundary


class _Unproved(Exception):pass


@dataclass(frozen=True)
class _Interval:
    low: int
    high: int

    def __post_init__(self):
        if self.low>self.high or max(abs(self.low),abs(self.high))>_LIMIT:raise _Unproved


def _ceil(a,b):return -((-a)//b)


def _floating(value):
    if type(value) is _Interval:return value
    if type(value) is int:
        if abs(value)>1<<53:raise _Unproved
        return _Interval(value*_Q,value*_Q)
    raise _Unproved


def _operation(op,left,right,square=False):
    left=_floating(left);right=_floating(right)
    a,b=left.low,left.high;c,d=right.low,right.high
    if isinstance(op,ast.Add):low,high=a+c,b+d
    elif isinstance(op,ast.Sub):low,high=a-d,b-c
    elif isinstance(op,ast.Mult):
        products=[x*y for x in (a,b) for y in (c,d)]
        low,high=min(products)//_Q,_ceil(max(products),_Q)
        if square:
            low=0 if a<=0<=b else min(a*a,b*b)//_Q
            high=_ceil(max(a*a,b*b),_Q)
    elif isinstance(op,ast.Div):
        # A positive dyadic grid unit is larger than every subnormal. A
        # denominator interval excluding zero therefore proves normality too.
        if c<=0<=d:raise _Unproved
        pairs=[(x*_Q,y) for x in (a,b) for y in (c,d)]
        low=min(x//y for x,y in pairs);high=max(_ceil(x,y) for x,y in pairs)
    else:raise _Unproved
    # Relative error <= 2**-52 for all normal rounding modes. The absolute
    # grid-unit allowance also encloses underflow/FTZ/DAZ differences, since
    # every subnormal and every flushed zero lies within one grid unit.
    magnitude=max(abs(low),abs(high))
    error=_ceil(magnitude,1<<52)+1
    return _Interval(low-error,high+error)


class _Proof:
    def __init__(self,matrix,node):
        self.matrix=matrix;self.env={};self.cells=[[None]*matrix.cols for _ in range(matrix.rows)];self.remaining=1000000
        body=node.body
        if isinstance(body[0],ast.Expr):body=body[1:]
        comp=body[0].value;name=comp.generators[0].target.id
        for i in range(matrix.rows):
            self.env[name]=i
            for j,element in enumerate(comp.elt.elts):self.cells[i][j]=_floating(self.scalar(element))
        del self.env[name]
        self.statements(body[1:-1])

    def tick(self):
        self.remaining-=1
        if self.remaining<0:raise _Unproved

    def scalar(self,node):
        self.tick()
        if isinstance(node,ast.Constant):
            value=node.value
            if type(value) is int:
                if not -(1<<63)<=value<(1<<63):raise _Unproved
                return value
            if type(value) is float:
                try:numerator,denominator=value.as_integer_ratio()
                except (ValueError,OverflowError):raise _Unproved from None
                return _Interval(numerator*_Q//denominator,_ceil(numerator*_Q,denominator))
        if isinstance(node,ast.Name):
            value=self.env.get(node.id)
            if type(value) in (int,_Interval):return value
        if isinstance(node,ast.UnaryOp):
            value=self.scalar(node.operand)
            if isinstance(node.op,ast.UAdd):return value
            if isinstance(node.op,ast.USub):return -value if type(value) is int else _Interval(-value.high,-value.low)
        if isinstance(node,ast.BinOp):
            left=self.scalar(node.left);right=self.scalar(node.right)
            if type(left) is int and type(right) is int and not isinstance(node.op,ast.Div):
                if isinstance(node.op,ast.Add):value=left+right
                elif isinstance(node.op,ast.Sub):value=left-right
                elif isinstance(node.op,ast.Mult):value=left*right
                else:raise _Unproved
                if not -(1<<63)<=value<(1<<63):raise _Unproved
                return value
            square=isinstance(node.op,ast.Mult) and ast.dump(node.left)==ast.dump(node.right)
            return _operation(node.op,left,right,square)
        if isinstance(node,ast.Subscript):
            row,column=self.cell(node);return self.cells[row][column]
        raise _Unproved

    def index(self,node,size):
        value=self.scalar(node)
        if type(value) is not int:raise _Unproved
        if value<0:value+=size
        if not 0<=value<size:raise _Unproved
        return value

    def cell(self,node):
        if isinstance(node.value,ast.Name):
            value=self.env.get(node.value.id)
            if type(value) is not tuple or len(value)!=2 or value[0]!='row':raise _Unproved
            row=value[1]
        elif isinstance(node.value,ast.Subscript):row=self.index(node.value.slice,self.matrix.rows)
        else:raise _Unproved
        return row,self.index(node.slice,self.matrix.cols)

    def rows(self,node):
        size=self.matrix.rows
        if isinstance(node,ast.Name):return range(size)
        if isinstance(node,ast.Subscript) and isinstance(node.slice,ast.Slice):
            bounds=[self.scalar(value) if value is not None else None for value in (node.slice.lower,node.slice.upper)]
            if any(value is not None and type(value) is not int for value in bounds):raise _Unproved
            start,stop,step=slice(*bounds).indices(size)
            return range(start,stop,step)
        raise _Unproved

    def statements(self,body):
        for node in body:
            self.tick()
            if isinstance(node,ast.Assign):
                value=self.scalar(node.value);target=node.targets[0]
                if isinstance(target,ast.Name):self.env[target.id]=value
                elif isinstance(target,ast.Subscript):
                    row,column=self.cell(target);self.cells[row][column]=_floating(value)
                else:raise _Unproved
            elif isinstance(node,ast.AugAssign):
                row,column=self.cell(node.target);old=self.cells[row][column]
                self.cells[row][column]=_operation(node.op,old,self.scalar(node.value))
            elif isinstance(node,ast.For):
                if self.matrix.call(node.iter,'range'):
                    values=[self.scalar(arg) for arg in node.iter.args]
                    if any(type(value) is not int for value in values):raise _Unproved
                    iterable=range(*values)
                    if len(iterable)>self.remaining:raise _Unproved
                    for value in iterable:
                        self.env[node.target.id]=value;self.statements(node.body)
                elif self.matrix.call(node.iter,'enumerate'):
                    index,row=node.target.elts
                    for value in self.rows(node.iter.args[0]):
                        self.env[index.id]=value;self.env[row.id]=('row',value);self.statements(node.body)
                else:
                    for value in self.rows(node.iter):
                        self.env[node.target.id]=('row',value);self.statements(node.body)
            else:raise _Unproved


def prove_float_domain(matrix,node):
    """Return True only after the entire already-validated matrix body is proved."""
    try:_Proof(matrix,node)
    except (_Unproved,OverflowError):return False
    return True
