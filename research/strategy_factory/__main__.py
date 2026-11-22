"""CLI.

    python -m research.strategy_factory run --symbol BTCUSDT [--dry-run] [--start D --end D] [--source auto]
                                            [--no-download] [--late-end D]
    python -m research.strategy_factory inventory          # data coverage (counts only)
    python -m research.strategy_factory check              # pre-registration lock
    python -m research.strategy_factory index              # rebuild research/strategy_catalog/INDEX.md
    python -m research.strategy_factory artifacts          # rewrite strategy.toml, card.md, gaps from every card.json
"""
import argparse
import sys

from . import catalog, inventory, prereg, run as RUN


def main(argv=None):
    ap = argparse.ArgumentParser(prog="strategy_factory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--symbol", required=True)
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--start")
    r.add_argument("--end")
    r.add_argument("--late-end")
    r.add_argument("--source", choices=("questdb", "fabric", "auto"))
    r.add_argument("--no-download", action="store_true")
    r.add_argument("--no-catalog", action="store_true")
    sub.add_parser("inventory")
    sub.add_parser("check")
    sub.add_parser("index")
    sub.add_parser("artifacts")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        ok, detail = prereg.check()
        print(("OK " if ok else "CHANGED ") + detail)
        return 0 if ok else 2
    if a.cmd == "index":
        rows = catalog.write_index()
        print(len(rows), "strategies")
        return 0
    if a.cmd == "artifacts":
        names = catalog.regenerate()
        print(len(names), "strategies: " + ", ".join(names))
        return 0
    if a.cmd == "inventory":
        print(inventory.run())
        return 0
    card = RUN.run(a.symbol.upper(), a.start, a.end, dry_run=a.dry_run, source=a.source,
                   download=not a.no_download, late_end=a.late_end, write_catalog=not a.no_catalog)
    print(card["name"], card["verdict"]["grade"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
