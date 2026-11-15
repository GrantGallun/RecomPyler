"""Compiled control flow for live, heterogeneous CPython data structures.

All operands use the canonical managed reference ABI. Operations may call Python,
but an entered body never replays, including after a partial store or exception.
"""
import ast
import functools
import operator

from ._call_bridge import _Compiler, CallRegion, UnsupportedCall


@functools.lru_cache(maxsize=64)
def _unpacker(count):
    # CPython performs exactly count+1 iterator advances, and checks the arity
    # before storing the outer targets. Nested patterns are unpacked later.
    names = ['a' + str(index) for index in range(count)]
    target = '(' + ','.join(names) + (',' if count == 1 else '') + ')'
    scope = {}
    exec('def unpack(value):\n    ' + target + ' = value\n    return ' + target, scope)
    return scope['unpack']


class _StructureCompiler(_Compiler):
    def assign(self, target, value):
        if isinstance(target, ast.Name):
            return super().assign(target, value)
        if isinstance(target, ast.Attribute):
            owner = self.expression(target.value)
            self.runtime_call(self.pooled(setattr), [owner, self.constant(target.attr), value], counted=True)
            return
        if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            owner = self.expression(target.value)
            index = self.expression(target.slice)
            self.runtime_call(self.pooled(operator.setitem), [owner, index, value], counted=True)
            return
        if isinstance(target, (ast.Tuple, ast.List)) and not any(isinstance(item, ast.Starred) for item in target.elts):
            unpacked = self.runtime_call(self.pooled(_unpacker(len(target.elts))), [value])
            for index, item in enumerate(target.elts):
                part = self.operation('_getitem_object', unpacked, self.pooled(index))
                self.assign(item, part)
            return
        raise UnsupportedCall('structure assignment: ' + type(target).__name__)

    def condition(self, node):
        return self.operation('_truth_object', self.expression(node))

    def expression(self, node):
        if isinstance(node, ast.Compare):
            operations = {ast.Is: operator.is_, ast.IsNot: operator.is_not,
                          ast.Eq: operator.eq, ast.NotEq: operator.ne,
                          ast.Lt: operator.lt, ast.LtE: operator.le,
                          ast.Gt: operator.gt, ast.GtE: operator.ge,
                          ast.In: operator.contains, ast.NotIn: operator.contains}
            left = self.expression(node.left)
            result = self.fresh()
            for index, (op, right_node) in enumerate(zip(node.ops, node.comparators)):
                if index:
                    self.line('if ' + self.operation('_truth_object', result) + ':')
                    self.indent += 1
                right = self.expression(right_node)
                fn = operations.get(type(op))
                if fn is None:raise UnsupportedCall('structure comparison')
                args = [right, left] if isinstance(op, (ast.In, ast.NotIn)) else [left, right]
                compared = self.runtime_call(self.pooled(fn), args)
                if isinstance(op, ast.NotIn):
                    compared = self.runtime_call(self.pooled(operator.not_), [compared])
                self.line(result + ' = ' + compared)
                left = right
            self.indent -= max(0, len(node.ops) - 1)
            return result
        if isinstance(node, ast.BoolOp):
            result = self.fresh()
            self.line(result + ' = ' + self.expression(node.values[0]))
            for value in node.values[1:]:
                truth = self.operation('_truth_object', result)
                self.line('if ' + ('not ' if isinstance(node.op, ast.Or) else '') + truth + ':')
                self.indent += 1
                following = self.expression(value)
                self.line(result + ' = ' + following)
                self.indent -= 1
            return result
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return self.runtime_call(self.pooled(operator.not_), [self.expression(node.operand)])
        return super().expression(node)

    def statements(self, body):
        for statement in body:
            if isinstance(statement, ast.While) and not statement.orelse:
                self.line('while True:')
                self.indent += 1
                condition = self.condition(statement.test)
                self.line('if not ' + condition + ': break')
                self.statements(statement.body)
                self.indent -= 1
            elif isinstance(statement, ast.If):
                self.line('if ' + self.condition(statement.test) + ':')
                self.indent += 1
                self.statements(statement.body)
                self.indent -= 1
                if statement.orelse:
                    self.line('else:')
                    self.indent += 1
                    self.statements(statement.orelse)
                    self.indent -= 1
            elif isinstance(statement, ast.Break):self.line('break')
            elif isinstance(statement, ast.Continue):self.line('continue')
            else:super().statements([statement])



class StructureRegion(CallRegion):
    compiler_type = _StructureCompiler


def lift_structures(fn):
    return StructureRegion(fn)
