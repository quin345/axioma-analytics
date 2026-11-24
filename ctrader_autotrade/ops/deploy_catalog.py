"""Strategy artifacts and instance config rendering for the admin deploy page (stdlib only).

Artifacts: research/strategy_catalog/<name>/strategy.toml (docs/STRATEGY_ARTIFACTS.md "Artifact format"), one per
strategy: [artifact] (name, title, description, origin "research" | "legacy", deploy status DEPLOYABLE and purpose, research verdict (research_grade, research_reason), bot gaps,
provenance), [instance] timeframe and the baked-in [strategy], [risk], [kill] and [data] timing. No account, no
symbols, no secrets in an artifact. render() turns an artifact, the deploy form's choices (instance name, execution
account, traded symbols, a signal source per symbol) and optional parameter overrides into the exact
config.<name>.toml the root helper installs (ctrader_autotrade/ops/autotrade_ctl.py "deploy"); the helper re-checks
the structure and the bot's own loader validates it ("autotrade check"). The research verdict and the bot gaps
are information: nothing here refuses an artifact because of them.

The names Template / list_templates / get_template are kept from the 5-template catalog this replaces.

Loaded by the admin app from the repo (importlib, like autotrade_ctl.py) and by the tests; never run as root.
"""
from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parents[2]
CATALOG_DIR = REPO / "research" / "strategy_catalog"   # every artifact: <name>/strategy.toml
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
STREAM_NAME_RE = re.compile(r"^[A-Za-z0-9._]{1,24}$")    # a collected stream keeps the broker's spelling (NAS100.pro)
BINANCE_RE = re.compile(r"^[A-Z0-9]{2,20}$")
BROKER_RE = re.compile(r"^[a-z0-9]{2,32}$")        # the collector's broker slug (collector_ctl BROKER_RE)
ACCOUNT_RE = re.compile(r"^[1-9][0-9]{0,17}$")
TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,60}$")   # artifact name = folder name
TIMEFRAMES = ("1m", "5m", "15m", "30m", "1h")
MAX_SYMBOLS = 6
RESERVED_NAMES = frozenset(("ax5m", "axq-poc4h-v1"))   # the default instance and its pre-instance label

ARTIFACT_REQUIRED = ("name", "title", "description", "origin", "strategy", "research_grade", "research_reason",
                     "max_trades_day_per_symbol")
ARTIFACT_OPTIONAL = ("symbol", "run_id", "created", "prereg_sha256", "card", "provenance", "signal_feed",
                     "suggested_symbol", "bot_gaps", "deploy_status", "deploy_purpose")
ARTIFACT_KEYS = frozenset(ARTIFACT_REQUIRED + ARTIFACT_OPTIONAL)
# Deploy status (can the owner deploy it: always DEPLOYABLE) is separate from the research verdict
# (research_grade / research_reason: the research outcome, information only).
DEPLOY_STATUS = "DEPLOYABLE"
DEPLOY_PURPOSE = "forward test / discretionary"
ORIGINS = ("legacy", "research")
SECTION_KEYS = dict(
    strategy=("entry_z", "vol_shrink_z", "confirm_range", "exec", "limit_ttl_s", "rollover_same_side",
              "exit_mode", "stop_k", "grace_s", "warmup_hours",
              # the bot keys of docs/STRATEGY_ARTIFACTS.md "Bot keys" (autotrade/roles.py)
              "direction", "confirm", "confirm_mode", "zwindow_bars", "hold_bars", "journal", "size", "filter",
              "filter_z", "stop_sigma"),
    risk=("base_size_x_min", "max_orders_min", "daily_loss_pct", "daily_loss_bps", "max_consec_losses",
          "pause_after_losses_min", "no_entry_before_close_min", "flat_before_close_min",
          "spread_guard_x_median", "stale_s", "reject_breaker", "flatten_after_disconnect_s",
          "close_on_shutdown", "daily_reset", "daily_reset_tz"),
    kill=("enabled", "max_loss", "profit_target", "profit_action", "daily_max_loss", "check_interval_s"),
    data=("grace_s", "retry_s", "retries", "deadline_s", "timeout_s", "freshness_s", "gap_max_s"),
)
# The sections whose keys the deploy form lets the owner override, and the input type of every key
# ("int", "float" (a whole number is stored as float), "num" (int when it reads as one), "bool", "str", "intlist",
# "strlist"). The bot's loader does the range and value checks (config.load, roles.resolve).
OVERRIDE_SECTIONS = ("strategy", "risk", "kill")
KEY_KINDS = dict(
    strategy=dict(entry_z="float", vol_shrink_z="float", confirm_range="str", exec="str", limit_ttl_s="int",
                  rollover_same_side="bool", exit_mode="str", stop_k="float", grace_s="int", warmup_hours="int",
                  direction="str", confirm="str", confirm_mode="str", zwindow_bars="int", hold_bars="int",
                  journal="strlist", size="str", filter="str", filter_z="float", stop_sigma="str"),
    risk=dict(base_size_x_min="int", max_orders_min="int", daily_loss_pct="num", daily_loss_bps="num",
              max_consec_losses="int", pause_after_losses_min="int", no_entry_before_close_min="int",
              flat_before_close_min="int", spread_guard_x_median="float", stale_s="int", reject_breaker="intlist",
              flatten_after_disconnect_s="int", close_on_shutdown="bool", daily_reset="str", daily_reset_tz="str"),
    kill=dict(enabled="bool", max_loss="num", profit_target="num", profit_action="str", daily_max_loss="num",
              check_interval_s="num"),
)


class CatalogError(ValueError):
    """Invalid artifact or deploy choice; the message is shown to the admin."""


@dataclass
class Template:
    """One strategy artifact. id = artifact name = folder name."""
    id: str
    title: str
    description: str
    timeframe: str
    strategy_name: str
    trades_per_symbol: int
    sections: dict = field(default_factory=dict)      # strategy / risk / kill / data -> key: value
    origin: str = "legacy"                            # "legacy" (a bot that ran before the factory) | "research"
    grade: str = ""                                   # research verdict, e.g. "no edge after costs", "no factory verdict"
    reason: str = ""                                  # one-line reason of the research verdict
    gaps: tuple = ()                                  # bot gaps: information, never a refusal
    info: dict = field(default_factory=dict)          # symbol, run_id, created, prereg_sha256, card, provenance, ...
    deploy_status: str = DEPLOY_STATUS                # every artifact is deployable
    deploy_purpose: str = DEPLOY_PURPOSE

    def risk_scaled(self, n_symbols: int) -> dict:
        """max_positions = number of symbols; max_trades_day scaled per symbol as the existing configs do."""
        return dict(max_positions=n_symbols, max_trades_day=self.trades_per_symbol * n_symbols)


def _scalar_ok(v) -> bool:
    if isinstance(v, (bool, int, float, str)):
        return not (isinstance(v, str) and ("\n" in v or '"' in v or "\\" in v or len(v) > 600))
    return isinstance(v, list) and all(_scalar_ok(x) and not isinstance(x, (bool, float, list)) for x in v)


def load_template(path) -> Template:
    path = Path(path)
    label = f"{path.parent.name}/{path.name}"
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CatalogError(f"{label}: unreadable ({type(exc).__name__})") from None
    extra = sorted(set(data) - set(("artifact", "instance") + tuple(SECTION_KEYS)))
    if extra:
        raise CatalogError(f"{label}: unknown tables {extra}")
    art = data.get("artifact")
    if not isinstance(art, dict) or not set(ARTIFACT_REQUIRED) <= set(art) <= ARTIFACT_KEYS:
        raise CatalogError(f"{label}: [artifact] needs {sorted(ARTIFACT_REQUIRED)}, may add {sorted(ARTIFACT_OPTIONAL)}")
    tid = art["name"]
    if not isinstance(tid, str) or not TEMPLATE_ID_RE.match(tid) or tid != path.parent.name:
        raise CatalogError(f"{label}: artifact.name must match the folder name")
    if art["origin"] not in ORIGINS:
        raise CatalogError(f"{label}: artifact.origin must be one of {ORIGINS}")
    inst = data.get("instance")
    if not isinstance(inst, dict) or set(inst) != set(("timeframe",)) or inst["timeframe"] not in TIMEFRAMES:
        raise CatalogError(f"{label}: [instance] needs exactly timeframe, one of {TIMEFRAMES}")
    tps = art["max_trades_day_per_symbol"]
    if isinstance(tps, bool) or not isinstance(tps, int) or tps <= 0:
        raise CatalogError(f"{label}: max_trades_day_per_symbol must be a positive integer")
    for k in ARTIFACT_REQUIRED:
        if k != "max_trades_day_per_symbol" and (not isinstance(art[k], str) or not art[k] or not _scalar_ok(art[k])):
            raise CatalogError(f"{label}: artifact.{k} must be a one-line string")
    info = dict()
    for k in ARTIFACT_OPTIONAL:
        if k not in art or k == "bot_gaps":
            continue
        if not isinstance(art[k], str) or not _scalar_ok(art[k]):
            raise CatalogError(f"{label}: artifact.{k} must be a one-line string")
        info[k] = art[k]
    gaps = art.get("bot_gaps", [])
    if not isinstance(gaps, list) or not all(isinstance(g, str) and _scalar_ok(g) for g in gaps):
        raise CatalogError(f"{label}: artifact.bot_gaps must be a list of one-line strings")
    sections = dict()
    for sec, allowed in SECTION_KEYS.items():
        vals = data.get(sec)
        if not isinstance(vals, dict):
            raise CatalogError(f"{label}: [{sec}] missing")
        bad = sorted(set(vals) - set(allowed))
        if bad:
            raise CatalogError(f"{label}: [{sec}] keys not allowed in an artifact: {bad}")
        for k, v in vals.items():
            if not _scalar_ok(v):
                raise CatalogError(f"{label}: [{sec}] {k} has an unsupported value")
        sections[sec] = dict(vals)
    status = info.pop("deploy_status", DEPLOY_STATUS)
    purpose = info.pop("deploy_purpose", DEPLOY_PURPOSE)
    if status != DEPLOY_STATUS:
        raise CatalogError(f"{label}: artifact.deploy_status must be {DEPLOY_STATUS!r} (the research verdict "
                           f"is research_grade, information only)")
    return Template(tid, art["title"], art["description"], inst["timeframe"], art["strategy"], tps, sections,
                    art["origin"], art["research_grade"], art["research_reason"], tuple(gaps), info, status, purpose)


def list_templates(catalog_dir=None) -> list:
    """Every valid artifact: legacy first, then research, each by timeframe then name (an invalid file is
    skipped)."""
    d = Path(catalog_dir) if catalog_dir else CATALOG_DIR
    out = []
    for f in sorted(d.glob("[A-Za-z0-9]*/strategy.toml")):
        try:
            out.append(load_template(f))
        except CatalogError:
            continue
    return sorted(out, key=lambda t: (t.origin != "legacy", TIMEFRAMES.index(t.timeframe), t.id))


def get_template(tid: str, catalog_dir=None) -> Template:
    if not isinstance(tid, str) or not TEMPLATE_ID_RE.match(tid):
        raise CatalogError("unknown strategy artifact")
    f = (Path(catalog_dir) if catalog_dir else CATALOG_DIR) / tid / "strategy.toml"
    if not f.is_file():
        raise CatalogError("unknown strategy artifact")
    return load_template(f)


# ---- deploy choices ----
#
# A collected cTrader stream is identified by the triple (broker, account, symbol_id): a symbol id is per broker
# AND per account (the same id can be a different symbol on another account), so a name is never shared across
# accounts or brokers. Every [[stream]] entry of deploy/ctrader_streams.toml and of the overlay carries
# `broker = "<slug>"` (the collector env's broker=, the ct_depth broker column).
#
# Legacy entries (no `broker` key, written before 2026-11-24) are NOT trusted for a name: the broker cannot be
# proven from the entry, so such a stream stays unnamed (the deploy page shows it without a name, "same" never
# matches it, collector_guard fails closed). Their `retired` mark is still honoured, for every broker of that
# (account, symbol_id) (key (None, account, symbol_id)): a stream the owner retired is never offered again just
# because its entry predates the broker key. Migrate such entries by adding the broker from the evidence (the
# collector env's broker=, the ct_depth broker column); docs/CHANGELOG.md 2026-11-24 has the host overlay migration.

def _stream_entries(path) -> list:
    """Valid [[stream]] entries of one file as (broker str or None (legacy), account str, symbol_id int, name,
    retired bool); unreadable = none. An entry with a broker key that is not a valid slug is dropped."""
    try:
        data = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return []
    out = []
    for e in data.get("stream") or ():
        if not isinstance(e, dict):
            continue
        b, a, sid, n = e.get("broker"), str(e.get("account", "")), e.get("symbol_id"), e.get("name")
        if b is not None and not (isinstance(b, str) and BROKER_RE.match(b)):
            continue
        if ACCOUNT_RE.match(a) and isinstance(sid, int) and not isinstance(sid, bool) and sid > 0 \
                and isinstance(n, str) and STREAM_NAME_RE.match(n):
            out.append((b, a, sid, n, isinstance(e.get("retired"), str) and bool(e["retired"])))
    return out


def _merged_streams(path, local) -> dict:
    """(broker or None, account, symbol_id) -> (name, retired): the repo file, then the local overlay (a local
    entry replaces the repo entry for the same key; a missing overlay is fine)."""
    out = dict()
    for f in (path or STREAMS_FILE, local):
        if f is None:
            continue
        for b, a, sid, n, r in _stream_entries(f):
            out[(b, a, sid)] = (n, r)
    return out


def load_streams(path=None, local=STREAMS_LOCAL) -> dict:
    """(broker str, account str, symbol_id int) -> symbol name, from deploy/ctrader_streams.toml plus the local
    overlay /etc/axioma/ctrader_streams.local.toml (labels only; a retired stream keeps its label: its history
    stays). Legacy entries without a broker name nothing (see above)."""
    return {k: n for k, (n, _) in _merged_streams(path, local).items() if k[0] is not None}


def retired_streams(path=None, local=STREAMS_LOCAL) -> set:
    """(broker, account str, symbol_id int) of the streams whose collector was stopped on purpose (retired =
    "<date>"); broker None = a legacy entry that retires that (account, symbol_id) for every broker (see
    is_retired)."""
    return {k for k, (_, r) in _merged_streams(path, local).items() if r}


def is_retired(retired, broker: str, account: str, symbol_id: int) -> bool:
    """The stream (broker, account, symbol_id) is retired by its own entry or by a legacy (broker-less) entry."""
    return (broker, account, symbol_id) in retired or (None, account, symbol_id) in retired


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
    """Only Binance signals: questdb_binance; any collected cTrader stream: questdb (QuestDB ct_depth only, as the
    cTrader configs since 2026-11-23: Kusto agg_dom receives nothing new and no collected stream has a KQL copy)."""
    return "questdb" if any(e["venue"] == "ctrader" for e in signals.values()) else "questdb_binance"


# ---- parameter overrides ----

def format_value(v) -> str:
    """A parameter value as the form shows and takes it: true / false, lists comma separated, numbers as written."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _parse_value(kind: str, text: str):
    t = text.strip()
    if kind == "bool":
        if t.lower() not in ("true", "false"):
            raise ValueError("must be true or false")
        return t.lower() == "true"
    if kind == "str":
        if not _scalar_ok(t) or not t:
            raise ValueError("must be a short text without quotes or backslashes")
        return t
    if kind in ("intlist", "strlist"):
        parts = [x.strip() for x in t.strip("[]").split(",") if x.strip()] if t.lower() != "none" else []
        if kind == "intlist":
            if not all(re.fullmatch(r"[+-]?[0-9]{1,9}", x) for x in parts):
                raise ValueError("must be whole numbers separated by commas")
            return [int(x) for x in parts]
        if not all(_scalar_ok(x) for x in parts):
            raise ValueError("must be names separated by commas, or none")
        return parts
    if kind == "int" or (kind == "num" and re.fullmatch(r"[+-]?[0-9]{1,15}", t)):
        if not re.fullmatch(r"[+-]?[0-9]{1,15}", t):
            raise ValueError("must be a whole number")
        return int(t)
    try:
        x = float(t)
    except ValueError:
        raise ValueError("must be a number") from None
    if not math.isfinite(x):
        raise ValueError("must be a finite number")
    return x


def parse_overrides(t: Template, raw: dict) -> tuple:
    """raw: {"<section>.<key>": text} from the form (blank = keep the artifact's value). Returns (overrides,
    errors): overrides = {(section, key): typed value} for the entries that differ from the artifact, errors =
    messages for entries that do not parse. The range and value checks are the bot loader's."""
    out, errors = dict(), []
    for path, text in raw.items():
        sec, _, key = str(path).partition(".")
        kind = KEY_KINDS.get(sec, dict()).get(key)
        if kind is None:
            errors.append(f"parameter {path}: not an overridable key")
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            val = _parse_value(kind, text)
        except ValueError as exc:
            errors.append(f"parameter {path}: {exc}, got {text.strip()[:40]!r}")
            continue
        if sec in t.sections and key in t.sections[sec] and _same(t.sections[sec][key], val):
            continue
        out[(sec, key)] = val
    return out, errors


def apply_overrides(t: Template, overrides: Optional[dict]) -> dict:
    """The artifact's sections with the overrides applied (replaced in place; a key the artifact does not set is
    appended)."""
    sections = dict((sec, dict(vals)) for sec, vals in t.sections.items())
    for (sec, key), val in (overrides or dict()).items():
        sections[sec][key] = val
    return sections


def param_rows(t: Template, overrides: Optional[dict]) -> list:
    """(section.key, artifact value text, deployed value text, changed) for every key of strategy / risk / kill the
    artifact sets or the owner overrode."""
    ov = overrides or dict()
    rows = []
    for sec in OVERRIDE_SECTIONS:
        keys = list(t.sections[sec]) + [k for (s2, k) in ov if s2 == sec and k not in t.sections[sec]]
        for k in keys:
            art = t.sections[sec].get(k)
            dep = ov.get((sec, k), art)
            rows.append((f"{sec}.{k}", format_value(art) or "(not set: bot default)", format_value(dep),
                         (sec, k) in ov))
    return rows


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


def render(t: Template, name: str, account: str, symbols, signals: dict, taken=(), overrides=None) -> str:
    """The exact config.<name>.toml for this deployment (deterministic: same inputs, same text). overrides:
    {(section, key): value} as parse_overrides returns them; the header comment names them."""
    name = validate_name(name, taken)
    account = validate_account(account)
    symbols = validate_symbols(symbols)
    sig = _signals(symbols, signals)
    sections = apply_overrides(t, overrides)
    L = [f"# Instance {name}: catalog template {t.id} ({t.title}).",
         "# Generated by the admin deploy page (ctrader_autotrade/ops/deploy_catalog.py). No secrets: the account's",
         "# token pair is read from the account store (/etc/axioma/tokens/accounts/<account>.json)."]
    if t.origin == "research":
        L.append(f"# Research artifact: research verdict {t.grade} ({t.reason}); run {t.info.get('run_id', '-')}.")
    if overrides:
        L.append("# Parameter overrides (artifact value -> deployed value):")
        for (sec, key), val in overrides.items():
            was = t.sections[sec].get(key)
            L.append(f"#   {sec}.{key}: {_val(was) if was is not None else '(not set)'} -> {_val(val)}")
    L += ["symbols = " + _val(symbols),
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
        L.extend(k + " = " + _val(v) for k, v in sections[sec].items())
        L.append("")
    L.append("[signal]")
    L.extend(s + " = " + _inline(sig[s]) for s in symbols)
    return "\n".join(L) + "\n"


def summary(t: Template, name: str, account: dict, symbols, signals: dict, streams: Optional[dict] = None,
            overrides: Optional[dict] = None, brokers: Optional[dict] = None) -> dict:
    """Display summary for the preview page (no secrets): strategy, account, host, symbols, signal per symbol, and
    the parameter table (artifact value / deployed value). brokers: {traded symbol: broker of its chosen cTrader
    stream}; the stream name is looked up by (broker, account, symbol_id) only (no broker: no name)."""
    streams = streams or dict()
    brokers = brokers or dict()
    acct = str(account.get("account_id"))
    rows = []
    for s in symbols:
        e = signals[s]
        if e["venue"] == "binance":
            rows.append((s, f"Binance {e['symbol']} (QuestDB bn_book_ticker)"))
            continue
        b = brokers.get(s)
        nm = streams.get((b, e["account"], e["symbol_id"])) if b else None
        label = f"cTrader {b + ' ' if b else ''}account {e['account']} symbol id {e['symbol_id']}"
        if nm:
            label += f" ({nm})"
        if e["account"] == acct:
            label += ", the execution account"
        rows.append((s, label + " (QuestDB ct_depth)"))
    return dict(strategy=f"{t.id}: {t.title}", timeframe=t.timeframe, name=name, account=acct,
                live=bool(account.get("is_live")), broker=account.get("broker"),
                host=f"{DEMO_HOST}:{DEMO_PORT}", symbols=list(symbols), signals=rows,
                risk=t.risk_scaled(len(symbols)), origin=t.origin, grade=t.grade, reason=t.reason,
                deploy_status=t.deploy_status, deploy_purpose=t.deploy_purpose,
                gaps=list(t.gaps), params=param_rows(t, overrides), n_changed=len(overrides or ()))


def live_confirmed(account: str, typed_account: str, typed_word: str) -> bool:
    """A live deployment needs the account number and the word LIVE typed by the owner (exact match)."""
    return (isinstance(typed_account, str) and typed_account.strip() == str(account)
            and isinstance(typed_word, str) and typed_word.strip() == LIVE_WORD)
