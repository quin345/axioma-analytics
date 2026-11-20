import asyncio
import signal
import sys

from . import log
from .collector import Collector, Fatal, ensure_schema
from .config import load
from .sink import Sink


async def amain():
    cfg = load()
    sink = Sink(cfg)
    log.info("starting", symbols=cfg.symbols, questdb=cfg.questdb_http, levels=cfg.book_levels)
    await asyncio.to_thread(ensure_schema, cfg)
    col = Collector(cfg, sink)
    sink.event(",".join(cfg.symbols), "start", f"levels={cfg.book_levels} snapshot_interval_s={cfg.snapshot_interval_s}")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    tasks = [
        asyncio.create_task(sink.run()),
        asyncio.create_task(col.run_ws("public", cfg.public_url, col.on_public, True)),
        asyncio.create_task(col.run_ws("market", cfg.market_url, col.on_market, False)),
    ] + [asyncio.create_task(col.run_book(s)) for s in cfg.symbols]
    waiter = asyncio.create_task(stop.wait())
    code = 0
    try:
        done, _ = await asyncio.wait(tasks + [waiter], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t is not waiter:
                code = 1
                exc = t.exception()
                log.error("fatal", err=repr(exc) if exc else "task exited")
                if isinstance(exc, Fatal):
                    sink.event(",".join(cfg.symbols), "error", f"fatal: {exc}")
    finally:
        for t in tasks + [waiter]:
            t.cancel()
        await asyncio.gather(*tasks, waiter, return_exceptions=True)
        await sink.close()
        log.info("stopped", exit_code=code, written=sink.written, dropped=sink.dropped)
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
