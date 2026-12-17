"""Closed studies with no positive outcome (README.md lists each verdict). Nothing live imports this package.

Run from the repo root, for example:  venv/bin/python -m research.archive.leadlag.run
The studies use the active sibling packages (common, pipeline, leadlag, binance5m, binance_wide) as top-level
packages, so research/ goes on sys.path here.
"""
import pathlib
import sys

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))
