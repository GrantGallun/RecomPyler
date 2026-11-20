"""Compatibility import for the standalone Windows fork adapter."""
import sys
import _recompyler_fork

sys.modules[__name__] = _recompyler_fork
