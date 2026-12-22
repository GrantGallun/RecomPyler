"""Generate the portable launcher's bytecode table with its own interpreter."""
import _imp
import marshal
from pathlib import Path
import sys


# Keep the encodings package itself on disk so all other codecs and custom
# search functions still go through the normal package loader.
MODULES = (
    "_recompyler_adapter", "_recompyler_run",
    "encodings.aliases", "encodings.utf_8", "encodings._win_cp_codecs", "encodings.cp1252",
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


def startup_code(lib):
    for name in MODULES:
        relative = Path(*name.split(".")).with_suffix(".py")
        private = name.startswith("_recompyler_")
        if private:
            relative = Path("site-packages") / relative
        source = (lib / relative).read_text(encoding="utf-8-sig")
        if private:
            # FrozenImporter assumes a stdlib location. Resolve relative
            # to the running copy, including after moving the bundle.
            suffix = "\\" + str(relative)
            source = f"import sys\n__file__ = sys._stdlib_dir + {suffix!r}\n" + source
        yield name, compile(source, f"<frozen {name}>", "exec", dont_inherit=True, optimize=0)
    pack = numpy_pack(lib)
    if pack is not None:
        name = "_recompyler_imports"
        source = Path(__file__).with_name(name + ".py").read_bytes()
        yield name, compile(source, f"<frozen {name}>", "exec", dont_inherit=True, optimize=0)
        yield "_recompyler_numpy_pack", pack


def write_header(lib, destination):
    entries = []
    with destination.open("w", encoding="ascii") as out:
        for i, (name, code) in enumerate(startup_code(lib)):
            data = marshal.dumps(code)
            print(f"static const unsigned char module_{i}[] = {{", file=out)
            for start in range(0, len(data), 32):
                print(",".join(map(str, data[start:start + 32])) + ",", file=out)
            print("};", file=out)
            entries.append(f'    {{"{name}", module_{i}, sizeof(module_{i}), 0}},')
        print("static const struct _frozen startup_modules[] = {", *entries,
              "    {NULL}\n};", sep="\n", file=out)


if __name__ == "__main__":
    write_header(Path(sys.argv[1]), Path(sys.argv[2]))
