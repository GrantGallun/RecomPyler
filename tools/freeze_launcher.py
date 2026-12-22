"""Generate the portable launcher's bytecode table with its own interpreter."""
import _imp
import ast
import marshal
from pathlib import Path
import sys


PACKAGES = {"encodings", "recompyler"}
PLANNER_AST = "recompyler._planner_ast"

# Embed the shared session front end and its lazy compiler imports. Importing
# a particular optimizer still pays only for the modules it actually needs.
MODULES = (
    "recompyler", "recompyler.__main__", "recompyler._session", "recompyler._source_guard",
    "recompyler._session_policy", "recompyler._session_imports", "recompyler._session_native",
    "recompyler._run_training", "recompyler._run_feedback",
    "recompyler._native_discovery", "recompyler._instruction_stream",
    "recompyler._stencil_cache", "recompyler._library_plan", "recompyler._script_cache",
    "recompyler._stencil_ops", "recompyler._stencil_ranges", "recompyler._stencil_products",
    "recompyler._stencil_liveness", "recompyler._stencil_frames",
    "recompyler._scalar_region", "recompyler._stateful", "recompyler._numeric_leaf",
    "recompyler._stencil_analysis", "recompyler._stencil_compile", "recompyler._stencil_graph",
    "recompyler._element_graph", "recompyler._storage",
    "recompyler._stencil_batch", "recompyler._stencil_dependencies",
    "recompyler._stencil_interchange", "recompyler._stencil_ir",
    "_recompyler_adapter", "_recompyler_run",
    "encodings", "encodings.aliases", "encodings.utf_8", "encodings.utf_8_sig",
    "encodings._win_cp_codecs", "encodings.cp1252",
)


def numpy_pack(lib):
    """Compile the bundled Python dependencies of NumPy with the target interpreter."""
    site = lib / "site-packages"
    if not (site / "numpy" / "__init__.py").is_file():
        return
    sys.path.insert(0, str(site))
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        import numpy
    finally:
        sys.path.pop(0)
        sys.dont_write_bytecode = previous
    if Path(numpy.__file__).parent != site / "numpy":
        raise RuntimeError("unexpected NumPy origin during launcher build")
    entries = {}
    for name, module in sorted(sys.modules.copy().items()):
        if not name or not all(part.isidentifier() for part in name.split(".")):
            continue
        package = name == "numpy" or name.startswith("numpy.")
        rel = Path(*name.split("."))
        rel = rel / "__init__.py" if hasattr(module, "__path__") else rel.with_suffix(".py")
        origin = (site if package else Path(sys._stdlib_dir)) / rel
        path = (site if package else lib) / rel
        if str(origin) != getattr(module, "__file__", None) or not path.is_file():
            continue
        raw = path.read_bytes()
        code = compile(raw, name, "exec", dont_inherit=True, optimize=0)
        entries[name] = (_imp.source_hash(_imp.pyc_magic_number_token, raw), marshal.dumps(code))
    # Keep the large constants out of the normal startup path.
    return compile(f"entries = {entries!r}", "<frozen _recompyler_numpy_pack>",
                   "exec", dont_inherit=True, optimize=0)


def opcode_table():
    """Snapshot only the decoder's inputs from the actual bundled interpreter."""
    import builtins
    import opcode

    fields = ("opname", "cmp_op", "opmap", "_inline_cache_entries",
              "hasarg", "hasname", "haslocal", "hasfree", "hasjump", "hasexc")
    lines = [f"{name} = {getattr(opcode, name)!r}" for name in fields]
    constants = []
    for obj in opcode._common_constants:
        if getattr(builtins, obj.__name__) is not obj:
            raise ValueError("unexpected common constant in opcode metadata")
        constants.append(obj.__name__)
    lines.append("_common_constants = [" + ", ".join(constants) + "]")
    return compile("\n".join(lines), "<frozen _recompyler_opcodes>", "exec",
                   dont_inherit=True, optimize=0)


def planner_ast(lib):
    """Bundle the parser helpers without registering a public ast module.

    Use the runtime's own node types and function bodies. Loading a second
    copy of the full module would add deprecated properties to _ast.Tuple.
    """
    helpers = {"parse", "literal_eval", "copy_location", "fix_missing_locations",
               "iter_fields", "iter_child_nodes", "get_docstring", "NodeVisitor", "NodeTransformer"}
    tree = ast.parse((lib / "ast.py").read_bytes())
    tree.body = [n for n in tree.body if (isinstance(n, ast.ImportFrom) and n.module == "_ast")
                 or (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in helpers)]
    if helpers.difference(getattr(n, "name", None) for n in tree.body):
        raise RuntimeError("missing planner helpers in bundled ast.py")
    return compile(tree, f"<frozen {PLANNER_AST}>", "exec", dont_inherit=True, optimize=0)


def planner_code(source, name):
    """Bind only the embedded planner's imports to the private helper module."""
    tree = ast.parse(source)
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "ast":
                    alias.name, alias.asname = PLANNER_AST, alias.asname or "ast"
    return compile(tree, f"<frozen {name}>", "exec", dont_inherit=True, optimize=0)


def startup_code(lib):
    # Keep the opt-in planner private. Freezing the top-level _native_run
    # name would also intercept imports made by user scripts.
    site = lib / "site-packages"
    yield PLANNER_AST, planner_ast(lib)
    planner = "_recompyler_native_run"
    yield planner, planner_code((site / "_native_run.py").read_bytes(), planner)
    passes = ("recompyler." + path.stem for path in sorted((site / "recompyler").glob("_native_*.py")))
    for name in dict.fromkeys((*MODULES, *passes)):
        relative = Path(*name.split("."))
        relative = relative / "__init__.py" if name in PACKAGES else relative.with_suffix(".py")
        private = name.startswith("_recompyler_")
        internal = name.partition(".")[0] == "recompyler"
        if private or internal:
            relative = Path("site-packages") / relative
        source = (lib / relative).read_text(encoding="utf-8-sig")
        if internal:
            # Preserve docstrings and future statements. Resolve the package
            # directory at run time so unfrozen submodules remain importable.
            suffix = "\\" + str(relative)
            source += f"\n__file__ = __import__('sys')._stdlib_dir + {suffix!r}\n"
            if name in PACKAGES:
                source += "__path__[:] = [__file__.rsplit('\\\\', 1)[0]]\n"
        if name == "encodings":
            # Application-supplied frozen packages start with an empty
            # search path. Keep every other codec discoverable after a move.
            source += ("\n__path__[:] = [sys._stdlib_dir + '\\\\encodings']\n"
                       "__file__ = __path__[0] + '\\\\__init__.py'\n")
        if private:
            # FrozenImporter assumes a stdlib location. Resolve relative
            # to the running copy, including after moving the bundle.
            suffix = "\\" + str(relative)
            source = f"import sys\n__file__ = sys._stdlib_dir + {suffix!r}\n" + source
        if name not in MODULES:  # only the planner passes, never shared session modules
            yield name, planner_code(source, name)
        else:
            yield name, compile(source, f"<frozen {name}>", "exec", dont_inherit=True, optimize=0)
    yield "_recompyler_opcodes", opcode_table()
    pack = numpy_pack(lib)
    if pack is not None:
        name = "_recompyler_imports"
        source = Path(__file__).with_name(name + ".py").read_bytes()
        yield name, compile(source, f"<frozen {name}>", "exec", dont_inherit=True, optimize=0)
        yield "_recompyler_numpy_pack", pack


def source_table(lib):
    """Map Python spelling to the exact integer stencils of the target build."""
    import dis
    import keyword

    module = lib / "site-packages/recompyler/_stencil_ops.py"
    tree = ast.parse(module.read_bytes())
    table, = (node.value for node in tree.body if isinstance(node, ast.Assign)
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "_I_BINOPS")
    levels = {op: level for level, group in enumerate(
        ("|", "^", "&", "<< >>", "+ -", "* // %"), 1) for op in group.split()}
    reserved = [*keyword.kwlist, "print", "int", "sys", "range"]
    yield "static const char *const rf_reserved[] = {"
    for name in reserved:
        yield f'    "{name}",'
    yield "};"
    yield "static const struct { const char *text; int op, level; } rf_ops[] = {"
    for index, stencil in zip(table.keys, table.values, strict=True):
        spelling = dis._nb_ops[ast.literal_eval(index)][1]
        precedence = 0 if spelling.endswith("=") else levels[spelling]
        yield f'    {{"{spelling}", {stencil.id}, {precedence}}},'
    yield "};"


def write_header(lib, destination):
    destination.with_name("native_source_ops.h").write_text(
        "\n".join(source_table(lib)) + "\n", encoding="ascii")
    entries = []
    with destination.open("w", encoding="ascii") as out:
        for i, (name, code) in enumerate(startup_code(lib)):
            data = marshal.dumps(code)
            print(f"static const unsigned char module_{i}[] = {{", file=out)
            for start in range(0, len(data), 32):
                print(",".join(map(str, data[start:start + 32])) + ",", file=out)
            print("};", file=out)
            package = int(name in PACKAGES)
            entries.append(f'    {{"{name}", module_{i}, sizeof(module_{i}), {package}}},')
        print("static const struct _frozen startup_modules[] = {", *entries,
              "    {NULL}\n};", sep="\n", file=out)


if __name__ == "__main__":
    write_header(Path(sys.argv[1]), Path(sys.argv[2]))
