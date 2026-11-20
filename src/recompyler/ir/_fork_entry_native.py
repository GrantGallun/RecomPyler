"""Compatibility import for the standalone Windows fork adapter."""
import sys
from _recompyler_adapter import adapter

sys.modules[__name__] = adapter
