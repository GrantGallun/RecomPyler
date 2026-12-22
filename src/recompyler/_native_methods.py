"""Erase an unobservable method lookup in a closed script before lowering.

Only declarations with no class-level effects qualify. Every use of a class,
constructed instance or bound method has to disappear. The ordinary entry
compiler still validates all operations in the resulting functions.
"""
import ast
import builtins

from ._native_tree import assigned_name, clone, plain, positional_call, symbols, walk


def _plain_method(fn):
    if (not isinstance(fn, ast.FunctionDef) or not plain(fn)
            or fn.name.startswith("__") or fn.name == "staticmethod"):
        return False
    match fn.decorator_list:
        case [ast.Name(id="staticmethod")]:
            receiver = None
        case [] if params := fn.args.posonlyargs or fn.args.args:
            receiver = params[0].arg
        case _:
            return False
    # Neither the original receiver nor a class-specific name may be used.
    for node in walk(fn):
        if isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in ("super", receiver)):
            return False
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return False
        if isinstance(node, ast.arg) and node.arg.startswith("__"):
            return False
    return True


def _lookup(node, classes, instances):
    """Return (generated name, signature) only for a known receiver."""
    match node:
        case ast.Attribute(value=ast.Call(func=ast.Name(id=cls), args=[], keywords=[]), attr=attr):
            direct = False
        case ast.Attribute(value=ast.Name(id=name), attr=attr):
            cls = instances.get(name, name)
            direct = name in classes
        case _:
            return None
    item = classes.get(cls, {}).get(attr)
    if item and (item[2] or not direct):
        return item[:2]


def normalize(tree):
    """Return a rewritten copy or None. The caller compiles both trees."""
    candidates = [stmt for stmt in tree.body if isinstance(stmt, ast.ClassDef)]
    if not candidates:
        return None
    # Leave data classes to the closed-record path before copying the AST.
    declarations = set(tree.body)
    for cls in candidates:
        start = int(ast.get_docstring(cls, clean=False) is not None)
        methods = cls.body[start:]
        if (cls.bases or cls.keywords or cls.decorator_list or cls.type_params
                or not methods or not all(map(_plain_method, methods))):
            return None
        declarations.update(methods)
    for node in walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node not in declarations:
            return None
        if isinstance(node, (ast.Lambda, ast.AsyncFunctionDef, ast.Global, ast.Nonlocal,
                             ast.NamedExpr, ast.Match, ast.ExceptHandler, ast.TypeAlias)):
            return None

    names = symbols(tree, "_rp_method_")
    tree = clone(tree)
    classes, instances, aliases = {}, {}, {}
    used = set(vars(builtins)) | {"sys", "math", "array"}
    body, setup = [], []
    has_sys = False
    for index, stmt in enumerate(tree.body):
        if not index and ast.get_docstring(tree, clean=False) is not None:
            body.append(stmt)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            # The ordinary planner admits only closed, unaliased imports.
            if setup or any(item.asname or item.name in classes.keys() | aliases.keys() | instances.keys()
                            for item in stmt.names):
                return None
            has_sys |= isinstance(stmt, ast.Import) and any(item.name == "sys" for item in stmt.names)
            used.update(item.name for item in stmt.names)
            body.append(stmt)
        elif isinstance(stmt, ast.FunctionDef):
            if stmt.name in used or stmt.decorator_list or not plain(stmt):
                return None
            used.add(stmt.name)
            body.append(stmt)
        elif isinstance(stmt, ast.ClassDef):
            if stmt.name in used or stmt.name.startswith("__"):
                return None
            used.add(stmt.name)
            methods = classes[stmt.name] = {}
            start = int(ast.get_docstring(stmt, clean=False) is not None)
            for fn in stmt.body[start:]:
                if fn.name in methods:
                    return None
                symbol = next(names)
                static = bool(fn.decorator_list)
                if not static:
                    (fn.args.posonlyargs or fn.args.args).pop(0)
                methods[fn.name] = symbol, fn.args, static
                fn.name = symbol
                fn.decorator_list = []
                body.append(fn)
        elif not classes and isinstance(stmt, (ast.Assign, ast.AugAssign)):
            setup.append(stmt)
        elif name := assigned_name(stmt):
            value = stmt.value
            if name in used or name.startswith("__"):
                return None
            if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                    and value.func.id in classes and not value.args and not value.keywords):
                instances[name] = value.func.id
            elif method := _lookup(value, classes, instances):
                aliases[name] = method
            else:
                break
            used.add(name)
        else:
            break
    else:
        return None
    # Constructors and aliases must precede any potential user call.
    # Earlier private initialization may not observe any declaration.
    rest = tree.body[index:]
    if not classes or any(isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.ImportFrom, ast.Import))
                          for stmt in rest for n in walk(stmt)):
        return None
    if setup:
        from ._native_order import independent_setup
        if not independent_setup(setup, used, has_sys):
            return None
    tree.body = body + setup + rest
    protected = classes.keys() | aliases.keys() | instances.keys()

    # Rewrite the call before walking its children. Any surviving name
    # is a shadowing binding, an escape or an unproven lookup.
    for node in walk(tree):
        if isinstance(node, ast.Call):
            target = (aliases.get(node.func.id) if isinstance(node.func, ast.Name)
                      else _lookup(node.func, classes, instances))
            if target and positional_call(node, target[1]):
                node.func = ast.copy_location(ast.Name(id=target[0], ctx=ast.Load()), node.func)
        if ((isinstance(node, ast.Name) and node.id in protected)
                or (isinstance(node, ast.arg) and node.arg in protected)):
            return None
    return tree
