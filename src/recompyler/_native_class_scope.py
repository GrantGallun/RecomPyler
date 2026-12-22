"""Elide a closed local class namespace with no instances or escaping names."""
import ast
import builtins

from ._native_tree import assigned_name, clone, identifier, numeric_expression, plain, symbols, walk


_TYPES = {"int", "bool", "float", "bytes", "str", "list", "dict", "tuple", "set", "object"}


def analyze(tree, *, future=False):
    body = tree.body
    if future:
        match body:
            case [ast.ImportFrom(module="__future__", level=0,
                    names=[ast.alias(name="annotations", asname=None)]), *body]:
                pass
            case _:
                return
    classes = [n for n in walk(tree) if isinstance(n, ast.ClassDef)]
    if len(classes) != 1:
        return
    cls, = classes
    if (cls.bases or cls.keywords or cls.type_params or cls.decorator_list
            or cls.name.startswith("__") or cls.name in vars(builtins)):
        return
    owner = next((f for f in body if isinstance(f, ast.FunctionDef) and f.body[0] is cls), None)
    if not owner or not plain(owner) or owner.decorator_list:
        return
    # An annotation lookup may fall through the class dict to a builtin.
    # Require an unshadowed name in every scope, including the caller.
    for n in walk(tree):
        if (isinstance(n, (ast.Import, ast.Lambda, ast.Global, ast.Nonlocal, ast.NamedExpr,
                           ast.AsyncFunctionDef, ast.Match, ast.ExceptHandler, ast.TypeAlias))
                or isinstance(n, ast.ImportFrom) and (not future or n is not tree.body[0])
                or isinstance(n, ast.FunctionDef) and n not in body):
            return
        if (n is not cls and identifier(n) in _TYPES | {"len", cls.name}
                and not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load))):
            return

    fresh = symbols(tree, "_rp_field")
    params = {a.arg for a in owner.args.posonlyargs + owner.args.args}
    fields, annotations, setup = {}, {}, []
    declared = set()
    for stmt in cls.body:
        key = assigned_name(stmt)
        if isinstance(stmt, ast.AnnAssign) and stmt.simple and isinstance(stmt.target, ast.Name):
            key = stmt.target.id
            if not isinstance(stmt.annotation, ast.Name) or stmt.annotation.id not in _TYPES:
                return
            annotations[key] = stmt.annotation.id
        if not key or key.startswith("__") or key in params or key in declared:
            return
        declared.add(key)
        if stmt.value is None:
            continue
        # Class bodies consult earlier attributes before closed parameters.
        # Keep declaration order, even for an attribute used only once.
        if not numeric_expression(stmt.value, params | fields.keys()):
            return
        rename = {n: ast.Name(id=fields[n.id], ctx=ast.Load()) for n in walk(stmt.value)
                  if isinstance(n, ast.Name) and n.id in fields}
        fields[key] = next(fresh)
        setup.append(ast.Assign(targets=[ast.Name(id=fields[key], ctx=ast.Store())],
                                value=clone(stmt.value, replacements=rename)))
    if future and not annotations:
        return
    edits = {cls: setup}
    accepted = set()
    for stmt in owner.body[1:]:
        for node in walk(stmt):
            match node:
                case ast.Attribute(value=ast.Name(id=name) as ref, attr=attr, ctx=ast.Load()) if (
                        name == cls.name and attr in fields):
                    edits[node] = ast.Name(id=fields[attr], ctx=ast.Load())
                case ast.Call(func=ast.Name(id="len"), keywords=[], args=[ast.Attribute(
                        value=ast.Name(id=name) as ref, attr="__annotations__")]) if (
                        name == cls.name and annotations):
                    edits[node] = ast.Constant(value=len(annotations))
                case ast.Compare(left=ast.Subscript(value=ast.Attribute(value=ast.Name(id=name) as ref,
                        attr="__annotations__"), slice=ast.Constant(value=str() as key)),
                        ops=[ast.Is()], comparators=[ast.Name(id=typ)]) if (
                        not future and name == cls.name and key in annotations and typ in _TYPES):
                    edits[node] = ast.Constant(value=annotations[key] == typ)
                case _:
                    continue
            accepted.add(ref)
    if not accepted or any(isinstance(n, ast.Name) and n.id == cls.name and n not in accepted
                           for n in walk(tree)):
        return
    return edits


def normalize(tree, *, future=False):
    if edits := analyze(tree, future=future):
        body = tree.body[1:] if future else tree.body
        return ast.fix_missing_locations(clone(ast.Module(body=body, type_ignores=[]), replacements=edits))
