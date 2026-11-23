"""Run the Python collector (python -m binance_collector) with the websocket/REST endpoints
overridden from BN_PUBLIC_URL / BN_MARKET_URL / BN_REST_URL (the Python config has no such
variables), for the benchmark against tools/bench_feed.py. Everything else is the unmodified
collector, with the same env as its unit (SINK=bus, NATS_URL, ...).
"""
import asyncio
import dataclasses
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)

import binance_collector.__main__ as M  # noqa: E402
from binance_collector.config import load as _load  # noqa: E402


def load():
    cfg = _load()
    over = {k: os.environ[e] for k, e in (("public_url", "BN_PUBLIC_URL"), ("market_url", "BN_MARKET_URL"),
                                          ("rest_url", "BN_REST_URL")) if e in os.environ}
    return dataclasses.replace(cfg, **over)


M.load = load
sys.exit(asyncio.run(M.amain()))
