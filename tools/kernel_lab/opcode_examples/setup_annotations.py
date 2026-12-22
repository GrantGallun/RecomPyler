# CPython Lib/_pyrepl/utils.py ColorSpan uses stringized field annotations.
# Isolate the metadata size of a two-field schema.
from __future__ import annotations


def width():
    class Span:
        start: int
        end: int
    return len(Span.__annotations__)


def count(n):
    total = 0
    for i in range(n):
        total += width()
    return total


print(count(5000))
