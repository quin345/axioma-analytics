"""Strategy catalog and instance config rendering for the admin deploy page (stdlib only).

Templates: deploy/catalog/<id>.toml, one per strategy template ([catalog] id, title, description, timeframe,
strategy, max_trades_day_per_symbol; [strategy], [risk], [kill] and the [data] timing defaults). No account, no
symbols, no secrets in a template. render() turns a template plus the deploy form's choices (instance name,
execution account, traded symbols, a signal source per symbol) into the exact config.<name>.toml the root helper
installs (ctrader_autotrade/ops/autotrade_ctl.py "deploy"); the helper re-checks the structure and the bot's own
loader validates it ("autotrade check").

Loaded by the admin app from the repo (importlib, like autotrade_ctl.py) and by the tests; never run as root.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[2]
CATALOG_DIR = REPO / "deploy" / "catalog"
STREAMS_FILE = REPO / "deploy" / "ctrader_streams.toml"
STREAMS_LOCAL = Path("/etc/axioma/ctrader_streams.local.toml")   # overlay written by collector-ctl, outside git
DEMO_HOST, DEMO_PORT = "demo.ctraderapi.com", 5035
QDB_URL = "http://127.0.0.1:9000"
# The bot trades demo accounts only (autotrade/config.py LIVE_UNSUPPORTED). While False, live accounts are shown
# as "not supported for trading yet" and refused at preview and confirm; they can still be signal sources.
LIVE_TRADING_SUPPORTED = False
LIVE_WORD = "LIVE"

DEPLOY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
NAME_MAX = 16                      # the bot's [instance] name limit (label and clientOrderId prefix)
SYMBOL_RE = re.compile(r"^[A-Z0-9.]{2,20}$")
BINANCE_RE = re.compile(r"^[A-Z0-9]{2,20}$")
ACCOUNT_RE = re.compile(r"^[1-9][0-9]{0,17}$")
TEMPLATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,47}$")
TIMEFRAMES = ("1m", "5m", "15m", "30m", "1h")
MAX_SYMBOLS = 6
RESERVED_NAMES = frozenset(("ax5m", "axq-poc4h-v1"))   # the default instance and its pre-instance label

CATALOG_KEYS = frozenset(("id", "title", "description", "timeframe", "strategy", "max_trades_day_per_symbol"))
SECTION_KEYS = dict(
    strategy=("entry_z", "vol_shrink_z", "confirm_range", "exec", "limit_ttl_s", "rollover_same_side",
              "exit_mode", "stop_k", "grace_s", "warmup_hours"),
    risk=("base_size_x_min", "max_orders_min", "daily_loss_pct", "daily_loss_bps", "max_consec_losses",
          "pause_after_losses_min", "no_entry_before_close_min", "flat_before_close_min",
          "spread_guard_x_median", "stale_s", "reject_breaker", "flatten_after_disconnect_s",
          "close_on_shutdown", "daily_reset", "daily_reset_tz"),
    kill=("enabled", "max_loss", "profit_target", "profit_action", "daily_max_loss", "check_interval_s"),
    data=("grace_s", "retry_s", "retries", "deadline_s", "timeout_s", "freshness_s", "gap_max_s"),
)


class CatalogError(ValueError):
    """Invalid template or deploy choice; the message is shown to the admin."""


@dataclass
class Template:
    id: str
    title: str
    description: str
    timeframe: str
    strategy_name: str
    trades_per_symbol: int
    sections: dict = field(default_factory=dict)      # strategy / risk / kill / data -> key: value

    def risk_scaled(self, n_symbols: int) -> dict:
        """max_positions = number of symbols; max_trades_day scaled per symbol as the existing configs do."""
        return dict(max_positions=n_symbols, max_trades_day=self.trades_per_symbol * n_symbols)


def _scalar_ok(v) -> bool:
    if isinstance(v, (bool, int, float, str)):
        return not (isinstance(v, str) and ("\n" in v or '"' in v or "\\" in v or len(v) > 400))
    return isinstance(v, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in v)


def load_template(path) -> Template:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CatalogError(f"{path.name}: unreadable ({type(exc).__name__})") from None
    extra = sorted(set(data) - set(("catalog",) + tuple(SECTION_KEYS)))
    if extra:
        raise CatalogError(f"{path.name}: unknown tables {extra}")
    cat = data.get("catalog")
    if not isinstance(cat, dict) or set(cat) != CATALOG_KEYS:
        raise CatalogError(f"{path.name}: [catalog] needs exactly {sorted(CATALOG_KEYS)}")
    tid = cat["id"]
    if not isinstance(tid, str) or not TEMPLATE_ID_RE.match(tid) or tid != path.stem:
        raise CatalogError(f"{path.name}: catalog.id must match the file name")
    if cat["timeframe"] not in TIMEFRAMES:
        raise CatalogError(f"{path.name}: catalog.timeframe must be one of {TIMEFRAMES}")
    tps = cat["max_trades_day_per_symbol"]
    if isinstance(tps, bool) or not isinstance(tps, int) or tps <= 0:
        raise CatalogError(f"{path.name}: max_trades_day_per_symbol must be a positive integer")
    for k in ("title", "description", "strategy"):
        if not isinstance(cat[k], str) or not cat[k] or not _scalar_ok(cat[k]):
            raise CatalogError(f"{path.name}: catalog.{k} must be a one-line string")
    sections = dict()
    for sec, allowed in SECTION_KEYS.items():
        vals = data.get(sec)
        if not isinstance(vals, dict):
            raise CatalogError(f"{path.name}: [{sec}] missing")
        bad = sorted(set(vals) - set(allowed))
        if bad:
            raise CatalogError(f"{path.name}: [{sec}] keys not allowed in a template: {bad}")
        for k, v in vals.items():
            if not _scalar_ok(v):
                raise CatalogError(f"{path.name}: [{sec}] {k} has an unsupported value")
        sections[sec] = dict(vals)
    return Template(tid, cat["title"], cat["description"], cat["timeframe"], cat["strategy"], tps, sections)


def list_templates(catalog_dir=None) -> list:
    """Every valid template, ordered by timeframe then id (an invalid file is skipped)."""
    d = Path(catalog_dir) if catalog_dir else CATALOG_DIR
    out = []
    for f in sorted(d.glob("[a-z0-9]*.toml")):
        try:
            out.append(load_template(f))
        except CatalogError:
            continue
    return sorted(out, key=lambda t: (TIMEFRAMES.index(t.timeframe), t.id))


def get_template(tid: str, catalog_dir=None) -> Template:
    if not isinstance(tid, str) or not TEMPLATE_ID_RE.match(tid):
        raise CatalogError("unknown strategy template")
    f = (Path(catalog_dir) if catalog_dir else CATALOG_DIR) / f"{tid}.toml"
    if not f.is_file():
        raise CatalogError("unknown strategy template")
    return load_template(f)


# ---- deploy choices ----

def _stream_entries(path) -> list:
    """Valid [[stream]] entries of one file as (account str, symbol_id int, name, retired bool); unreadable = none."""
    try:
        data = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return []
    out = []
    for e in data.get("stream") or ():
        if not isinstance(e, dict):
            continue
        a, sid, n = str(e.get("account", "")), e.get("symbol_id"), e.get("name")
        if ACCOUNT_RE.match(a) and isinstance(sid, int) and not isinstance(sid, bool) and sid > 0 \
                and isinstance(n, str) and SYMBOL_RE.match(n):
            out.append((a, sid, n, isinstance(e.get("retired"), str) and bool(e["retired"])))
    return out


def _merged_streams(path, local) -> dict:
    """(account, symbol_id) -> (name, retired): the repo file, then the local overlay (a local entry replaces
    the repo entry for the same key; a missing overlay is fine)."""
    out = dict()
    for f in (path or STREAMS_FILE, local):
        if f is None:
            continue
        for a, sid, n, r in _stream_entries(f):
            out[(a, sid)] = (n, r)
    return out


def load_streams(path=None, local=STREAMS_LOCAL) -> dict:
    """(account str, symbol_id int) -> symbol name, from deploy/ctrader_streams.toml plus the local overlay
    /etc/axioma/ctrader_streams.local.toml (labels only; a retired stream keeps its label: its history stays)."""
    return {k: n for k, (n, _) in _merged_streams(path, local).items()}


def retired_streams(path=None, local=STREAMS_LOCAL) -> set:
    """(account str, symbol_id int) of the streams whose collector was stopped on purpose (retired = "<date>")."""
    return {k for k, (_, r) in _merged_streams(path, local).items() if r}


def validate_name(name, taken=()) -> str:
    if not isinstance(name, str) or not DEPLOY_NAME_RE.match(name):
        raise CatalogError("instance name: lowercase letters, digits and '-', starting with a letter or digit, "
                           "at least 3 characters")
    if len(name) > NAME_MAX:
        raise CatalogError(f"instance name: at most {NAME_MAX} characters (the bot's order label limit)")
    if name in RESERVED_NAMES or name in set(taken):
        raise CatalogError(f"instance name {name!r} is already used by an instance, a label or a unit")
    return name


def validate_account(account) -> str:
    a = str(account) if isinstance(account, int) and not isinstance(account, bool) else account
    if not isinstance(a, str) or not ACCOUNT_RE.match(a):
        raise CatalogError("execution account: choose one of the connected accounts")
    return a


def binance_signal(symbol) -> dict:
    if not isinstance(symbol, str) or not BINANCE_RE.match(symbol):
        raise CatalogError(f"Binance symbol {symbol!r} is not valid")
    return dict(venue="binance", symbol=symbol)


def ctrader_signal(account, symbol_id) -> dict:
    a = validate_account(account)
    if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
        raise CatalogError(f"cTrader symbol id {symbol_id!r} is not valid")
    return dict(venue="ctrader", account=a, symbol_id=symbol_id)


def validate_symbols(symbols) -> list:
    if not isinstance(symbols, (list, tuple)) or not symbols:
        raise CatalogError("choose at least one symbol to trade")
    if len(symbols) > MAX_SYMBOLS:
        raise CatalogError(f"at most {MAX_SYMBOLS} symbols")
    out = []
    for s in symbols:
        if not isinstance(s, str) or not SYMBOL_RE.match(s):
            raise CatalogError(f"symbol {s!r}: cTrader symbol names are 2-20 characters of A-Z 0-9 .")
        if s in out:
            raise CatalogError(f"symbol {s} is listed twice")
        out.append(s)
    return out


def data_source(signals: dict) -> str:
    """Only Binance signals: questdb_binance; any collected cTrader stream: auto (QuestDB ct_depth, KQL for the
    warm-up beyond QuestDB's horizon and as fallback), as the existing cTrader configs."""
    return "auto" if any(e["venue"] == "ctrader" for e in signals.values()) else "questdb_binance"


# ---- rendering ----

def _val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        if '"' in v or "\\" in v or "\n" in v:
            raise CatalogError("value with a quote, backslash or newline")
        return '"' + v + '"'
    if isinstance(v, list):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    raise CatalogError(f"unsupported value type {type(v).__name__}")


def _inline(e: dict) -> str:
    return "{ " + ", ".join(k + " = " + _val(v) for k, v in e.items()) + " }"


def _signals(symbols, signals) -> dict:
    if not isinstance(signals, dict) or set(signals) != set(symbols):
        raise CatalogError("every traded symbol needs exactly one signal source")
    sig = dict()
    for s in symbols:
        e = signals[s]
        if not isinstance(e, dict):
            raise CatalogError(f"{s}: signal source missing")
        if e.get("venue") == "binance":
            sig[s] = binance_signal(e.get("symbol"))
        else:
            sig[s] = ctrader_signal(e.get("account"), e.get("symbol_id"))
    return sig


def render(t: Template, name: str, account: str, symbols, signals: dict, taken=()) -> str:
    """The exact config.<name>.toml for this deployment (deterministic: same inputs, same text)."""
    name = validate_name(name, taken)
    account = validate_account(account)
    symbols = validate_symbols(symbols)
    sig = _signals(symbols, signals)
    L = [f"# Instance {name}: catalog template {t.id} ({t.title}).",
         "# Generated by the admin deploy page (ctrader_autotrade/ops/deploy_catalog.py). No secrets: the account's",
         "# token pair is read from the account store (/etc/axioma/tokens/accounts/<account>.json).",
         "symbols = " + _val(symbols),
         "host = " + _val(DEMO_HOST),
         "port = " + str(DEMO_PORT),
         "state_dir = " + _val("state/" + name),
         "log_dir = " + _val("logs/" + name),
         "",
         "[instance]",
         "name = " + _val(name),
         "timeframe = " + _val(t.timeframe),
         "",
         "[execution]",
         "account = " + _val(account),
         ""]
    for sec in ("strategy", "risk", "kill", "data"):
        L.append(f"[{sec}]")
        if sec == "risk":
            L.extend(k + " = " + _val(v) for k, v in t.risk_scaled(len(symbols)).items())
        if sec == "data":
            L.append("source = " + _val(data_source(sig)))
            L.append("qdb_url = " + _val(QDB_URL))
        L.extend(k + " = " + _val(v) for k, v in t.sections[sec].items())
        L.append("")
    L.append("[signal]")
    L.extend(s + " = " + _inline(sig[s]) for s in symbols)
    return "\n".join(L) + "\n"


def summary(t: Template, name: str, account: dict, symbols, signals: dict, streams: Optional[dict] = None) -> dict:
    """Display summary for the preview page (no secrets): strategy, account, host, symbols, signal per symbol."""
    streams = streams or dict()
    acct = str(account.get("account_id"))
    rows = []
    for s in symbols:
        e = signals[s]
        if e["venue"] == "binance":
            rows.append((s, f"Binance {e['symbol']} (QuestDB bn_book_ticker)"))
            continue
        nm = streams.get((e["account"], e["symbol_id"]))
        label = f"cTrader account {e['account']} symbol id {e['symbol_id']}"
        if nm:
            label += f" ({nm})"
        if e["account"] == acct:
            label += ", the execution account"
        rows.append((s, label + " (QuestDB ct_depth)"))
    return dict(strategy=f"{t.id}: {t.title}", timeframe=t.timeframe, name=name, account=acct,
                live=bool(account.get("is_live")), broker=account.get("broker"),
                host=f"{DEMO_HOST}:{DEMO_PORT}", symbols=list(symbols), signals=rows,
                risk=t.risk_scaled(len(symbols)))


def live_confirmed(account: str, typed_account: str, typed_word: str) -> bool:
    """A live deployment needs the account number and the word LIVE typed by the owner (exact match)."""
    return (isinstance(typed_account, str) and typed_account.strip() == str(account)
            and isinstance(typed_word, str) and typed_word.strip() == LIVE_WORD)
