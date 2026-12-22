"""Static dependency paths for native sessions. Never initiate an import."""
import sys

from ._instruction_stream import instructions
from ._native_discovery import CodeType, FunctionType, _sources

ModuleType = type(sys)


def _paths(ops):
    """Global loads and ordinary dotted references, including aliases."""
    path = ()
    for _, op, _, name in ops:
        if op == "EXTENDED_ARG":
            continue
        if op == "LOAD_ATTR" and path:
            path += (name,)
        else:
            if path:
                yield path
            path = (name,) if op in ("LOAD_GLOBAL", "LOAD_NAME") else ()
    if path:
        yield path


def binding_plan(root, functions, packages):
    """Plan dependency bindings after imports and application definitions.

    The script performs its real import, with its own importer, path, ordering
    and exceptions. Binding before IMPORT_FROM also covers same-line uses.
    """
    ops = [row for row in instructions(root) if row[1] != "EXTENDED_ARG"]
    bindings = {}
    roots = set()
    for i, (pc, op, _, module) in enumerate(ops):
        if op != "IMPORT_NAME" or not module:
            continue
        top = module.partition(".")[0]
        if top in ("__main__", "recompyler", "__future__"):
            continue
        if packages and not any(module == p or module.startswith(p + ".")
                                or p.startswith(module + ".") for p in packages):
            continue
        roots.add(top)
        j = i + 1
        if ops[i - 1][3] is None:  # import a.b [as x]
            while j < len(ops) and ops[j][1] not in ("STORE_NAME", "STORE_GLOBAL"):
                j += 1
            if j < len(ops):
                source = top if j == i + 1 else module
                bindings[pc + 2] = source, {ops[j][3]: ()}
            continue
        aliases = {}
        while j < len(ops) and ops[j][1] == "IMPORT_FROM":
            j += 1
            if j < len(ops) and ops[j][1] in ("STORE_NAME", "STORE_GLOBAL"):
                aliases[ops[j][3]] = (ops[j - 1][3],)
                j += 1
            else:
                break
        if aliases:
            bindings[pc + 2] = module, aliases

    # Read each referring body once. Preserve aliases across nested functions.
    names = {name for _, aliases in bindings.values() for name in aliases}
    references = {name: set() for name in names}
    attrs = set()
    for code in (root, *functions):
        if names.isdisjoint(code.co_names):
            continue
        rows = ops if code is root else list(instructions(code))
        attrs.update(v for _, op, _, v in rows if op == "LOAD_ATTR")
        for path in _paths(rows):
            if path[0] in references:
                references[path[0]].add(path[1:])
    plan = {}
    for offset, (module, aliases) in bindings.items():
        paths = {prefix + tail for alias, prefix in aliases.items()
                 for tail in references[alias] if prefix or tail}
        if paths:
            plan[offset] = module, paths, attrs
    # Link a simple top-level caller as soon as its real function exists.
    # Decorators, closures and conditional replacements can use CALL instead.
    for i, (pc, op, _, name) in enumerate(ops):
        if i < 2 or op != "STORE_NAME" or ops[i - 1][1] != "MAKE_FUNCTION":
            continue
        body = ops[i - 2][3]
        # Comprehensions and generator expressions may carry the only
        # reference to the imported helper in a nested code object.
        if (type(body) is CodeType and body.co_name == name
                and any(not names.isdisjoint(child.co_names) for child in _sources(body))):
            plan[pc + 2] = body
    return plan, packages or roots


def _resolve(namespace, path, attrs, checked):
    for name in path:
        if type(namespace) is not dict:
            return
        if id(namespace) not in checked:
            # A non-string key can invoke __eq__ on a speculative lookup.
            if any(type(k) is not str for k in namespace):
                return
            checked[id(namespace)] = namespace
        item = namespace.get(name)
        if type(item) is FunctionType:
            yield item
            return
        if type(item) is type:
            # A class reference and matching method loads are hints only.
            # Never construct an instance, resolve descriptors or assume the
            # receiver type. Native entry still requires the actual function.
            members = vars(item)
            for attr in sorted(attrs):
                method = members.get(attr)
                if type(method) is FunctionType:
                    yield method
            return
        if type(item) is not ModuleType:
            return
        namespace = vars(item)


def _references(code, cache):
    """Decode symbolic references only. Never keep a module, code or constant."""
    # LOAD_GLOBAL, LOAD_NAME and LOAD_ATTR depend only on unquickened
    # instruction bytes and the name table. Nested bodies get their own
    # lookup as their constants can change independently of these fields.
    key = code.co_code, code.co_names
    # CodeType.replace accepts tuple subclasses. A speculative lookup must
    # neither invoke their hash/equality hooks nor retain their attributes.
    if type(key[1]) is not tuple:
        cache = None
    if cache is not None:
        previous = cache.get(key)
        if previous is not None:
            return previous
    rows = list(instructions(code))
    paths = tuple(p for p in _paths(rows) if len(p) <= 8)
    fields = frozenset(v for _, op, _, v in rows if op == "LOAD_ATTR")
    if cache is not None:
        if len(cache) >= 64:
            del cache[next(iter(cache))]
        cache[key] = paths, fields
    return paths, fields


def dependencies(module, paths, attrs, selected, references=None):
    """Follow only statically referenced functions. Aliases and cycles share work."""
    if type(sys.modules) is not dict:
        return
    mod = sys.modules.get(module)
    if type(mod) is not ModuleType:
        return
    pending = [(vars(mod), path, attrs) for path in sorted(paths, reverse=True)]
    seen = set()
    checked = {}
    while pending:
        namespace, path, attrs = pending.pop()
        for fn in _resolve(namespace, path, attrs, checked):
            if fn in seen or not selected(fn, dependency=True):
                continue
            if id(fn.__globals__) not in checked and any(type(k) is not str for k in fn.__globals__):
                continue
            checked[id(fn.__globals__)] = fn.__globals__
            seen.add(fn)
            yield fn
            if len(seen) >= 24:
                return
            for code in _sources(fn.__code__):
                if not code.co_names or len(code.co_code) > 8192:
                    continue
                edges, fields = _references(code, references)
                pending.extend((fn.__globals__, p, fields) for p in edges)
