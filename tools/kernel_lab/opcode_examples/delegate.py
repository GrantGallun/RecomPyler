# ElementPath self selector. Numeric identifiers stand in for nodes.
def select(result):
    yield from result


def visit(n):
    total = 0
    for item in select(range(n)):
        total += item % 17
    return total


print(visit(230000))
