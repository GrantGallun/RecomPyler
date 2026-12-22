"""Inventory slice consumers without importing or executing scanned modules."""
import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import tokenize

BUILTINS = {"min", "max", "sum", "len", "any", "all", "tuple", "list"}


def classify(node, parent):
    """Describe the operation immediately consuming the slice."""
    if not isinstance(node.ctx, ast.Load):
        return "write" if isinstance(node.ctx, ast.Store) else "delete"
    if isinstance(parent, ast.Call):
        if (isinstance(parent.func, ast.Name) and parent.func.id in BUILTINS
                and len(parent.args) == 1 and not parent.keywords):
            return "builtin"
        return "other_call"
    if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        return "assignment"
    if isinstance(parent, (ast.For, ast.comprehension)) and parent.iter is node:
        return "iteration"
    if isinstance(parent, (ast.Return, ast.Yield, ast.YieldFrom)):
        return "return_or_yield"
    if isinstance(parent, ast.BinOp):
        return "addition" if isinstance(parent.op, ast.Add) else "binary"
    if isinstance(parent, ast.Compare):
        return "comparison"
    if isinstance(parent, ast.Subscript):
        return "nested_index"
    if isinstance(parent, ast.Attribute):
        return "attribute"
    return "other"


def call_name(parent):
    if isinstance(parent, ast.Call):
        if isinstance(parent.func, ast.Name):
            return parent.func.id
        if isinstance(parent.func, ast.Attribute):
            return "." + parent.func.attr
    return None


def adjacent_use(assignment, following):
    """Describe a single name read in the following statement's expression.

    Deliberately exclude nested bodies, scopes, comprehensions and rebinding
    expressions. This is a search hint, never a proof that a slice can't escape.
    """
    if isinstance(assignment, ast.Assign) and len(assignment.targets) == 1:
        target = assignment.targets[0]
    elif isinstance(assignment, ast.AnnAssign):
        target = assignment.target
    else:
        return None
    if not isinstance(target, ast.Name):
        return None
    if isinstance(following, ast.For):
        root = following.iter
    elif isinstance(following, (ast.If, ast.While)):
        root = following.test
    elif isinstance(following, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr, ast.AugAssign)):
        root = following.value
    else:
        return None
    if root is None:
        return None
    uses = []
    todo = [(root, following)]
    while todo:
        node, parent = todo.pop()
        if isinstance(node, (ast.Lambda, ast.NamedExpr, ast.ListComp, ast.SetComp,
                             ast.DictComp, ast.GeneratorExp)):
            return None
        if isinstance(node, ast.Name) and node.id == target.id:
            uses.append((node, parent))
        todo.extend((child, node) for child in ast.iter_child_nodes(node))
    if len(uses) == 1:
        node, parent = uses[0]
        return dict(name=target.id, line=node.lineno, consumer=classify(node, parent),
                    call=call_name(parent))
    return None


class SliceCalls(ast.NodeVisitor):
    """Report syntax only. Names can be shadowed and storage types are unknown."""

    def __init__(self):
        self.sites = []
        self.parents = []
        self.loops = []
        self.following = {}

    def visit(self, node):
        for _, field in ast.iter_fields(node):
            if isinstance(field, list) and field and isinstance(field[0], ast.stmt):
                self.following.update(zip(field, field[1:]))
        self.parents.append(node)
        try:
            super().visit(node)
        finally:
            self.parents.pop()

    def visit_FunctionDef(self, node):
        # Count executable bodies, omitting decorators, annotations and defaults.
        outer, self.loops = self.loops, []
        for statement in node.body:
            self.visit(statement)
        self.loops = outer

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def visit_Lambda(self, node):
        outer, self.loops = self.loops, []
        self.visit(node.body)
        self.loops = outer

    def visit_For(self, node):
        self.visit(node.target)
        self.visit(node.iter)
        self.loops.append(node)
        for statement in node.body:
            self.visit(statement)
        self.loops.pop()
        for statement in node.orelse:
            self.visit(statement)

    def visit_Subscript(self, node):
        if isinstance(node.slice, ast.Slice):
            parent = self.parents[-2]
            kind = classify(node, parent)
            read = adjacent_use(parent, self.following.get(parent)) if kind == "assignment" else None
            self.sites.append(dict(line=node.lineno, consumer=kind, adjacent=read,
                                   call=call_name(parent),
                                   builtin=parent.func.id if kind == "builtin" else None,
                                   for_loop=self.loops[-1].lineno if self.loops else None,
                                   named_source=isinstance(node.value, ast.Name)))
        self.generic_visit(node)


def inventory(root):
    files, sites, errors = 0, [], []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if set(relative.parts[:-1]) & {"test", "tests", "site-packages", ".venv", ".git"}:
            continue
        files += 1
        try:
            with tokenize.open(path) as source:
                tree = ast.parse(source.read(), filename=str(path))
            finder = SliceCalls()
            finder.visit(tree)
        except (OSError, SyntaxError, UnicodeError, RecursionError, LookupError) as exc:
            errors.append(dict(path=str(relative), error=type(exc).__name__))
            continue
        sites.extend(dict(path=str(relative), **item) for item in finder.sites)
    return dict(files=files, sites=sites, errors=errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error("root must be a directory")
    result = inventory(args.root)
    totals = Counter(s["consumer"] for s in result["sites"])
    loop = Counter(s["consumer"] for s in result["sites"] if s["for_loop"] is not None)
    print(f"{result['files']} files, {len(result['errors'])} errors, {len(result['sites'])} slices")
    print("Immediate use      All   Inside for")
    for name, n in totals.most_common():
        print(f"{name:16} {n:5} {loop[name]:9}")
    reads = Counter(s["adjacent"]["consumer"] for s in result["sites"] if s["adjacent"])
    calls = Counter(s["call"] for s in result["sites"] if s["consumer"] == "other_call" and s["call"])
    print("Next statement reads", reads.most_common())
    print("Frequent other calls", calls.most_common(10))
    if args.output:
        if args.output.suffix.lower() != ".json":
            parser.error("use a .json report path")
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
