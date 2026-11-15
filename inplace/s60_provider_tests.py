"""Explicit development injection of sibling providers; never acceptance evidence."""
from pathlib import Path
import sys
import recompyler
root = Path(__file__).resolve().parents[2]
for peer in ('wave17-matrix', 'wave18-lift'):
    recompyler.__path__.append(str(root / peer / 'src/recompyler'))
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
