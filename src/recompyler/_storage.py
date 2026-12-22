"""Logical identities for unboxed 8-byte cells, independent of their storage.

A cell is keyed by region, logical owner and projection. For indexed
accesses the checked extent is also part of the identity. Different SSA
names do not establish non-aliasing. Only certified byte offsets relative
to the same base can separate two words within an alias region.
"""
from collections import namedtuple


class Cell(namedtuple("Cell", "region owner field offset extent", defaults=(None, None))):
    __slots__ = ()

    def may_alias(self, other):
        if self.region != other.region:
            return False
        if self.owner != other.owner or self.offset is None or other.offset is None:
            return True
        return abs(self.offset - other.offset) < 8


class SlotValues:
    """Versioned words in a straight-line block with multiple physical copies.

    Entry IDs are slot offsets. A definition at instruction i gets ~i.
    A move transfers the ID. Overwriting the last copy never resurrects
    a value from its original physical slot.
    """
    __slots__ = ("versions", "copies")

    def __init__(self):
        self.versions = {}
        self.copies = {}

    def read(self, slot):
        return self.versions.get(slot, slot)

    def bind(self, slot, value):
        old = self.read(slot)
        if old == value:
            return
        if old in self.copies:
            self.copies[old].pop(slot, None)
        self.versions[slot] = value
        self.copies.setdefault(value, {})[slot] = None

    def materialized(self, value):
        if value >= 0 and self.read(value) == value:
            return value
        return next(reversed(self.copies.get(value, ())), None)


class VirtualHeap:
    """Available raw words following successful stores in one block."""
    __slots__ = ("cells",)

    def __init__(self):
        self.cells = {}

    def write(self, cell, value):
        # Keep the scan bounded even on generated code with many fields.
        if cell.offset is None or len(self.cells) >= 16:
            self.cells.clear()
        else:
            for old in tuple(self.cells):
                if cell.may_alias(old):
                    del self.cells[old]
        self.cells[cell] = value
