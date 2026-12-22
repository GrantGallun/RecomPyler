"""Flatten unconditional suites whose finally block performs no work."""
import ast

from ._native_tree import clone, walk


def _empty(stmt):
    # Even a dead assignment, annotation, global or nonlocal can affect the
    # enclosing scope. Never evaluate a name or an operator to prove purity.
    return isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))


def normalize(tree):
    """Return an independent candidate, or None if any real cleanup remains.

    Both the application planner and library linker compile the original
    module to validate syntax and scope before accepting a rewritten plan.
    """
    replacements = {}
    for node in walk(tree):
        if isinstance(node, ast.TryStar):
            return None
        if isinstance(node, ast.Try):
            if (node.handlers or node.orelse or not node.finalbody
                    or not all(map(_empty, node.finalbody))):
                return None
            body = node.body
            # A string inside a try must never become a docstring. A
            # nested try with a leading string will get its own pass.
            first = body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                body = [ast.copy_location(ast.Pass(), node), *body]
            replacements[node] = body
    return clone(tree, replacements=replacements) if replacements else None
