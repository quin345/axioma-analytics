"""Which RUNNING autotrade bot takes its signal from which collector (read-only; no root needed).

A bot's signal sources come from its config (the same keys as autotrade/config.py and webapp/status.py
_trade_and_signal):
- [signal] SYM = { venue = "binance", symbol = "BTCUSDT" }               -> Binance collector BTCUSDT
- [signal] SYM = { venue = "ctrader", account = "ID", symbol_id = 41 } -> the cTrader collector
  BROKER-ACCOUNT-SYMBOL of that account whose stream name for (broker, account, symbol_id)
  (deploy/ctrader_streams.toml + the overlay) is SYMBOL. A symbol id is per broker and account, so the name is
  looked up with the collector's own broker, never borrowed from another account or broker. The bot's [signal]
  has no broker (it reads ct_depth by account and symbol id), so a collector of ANY broker on that account can be
  its source. When the name of (broker, account, symbol_id) is unknown (no entry, a legacy entry without a
  broker, or the streams files unreadable), EVERY collector of that account counts as used (fail closed)
- no [signal]: data.binance_symbols (values) / data.binance_symbol -> Binance; otherwise the bot reads its own
  (.env) account's stream of each traded symbol. The .env is never read here, so such a bot blocks every cTrader
  collector of a traded symbol name, on any account (fail closed).

Stop and Remove of a collector are refused while a running bot uses it (admin_app/app.py). Discovery errors
propagate: the caller treats them as "cannot verify" and refuses.
"""
from __future__ import annotations

import subprocess
import tomllib
from typing import Callable, Optional

from . import collectors, instances


def signal_uses(conf: dict) -> list:
    """[("binance", traded, SYMBOL) | ("ctrader", traded, account, symbol_id) | ("own", traded)] of a config."""
    symbols = conf.get("symbols") if isinstance(conf.get("symbols"), list) else []
    for sec in conf.values():         # the bot flattens one level: symbols may sit in a section
        if not symbols and isinstance(sec, dict) and isinstance(sec.get("symbols"), list):
            symbols = sec["symbols"]
    symbols = [str(s) for s in symbols]
    data = conf.get("data") if isinstance(conf.get("data"), dict) else dict()
    signal = conf.get("signal") if isinstance(conf.get("signal"), dict) else None
    out = []
    if signal is not None:
        for traded, e in sorted(signal.items()):
            if not isinstance(e, dict):
                continue
            if e.get("venue") == "binance" and isinstance(e.get("symbol"), str):
                out.append(("binance", str(traded), e["symbol"]))
            elif e.get("venue") == "ctrader":
                out.append(("ctrader", str(traded), str(e.get("account")), e.get("symbol_id")))
        return out
    bn = data.get("binance_symbols")
    if isinstance(bn, dict) and bn:
        for traded, b in sorted(bn.items()):
            out.append(("binance", str(traded), str(b)))
        return out
    if isinstance(data.get("binance_symbol"), str):
        return [("binance", symbols[0] if symbols else "?", data["binance_symbol"])]
    return [("own", s) for s in symbols]


def running_bot_uses(ct_dir=None, unit_dir=None, run: Callable = subprocess.run) -> list:
    """[(bot name, uses)] of every RUNNING bot. Raises when discovery itself fails; a config that cannot be read
    counts as using everything (("unknown",))."""
    from pathlib import Path
    m = instances.ctl()
    found = m.discover(Path(ct_dir) if ct_dir else m.CT_DIR, Path(unit_dir) if unit_dir else m.UNIT_DIR)
    out = []
    for name in sorted(found):
        inst = found[name]
        if not m.is_running(m.unit_status(inst.unit, run)):
            continue
        try:
            conf = tomllib.loads(inst.config.read_text())
            uses = signal_uses(conf)
        except (OSError, tomllib.TOMLDecodeError):
            uses = [("unknown",)]
        out.append((name, uses))
    return out


def binance_blockers(symbol: str, bots: list) -> list:
    lines = []
    for name, uses in bots:
        for u in uses:
            if u[0] == "unknown":
                lines.append(f"running bot {name}: its config is not readable, so its signal cannot be checked")
            elif u[0] == "binance" and u[2] == symbol:
                lines.append(f"running bot {name} takes its {u[1]} signal from Binance {symbol}")
    return lines


def ctrader_blockers(instance: str, bots: list, streams: Optional[dict]) -> list:
    """streams: (broker str, account str, symbol_id int) -> name; None when unreadable (every ctrader entry of
    the account then matches). The broker is the instance name's (BROKER-ACCOUNT-SYMBOL); a collector whose env
    broker differs from its name finds no name and so fails closed."""
    mt = collectors.INSTANCE_RE.fullmatch(instance or "")
    if not mt:
        return []
    broker, account, sym = mt.group(1), mt.group(2), mt.group(3)
    lines = []
    for name, uses in bots:
        for u in uses:
            if u[0] == "unknown":
                lines.append(f"running bot {name}: its config is not readable, so its signal cannot be checked")
            elif u[0] == "ctrader" and u[2] == account:
                sid = u[3]
                known = None if streams is None or isinstance(sid, bool) or not isinstance(sid, int) \
                    else streams.get((broker, account, sid))
                if known is None:
                    lines.append(f"running bot {name} takes its {u[1]} signal from account {account} symbol id "
                                 f"{sid} (stream name unknown for broker {broker}, so every collector of "
                                 f"this account counts)")
                elif known == sym:
                    lines.append(f"running bot {name} takes its {u[1]} signal from {instance}")
            elif u[0] == "own" and u[1].upper() == sym.upper():
                lines.append(f"running bot {name} trades {u[1]} with its own account's signal (no [signal] table; "
                             f"the account cannot be checked here)")
    return lines
