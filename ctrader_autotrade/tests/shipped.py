"""The shipped instance configs as test fixtures (fixtures/shipped/, a copy of the config*.toml of 2026-11-23).

The tests never read the live ctrader_autotrade/config*.toml: the admin page's delete moves those files away."""
from pathlib import Path

SHIPPED_DIR = Path(__file__).resolve().parent / "fixtures" / "shipped"
