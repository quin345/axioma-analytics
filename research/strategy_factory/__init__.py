"""1-minute strategy factory: pre-registered hypotheses -> top 3 -> strategy -> backtest -> catalog card.

Run from the repo root:  python -m research.strategy_factory run --symbol BTCUSDT [--dry-run]
See README.md and PREREGISTRATION.md. The sibling research packages (common, binance_wide, pipeline,
leadlag, binance5m) are imported as top-level packages, so research/ goes on sys.path here.
"""
import pathlib
import sys

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))
