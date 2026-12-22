"""Ordered loop dependencies shared by array and stencil front ends.

Nonnegative names are external values. ~i denotes the result of operation i.
The caller proves shape, type and alias constraints. No arithmetic is reordered
or deleted here, even when its result is dead (it could signal an exception).
"""


class LoopGraph:
    __slots__ = ("nodes", "last_read", "carried", "uniform")

    def __init__(self, *, carried=(), uniform=()):
        self.nodes = []
        self.last_read = {}
        self.carried = set(carried)
        self.uniform = set(uniform)

    def emit(self, name, operands, *, pinned=False):
        i = len(self.nodes)
        result = ~i
        for value in operands:
            self.last_read[value] = i
        if pinned or not self.carried.isdisjoint(operands):
            self.carried.add(result)
        if self.uniform.issuperset(operands):
            self.uniform.add(result)
        self.nodes.append((name, operands))
        return result

    @classmethod
    def from_slots(cls, operations, *, changing=(), preserve_slots=False):
        """Version each write in one validated straight-line iteration.

        A slot read before its first write carries a value across the
        backedge. With no renaming, every write to such a slot, or to
        multiply defined storage, must stay inside the loop.
        """
        written, repeated, incoming = set(), set(), set()
        for _, args, dest in operations:
            incoming.update(x for x in args if x not in written)
            if dest in written:
                repeated.add(dest)
            written.add(dest)
        graph = cls(carried=incoming & written)
        graph.carried.update(changing)
        pinned = graph.carried | repeated if preserve_slots else set()
        versions = {}
        for name, args, dest in operations:
            refs = tuple(versions.get(x, x) for x in args)
            versions[dest] = graph.emit(name, refs, pinned=dest in pinned)
        return graph, versions

    def phases(self):
        """Indices of invariant work and repeated work, each in source order."""
        once, repeat = [], []
        for i in range(len(self.nodes)):
            (repeat if ~i in self.carried else once).append(i)
        return once, repeat


class FloatGraph(LoopGraph):
    __slots__ = ()

    def schedule(self, inputs, output, first_temp, *, recycle):
        """Keep named outputs alive and assign scratch to anonymous values.

        NumPy supports last-use buffer reuse. The stencil verifier requires
        consecutive temporary IDs and handles register reuse in machine code.
        """
        slots = inputs.copy()
        dest = slots[output]
        last = self.last_read.get(output)
        free = []
        ops = []
        count = first_temp
        for i, (name, operands) in enumerate(self.nodes):
            src = tuple(slots[value] for value in operands)
            if recycle:
                for value in set(operands):
                    if value < 0 and self.last_read[value] == i and slots[value] != dest:
                        free.append(slots[value])
            if i == len(self.nodes) - 1 or (recycle and i == last):
                slot = dest
            elif free:
                slot = free.pop()
            else:
                slot = count
                count += 1
            slots[~i] = slot
            ops.append((name, src, slot))
        return tuple(ops), count - first_temp
