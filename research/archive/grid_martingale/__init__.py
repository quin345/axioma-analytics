"""Grid + martingale, no stop loss: RESEARCH ONLY - demo-only at most - NOT deployable to live.

Run from the repo root:  venv/bin/python -m research.archive.grid_martingale.run --symbol BTCUSD
Pre-registration: PREREGISTRATION.md. Nothing here is a bot artifact (no strategy.toml is ever written).
The sibling research packages (binance_wide) are imported as top-level packages, so research/ goes on sys.path.
"""
import pathlib
import sys

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))
