"""Closed declarations for private record programs on the bundled CPython."""
import ast
import sys

from ._native_tree import clone, require, walk


# File-backed imports made by the bundled 3.14 declaration providers.
# The build binds these sources to the ABI. The launcher also checks every
# top-level name for a local competitor on each hit.
PROVIDER_FILES = (
    'dataclasses', 'typing', 'enum', 'types', 'functools', 'copyreg', 'copy',
    '_weakrefset', 'weakref', 'annotationlib', 'ast', '_opcode_metadata',
    'opcode', 'dis', 'linecache', 'token', 'tokenize', 'inspect', 'keyword',
    'operator', 'reprlib', 'collections/__init__', 're/__init__', 're/_casefix',
    're/_compiler', 're/_constants', 're/_parser', 'importlib/__init__',
    'importlib/_bootstrap', 'importlib/_bootstrap_external',
)


_PROVIDERS = {'dataclasses': {'dataclass'}, 'enum': {'Enum'},
              'typing': {'Iterable', 'List', 'Optional', 'Tuple', 'Dict'}}
_RESERVED = {'any', 'bool', 'hash', 'int', 'float', 'range', 'tuple', 'list', 'len',
             'print', 'ord', 'isinstance', 'super', 'math'}


def _annotation(node, names):
    if isinstance(node, ast.Name):
        require(node.id in names)
    elif isinstance(node, ast.Subscript):
        require(isinstance(node.value, ast.Name)
                and node.value.id in names & {'List', 'Iterable', 'Optional'})
        _annotation(node.slice, names)
    else:
        require(isinstance(node, ast.Constant) and node.value is None)


def _initializer(cls, names):
    # No default factories, inheritance, descriptors or class variables.
    # Generated equality and repr must be unobservable in the record domain.
    fields = []
    for stmt in cls.body:
        require(isinstance(stmt, ast.AnnAssign) and stmt.simple and stmt.value is None
                and isinstance(stmt.target, ast.Name))
        _annotation(stmt.annotation, names)
        field = stmt.target.id
        require(field not in fields and not field.startswith('_')
                and field not in names and field not in _RESERVED and field != 'self')
        fields.append(field)
    require(0 < len(fields) <= 32)
    args = ast.arguments(posonlyargs=[], args=[ast.arg(arg=n) for n in ['self', *fields]],
                         kwonlyargs=[], kw_defaults=[], defaults=[])
    body = [ast.Assign(targets=[ast.Attribute(value=ast.Name(id='self', ctx=ast.Load()),
                                              attr=n, ctx=ast.Store())],
                       value=ast.Name(id=n, ctx=ast.Load())) for n in fields]
    for arg, field in zip(args.args[1:], cls.body):
        # Forward reads can precede the first store in a loop. The
        # constructor still proves every store against the inferred kind.
        if isinstance(field.annotation, ast.Name) and field.annotation.id in ('int', 'bool'):
            arg.field_hint = field.annotation.id
    cls.body = [ast.FunctionDef(name='__init__', args=args, body=body, decorator_list=[],
                                type_params=[])]
    cls.decorator_list = []


def normalize(tree):
    require(sys.version_info[:2] == (3, 14) and sys.implementation.name == 'cpython')
    result = clone(tree)
    names = {'int', 'bool', 'float'}
    imported = set()
    enums = {}
    records = set()
    body = []
    prefix = True
    executing = False
    direct = set()
    for i, node in enumerate(result.body):
        if (not i and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and type(node.value.value) is str):
            continue
        if isinstance(node, ast.ImportFrom):
            require(prefix and not node.level and node.module in _PROVIDERS)
            for item in node.names:
                require(item.name in _PROVIDERS[node.module] and not item.asname
                        and item.name not in imported)
                imported.add(item.name)
            continue
        prefix = False
        if isinstance(node, ast.ClassDef):
            require(not executing and not node.keywords and not node.type_params
                    and node.name not in names | imported | _RESERVED
                    and not node.name.startswith('__'))
            if node.bases:
                require(len(node.bases) == 1 and not node.decorator_list
                        and isinstance(node.bases[0], ast.Name) and node.bases[0].id == 'Enum'
                        and 'Enum' in imported)
                members = {}
                for stmt in node.body:
                    require(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                            and isinstance(stmt.targets[0], ast.Name)
                            and isinstance(stmt.value, ast.Constant) and type(stmt.value.value) is int)
                    name = stmt.targets[0].id
                    require(not name.startswith('_') and name != 'mro' and name not in members
                            and stmt.value.value not in members.values())
                    members[name] = stmt.value.value
                require(1 <= len(members) <= 64)
                enums[node.name] = members
                names.add(node.name)
                continue
            if node.decorator_list:
                require('dataclass' in imported and len(node.decorator_list) == 1
                        and isinstance(node.decorator_list[0], ast.Name)
                        and node.decorator_list[0].id == 'dataclass')
                _initializer(node, names | imported)
            require(all(isinstance(s, ast.FunctionDef) for s in node.body))
            direct.update(node.body)
            names.add(node.name)
            records.add(node.name)
        elif isinstance(node, ast.FunctionDef):
            direct.add(node)
        else:
            executing = True
        body.append(node)
    require(records and body)
    result.body = body
    blocked = imported | set(enums) | _RESERVED
    for i, n in enumerate(walk(result)):
        require(i < 8192)
        if isinstance(n, ast.FunctionDef):
            require(n in direct and not n.decorator_list and not n.type_params
                    and n.name not in blocked and (n.name == '__init__' or not n.name.startswith('__')))
            n.returns = None
        elif isinstance(n, ast.arg):
            require(n.arg not in blocked)
            n.annotation = None
        elif isinstance(n, ast.Name):
            if isinstance(n.ctx, ast.Store):
                require(n.id not in blocked)
        elif isinstance(n, ast.AnnAssign):
            require(isinstance(n.target, ast.Attribute) and n.value is not None)
        elif isinstance(n, ast.Attribute):
            require(not n.attr.startswith('__'))
        elif isinstance(n, ast.Subscript):
            require(isinstance(n.ctx, ast.Load))
        elif isinstance(n, (ast.Global, ast.Nonlocal, ast.Import, ast.ImportFrom, ast.Delete,
                            ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Lambda, ast.AsyncFunctionDef)):
            require(False)
    return result, enums
