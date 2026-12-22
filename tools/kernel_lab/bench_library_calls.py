"""Compare --native with --no-jit on library public APIs.

Pass the same optional trusted site-packages directory to both runs. SymPy
and FontTools are dependencies of this probe only. Use --stats for whole
job times and completed calls. Printed times cover the two API loops in ms.
With automatic linking, library_direct_hits counts calls prepared before use.
"""
import sys
from time import perf_counter_ns

if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] not in sys.path:
        sys.path.append(sys.argv[1])
    from sympy.combinatorics import Permutation
    from fontTools.varLib.builder import buildVarData

    n = 32003
    a = Permutation(list(reversed(range(n))))
    b = Permutation([(i * 3781 + 1) % n for i in range(n)])
    expected = [n - 1 - x for x in b.array_form]
    start = perf_counter_ns()
    for _ in range(80):
        result = a.mul_inv(b)
    permutation_time = perf_counter_ns() - start
    assert result.array_form == expected

    data = [[((i + j) % 100 + 1) * (1000 if j % 3 == 1 else 1)
             for j in range(384)] for i in range(512)]
    start = perf_counter_ns()
    for _ in range(5):
        obj = buildVarData(range(384), data)
    font_time = perf_counter_ns() - start
    assert obj.VarRegionCount == 384 and obj.ItemCount == len(data)
    assert sorted(obj.VarRegionIndex) == list(range(384))
    assert all(obj.Item[i] == [row[k] for k in obj.VarRegionIndex] for i, row in enumerate(data))
    print(permutation_time / 1e6, font_time / 1e6)
