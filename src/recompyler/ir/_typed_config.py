"""Shared typed compiler defaults and cache relocation roles.

Keep these available when the trainer only needs to validate a stored body.
"""
import array as _array
import collections as _collections
import ctypes
import itertools as _itertools
import math as _math
import types

from ._typed_cache_bindings import _ShadowFloatList, _ShadowIntList


LOOP_ENTRIES = True
# A function-start entry costs a fixed toll per call (~15 ns on the fork).
START_MIN_OPS = 0           # off: 12 measured no better on the everyday set
ENTRY_BUDGET = 32          # exits without native progress before an entry stops entering
SHADOW_MAX_LISTS = 32
SHADOW_MAX_ITEMS = 32
SHADOW_ARENA = SHADOW_MAX_LISTS * (SHADOW_MAX_ITEMS + 2)

_ARRAY_TYPE = _array.array
_COUNT_TYPE = _itertools.count
_DEFAULTDICT_TYPE = _collections.defaultdict
_EMPTY_RANGE = range(0)
_BYTES_ITER_TYPE = type(iter(b''))
_BYTEARRAY_ITER_TYPE = type(iter(bytearray()))
_STR_ASCII_ITER_TYPE = type(iter('a'))
_NONE_TYPE = type(None)

# Builtins that run no Python code when every argument has one of the given exact types.
_SAFE_BUILTINS = {
    len: (1, 1, (str, bytes, list, tuple, dict, set, frozenset)),
    abs: (1, 1, (int, float, bool)),
    min: (2, 4, (int, float, bool)), max: (2, 4, (int, float, bool)),
    int: (1, 1, (int, float, bool, str)), float: (1, 1, (int, float, bool, str)),
    str: (1, 1, (int, float, bool, str, _NONE_TYPE)), bool: (1, 1, (int, float, bool, str, _NONE_TYPE, list, tuple, dict)),
    ord: (1, 1, (str,)), chr: (1, 1, (int,)), round: (1, 2, (int, float)),
    _math.sqrt: (1, 1, (int, float)), _math.floor: (1, 1, (int, float)), _math.ceil: (1, 1, (int, float)),
    _math.trunc: (1, 1, (int, float)), _math.fabs: (1, 1, (int, float)),
    _math.exp: (1, 1, (int, float)), _math.log: (1, 2, (int, float)), _math.sin: (1, 1, (int, float)),
    _math.cos: (1, 1, (int, float)), _math.atan2: (2, 2, (int, float)), _math.hypot: (2, 3, (int, float)),
    _math.isqrt: (1, 1, (int,)),
}


def _on_fork():
    import sys
    return bool(getattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative', None)) and not sys._jit.is_enabled()


def _runtime_objects():
    objects = {'shadow-float-list': _ShadowFloatList, 'shadow-int-list': _ShadowIntList,
               'array.array': _ARRAY_TYPE, 'itertools.count': _COUNT_TYPE, 'empty-range': _EMPTY_RANGE,
               'collections.defaultdict': _DEFAULTDICT_TYPE,
               'module-type': types.ModuleType, 'function-type': types.FunctionType,
               'builtins.isinstance': isinstance,
               'bytes-iter': _BYTES_ITER_TYPE, 'bytearray-iter': _BYTEARRAY_ITER_TYPE,
               'str-ascii-iter': _STR_ASCII_ITER_TYPE}
    objects.update((f'{obj.__module__}.{obj.__qualname__}', obj) for obj in _SAFE_BUILTINS)
    return objects
