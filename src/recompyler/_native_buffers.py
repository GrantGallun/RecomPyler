"""Resolve a terminal standard-library buffer observation in a guarded graph."""
import ast
import builtins

from ._native_driver import SHA256_HEX
from ._native_tree import clone, identifier, walk


def normalize(tree):
    """The compiler still checks the exact buffer kind and immediate return."""
    binding = None
    for stmt in tree.body:
        match stmt:
            case ast.Expr(value=ast.Constant(value=str())) if stmt is tree.body[0]:
                continue
            case ast.Import(names=[ast.alias(name="hashlib") as alias]):
                direct = False
            case ast.ImportFrom(module="hashlib", level=0, names=[ast.alias(name="sha256") as alias]):
                direct = True
            case ast.Import() | ast.ImportFrom():
                continue
            case _:
                break
        binding = stmt
        break
    if binding is None:
        return
    name = identifier(alias)
    if name in vars(builtins) or name.startswith("__") or name == "sys":
        return

    # Every other mention, including parameters, stores and other imports,
    # must be absent. No digest object can escape or have its state updated.
    calls, refs = [], []
    for node in walk(tree):
        if node is not alias and identifier(node) == name:
            refs.append(node)
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.ExceptHandler, ast.Match)):
            return
        match node:
            case ast.Call(func=ast.Attribute(attr="hexdigest", value=ast.Call(
                    func=callee, args=[data], keywords=[])), args=[], keywords=[]):
                if not direct:
                    if not isinstance(callee, ast.Attribute) or callee.attr != "sha256":
                        continue
                    callee = callee.value
                if isinstance(callee, ast.Name) and callee.id == name:
                    calls.append((node, callee, data))
    if len(calls) != 1 or refs != [calls[0][1]]:
        return
    call, _, data = calls[0]
    fn = ast.copy_location(ast.Name(id=SHA256_HEX, ctx=ast.Load()), call.func)
    result = ast.copy_location(ast.Call(func=fn, args=[data], keywords=[]), call)
    return clone(tree, replacements={binding: [], call: result})
