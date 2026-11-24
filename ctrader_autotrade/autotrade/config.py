"""Configuration: secrets from .env, non-secret settings from config.toml (DESIGN.md sections 2 and 5)."""
from __future__ import annotations

import dataclasses
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

ROOT = Path(__file__).resolve().parent.parent
DEMO_HOST = "demo.ctraderapi.com"
# The original 5-minute bot. It keeps state/ and logs/ and owns the label its orders carried before
# instances existed, so its journal history and any open position stay its own (DESIGN.md section 3).
DEFAULT_INSTANCE = "ax5m"
PRE_INSTANCE_LABEL = "axq-poc4h-v1"
DEFAULT_STATE_DIR, DEFAULT_LOG_DIR = "state", "logs"
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,16}$")   # label <= 100, clientOrderId <= 50 chars


# [data] source: "kql", "questdb", "auto" and "questdb_binance" pull finished 10 s buckets at each slot close (the
# runner's pull path, gates <prefix>_stale / _gap / _error); "ctrader" builds them from the bot's own depth feed.
# "questdb" reads the cTrader buckets from local QuestDB ct_depth, "auto" from ct_depth with KQL agg_dom for the
# warm-up beyond QuestDB's horizon and as per-stream fallback (qdb_source.py).
DATA_SOURCES = ("kql", "ctrader", "questdb_binance", "questdb", "auto")
PULL_SOURCES = ("kql", "questdb_binance", "questdb", "auto")
CT_QDB_SOURCES = ("questdb", "auto")      # cTrader buckets from ct_depth (gate prefix "qdb_")
SHADOW_SOURCES = ("questdb",)             # [data] shadow: a second source fetched and compared, never traded on


# [strategy] role keys (autotrade/roles.py, README.md "Strategy roles"). Three toml keys are stored under longer
# Settings names (a bare "journal" / "size" / "filter" attribute would read like an object): journal ->
# journal_signals, size -> size_signal, filter -> filter_signal. All default to the pre-roles bot.
STRATEGY_RENAMES = dict(journal="journal_signals", size="size_signal", filter="filter_signal")
ROLE_FIELDS = ("direction", "zwindow_bars", "confirm", "confirm_mode", "hold_bars", "journal_signals", "size_signal",
               "filter_signal", "filter_z", "stop_sigma")
# Settings fields left out of runs.config_json while at their default (journal.settings_to_json), so the run record of
# an instance that does not use them is unchanged: the role fields and the optional take-profit.
JOURNAL_OMIT_AT_DEFAULT = ROLE_FIELDS + ("take_profit_k",)


class ConfigError(Exception):
    """Invalid or missing configuration."""


# [execution] account on a live account: the bot cannot trade it (the handshake requires isLive == false,
# session.py _handshake_once; DemoBroker asserts verified_demo before every send, execution.py; load() refuses any
# host but DEMO_HOST). Kept in one place so the admin deploy page and the config agree on the wording.
LIVE_UNSUPPORTED = ("live trading is not supported by the bot yet (demo-only handshake: the account must be "
                    "listed with isLive == false; DemoBroker sends only on a verified demo account)")


def parse_env(text: str) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; '#' comments and blank lines skipped, matching quotes stripped."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key.strip()] = val
    return out


class Secrets:
    """Credentials. repr/str never show values."""
    __slots__ = ("_client_id", "_client_secret", "_access_token", "_refresh_token", "_account_id")

    def __init__(self, client_id: str, client_secret: str, access_token: str,
                 account_id: int, refresh_token: Optional[str] = None):
        self._client_id = client_id
        self._client_secret = client_secret
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._account_id = account_id

    client_id = property(lambda self: self._client_id)
    client_secret = property(lambda self: self._client_secret)
    access_token = property(lambda self: self._access_token)
    refresh_token = property(lambda self: self._refresh_token)
    account_id = property(lambda self: self._account_id)

    def __repr__(self) -> str:
        rt = "***" if self._refresh_token else "None"
        return (f"Secrets(clientID=***, clientSecret=***, access_token=***, "
                f"refresh_token={rt}, account_id=***)")

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("Secrets is not picklable")


def _load_secrets(env: Mapping[str, str]) -> Secrets:
    missing = [k for k in ("clientID", "clientSecret", "access_token") if not env.get(k)]
    a = env.get("ctidTradeAccountId") or None
    b = env.get("ctidTraderAccountId") or None
    if a and b and a != b:
        raise ConfigError("ctidTradeAccountId and ctidTraderAccountId are both set and differ")
    acct = a or b
    if not acct:
        missing.append("ctidTradeAccountId|ctidTraderAccountId")
    if missing:
        raise ConfigError("missing required .env names: " + ", ".join(missing))
    try:
        acct_id = int(acct)
    except ValueError:
        raise ConfigError("account id must be an integer") from None
    return Secrets(env["clientID"], env["clientSecret"], env["access_token"], acct_id,
                   env.get("refresh_token") or None)


@dataclass
class Settings:
    """Non-secret settings; defaults are the frozen DESIGN.md values."""
    symbols: list[str] = field(default_factory=lambda: ["XAUUSD", "BTCUSD"])
    aliases: dict[str, list[str]] = field(default_factory=lambda: {
        "XAUUSD": ["XAUUSD.pro", "GOLD"],
        "BTCUSD": ["BTCUSD.pro", "BITCOIN"],
    })
    host: str = DEMO_HOST
    port: int = 5035
    entry_z: float = 1.0
    vol_shrink_z: float = 2.0
    confirm_range: str = "off"
    exec: str = "taker"
    limit_ttl_s: int = 120
    rollover_same_side: bool = True
    # strategy roles (autotrade/roles.py; ROLE_FIELDS): None / the defaults = the pre-roles bot, byte for byte
    direction: Optional[str] = None         # signal key of the direction role (None: timeframe poc key)
    zwindow_bars: Optional[int] = None      # rolling-z window of every role (None: timeframe z-window)
    confirm: Optional[str] = None           # signal key of the confirm role (None: timeframe range key)
    confirm_mode: Optional[str] = None      # "off" | "sign" (None: from confirm_range)
    hold_bars: int = 1                      # time exit after this many bars; same-side signal rolls over
    journal_signals: Optional[list] = None  # [strategy] journal: extra signal keys journalled per bar
    size_signal: Optional[str] = None       # [strategy] size: "events_z" (None) | "off" | signal key
    filter_signal: Optional[str] = None     # [strategy] filter: signal key; no entry when its z > filter_z
    filter_z: float = 2.0
    stop_sigma: Optional[str] = None        # "realised" (None) | "parkinson"
    exit_mode: str = "taker"
    stop_k: float = 4.0
    # optional broker-side take-profit (relativeTakeProfit on the entry order) at take_profit_k x the protective
    # stop distance; 0 (the default) = off: no take-profit, the bot behaves exactly as before
    take_profit_k: float = 0.0
    base_size_x_min: int = 2
    max_positions: int = 2
    max_trades_day: int = 200
    max_orders_min: int = 10
    daily_loss_pct: float = 1.0
    daily_loss_bps: float = 150
    max_consec_losses: int = 15
    pause_after_losses_min: int = 60
    no_entry_before_close_min: int = 10
    flat_before_close_min: int = 2
    spread_guard_x_median: float = 2.0
    stale_s: int = 30
    reject_breaker_count: int = 3
    reject_breaker_window_min: int = 10
    flatten_after_disconnect_s: int = 120
    close_on_shutdown: bool = True
    sweep_interval_s: float = 300    # DEMO safety net: reconcile this often, close/cancel untracked own
                                     # positions/orders (DESIGN.md section 3, "Late fills"); 0 = off
    daily_reset: str = "00:00"       # HH:MM local time in daily_reset_tz: where every "day" starts
    daily_reset_tz: str = "UTC"      # IANA name, e.g. America/New_York with 17:00 for the forex day
    # [kill] P&L kill switch (DESIGN.md section 5); off unless config.toml enables it
    kill_enabled: bool = False
    kill_max_loss: float = 500       # account currency; cumulative P&L since the baseline <= -this: KILL
    kill_profit_target: float = 1000  # cumulative P&L >= this: kill_profit_action; 0 = off
    kill_profit_action: str = "kill"  # "kill" (flatten, KILL file, stop) or "pause" (PAUSE file, no new entries)
    kill_daily_max_loss: float = 200  # today's P&L <= -this: flatten, no entries until the next reset; 0 = off
    kill_check_interval_s: float = 5
    kill_since: Optional[str] = None  # ISO UTC instant; overrides state/kill_baseline.json
    # [data] market-data source for bars (DESIGN.md section 4); keys get a data_ prefix
    data_source: str = "kql"         # "kql": 10 s buckets from Fabric KQL agg_dom; "ctrader": own depth feed
    data_env_file: str = "../.env"   # KUSTO_* / AZURE_* are read from here (process env wins); relative to ROOT
    data_grace_s: float = 3.0        # first KQL query this long after each slot end
    data_retry_s: float = 2.0        # pause between attempts while KQL has not caught up with the slot end
    data_retries: int = 3            # extra attempts after the first
    data_deadline_s: float = 10.0    # stop waiting for the slot's data this long after the slot end; must stay
                                     # below grace_s + execution.EXIT_BACKSTOP_S (the order manager's own exit)
    data_timeout_s: float = 10.0     # per-query timeout
    data_freshness_s: float = 15.0   # data up to slot_end - this is still tradable when KQL lags
    data_gap_max_s: float = 60.0     # longer stretch without a bucket in an open session = gap (no entries)
    # "questdb_binance": signal buckets from the local QuestDB Binance tables (qdb_binance_source.py); the
    # one cTrader symbol: symbols = [<one>] and data_binance_symbol is its signal feed; several: data_binance_symbols
    # maps EACH cTrader symbol of `symbols` to its own Binance symbol (the two keys are mutually exclusive)
    data_binance_symbol: Optional[str] = None   # e.g. "BTCUSDT" (USD-M futures, binance-collector@BTCUSDT)
    data_binance_symbols: Optional[dict] = None  # e.g. {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"}
    data_qdb_url: str = "http://127.0.0.1:9000"  # QuestDB HTTP endpoint (/exec), read-only queries
    # shadow = "questdb" (source = "kql" only): each slot also reads the same buckets from QuestDB ct_depth and
    # journals the parity (journal table data_parity); decisions never use them. None = off.
    data_shadow: Optional[str] = None
    # [instance] (keys get an instance_ prefix): which bot this is. The name is the cTrader `label` of every
    # order the instance sends (so of its positions) and the prefix of its clientOrderIds.
    instance_name: str = DEFAULT_INSTANCE
    instance_timeframe: str = "5m"   # "5m" | "1m" | "15m" | "30m" | "1h" (autotrade/timeframe.py)
    # extra labels whose positions/orders also belong to this instance; None = the pre-instance label
    # "axq-poc4h-v1" for the default instance, none for any other
    instance_legacy_labels: Optional[list] = None
    instance_claim_unlabelled: bool = False   # adopt/flatten positions WITHOUT a label (default instance only)
    instance_netted_sole: bool = False   # on a NETTED account: the operator asserts no other bot trades it
    grace_s: int = 2
    warmup_hours: int = 9
    state_dir: str = "state"
    log_dir: str = "logs"
    allow_live_host: bool = False
    secrets: Optional[Secrets] = field(default=None, repr=False)
    # [signal]: where each TRADED symbol's signal comes from, independent of the execution account in .env:
    #   BTCUSD = { venue = "binance", symbol = "BTCUSDT" }                       (QuestDB bn_* tables)
    #   XAUUSD = { venue = "ctrader", account = "48664595", symbol_id = 41 }     (collected cTrader account)
    # None = no [signal] table: the signal account is the .env account and the symbol ids are the traded ones.
    signal: Optional[dict] = None
    # [execution] (keys get an execution_ prefix): the account the instance trades, from the per-account token
    # store <token_dir>/accounts/<account>.json (account id and token pair; the app's clientID/clientSecret stay
    # in .env). None = today's behaviour: account and tokens from .env.
    execution_account: Optional[str] = None
    execution_token_dir: str = "/etc/axioma/tokens"

    def account_store(self):
        """The AccountStore of [execution] account, or None without the key."""
        if self.execution_account is None:
            return None
        from .account_store import AccountStore
        return AccountStore(self.execution_token_dir, self.execution_account)

    def has_binance_signal(self) -> bool:
        """Any symbol whose signal bars come from Binance (data.source questdb_binance or a [signal] entry)."""
        if self.signal is not None:
            return any(e.get("venue") == "binance" for e in self.signal.values())
        return self.data_source == "questdb_binance"

    def signal_ctrader(self) -> dict:
        """[signal] entries with venue = "ctrader": {traded symbol: {"account": str, "symbol_id": int}}."""
        return {c: e for c, e in (self.signal or {}).items() if e.get("venue") == "ctrader"}

    def binance_map(self) -> dict:
        """{cTrader symbol: Binance symbol} for every entry of `symbols` ({} when no Binance feed is configured)."""
        if self.signal is not None:
            return {c: e["symbol"] for c, e in self.signal.items() if e.get("venue") == "binance"}
        if self.data_binance_symbols:
            return {c: self.data_binance_symbols[c] for c in self.symbols}
        return {self.symbols[0]: self.data_binance_symbol} if self.data_binance_symbol and self.symbols else {}

    @property
    def is_default_instance(self) -> bool:
        return self.instance_name == DEFAULT_INSTANCE

    @property
    def order_label(self) -> str:
        """The cTrader label on every order of this instance."""
        return self.instance_name

    @property
    def legacy_labels(self) -> tuple:
        if self.instance_legacy_labels is None:
            return (PRE_INSTANCE_LABEL,) if self.is_default_instance else ()
        return tuple(self.instance_legacy_labels)

    @property
    def own_labels(self) -> frozenset:
        """Labels of positions/orders that are this instance's (never another instance's)."""
        return frozenset((self.order_label, *self.legacy_labels))

    def owns_label(self, label: Optional[str]) -> bool:
        """Ownership on reconcile/flatten: an own label, or no label when claim_unlabelled is on."""
        if not label:
            return bool(self.instance_claim_unlabelled)
        return label in self.own_labels

    @property
    def coid_prefix(self) -> str:
        """clientOrderIds are "<instance>-<symbol>-<slot start s>-<leg>": unique across instances."""
        return f"{self.instance_name}-"

    def state_path(self) -> Path:
        p = Path(self.state_dir)
        return p if p.is_absolute() else ROOT / p

    def log_path(self) -> Path:
        p = Path(self.log_dir)
        return p if p.is_absolute() else ROOT / p

    def data_env_path(self) -> Path:
        p = Path(self.data_env_file)
        return p if p.is_absolute() else (ROOT / p).resolve()


def _flatten(d: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten one level of toml tables ([risk] etc.); 'aliases' stays a dict; [kill], [data] and [instance]
    keys get a kill_ / data_ / instance_ / execution_ prefix."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, dict) and k in ("kill", "data", "instance", "execution"):
            out.update({f"{k}_{kk}": vv for kk, vv in v.items()})
        elif isinstance(v, dict) and k == "strategy":
            out.update((STRATEGY_RENAMES.get(kk, kk), vv) for kk, vv in v.items())
        elif isinstance(v, dict) and k not in ("aliases", "signal"):
            out.update(v)
        else:
            out[k] = v
    return out


def _num(name: str, v: Any, positive: bool = False) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        raise ConfigError(f"{name} must be a number, got {v!r}")
    if v < 0 or (positive and v == 0):
        raise ConfigError(f"{name} must be {'> 0' if positive else '>= 0'} (a positive loss/profit size), got {v!r}")


def _validate_instance(s: Settings) -> None:
    from . import timeframe
    if not isinstance(s.instance_name, str) or not _NAME_RE.match(s.instance_name):
        raise ConfigError(f"instance.name must be 1-16 characters of A-Z a-z 0-9 _ . -, got {s.instance_name!r}")
    try:
        timeframe.get(s.instance_timeframe)
    except ValueError as exc:
        raise ConfigError(f"instance.timeframe: {exc}") from None
    if s.instance_legacy_labels is not None and (
            not isinstance(s.instance_legacy_labels, list)
            or not all(isinstance(x, str) and x for x in s.instance_legacy_labels)):
        raise ConfigError("instance.legacy_labels must be a list of non-empty strings")
    for name in ("claim_unlabelled", "netted_sole"):
        if not isinstance(getattr(s, f"instance_{name}"), bool):
            raise ConfigError(f"instance.{name} must be true or false")
    if not s.is_default_instance:
        # never let a second instance take the original bot's positions, journal or control files
        taken = {DEFAULT_INSTANCE, PRE_INSTANCE_LABEL} & set(s.legacy_labels)
        if taken:
            raise ConfigError(f"instance {s.instance_name!r}: legacy_labels {sorted(taken)} belong to the "
                              f"default instance {DEFAULT_INSTANCE!r}")
        if s.instance_claim_unlabelled:
            raise ConfigError("instance.claim_unlabelled is allowed for the default instance only")
        if s.state_path() == (ROOT / DEFAULT_STATE_DIR) or s.log_path() == (ROOT / DEFAULT_LOG_DIR):
            raise ConfigError(f"instance {s.instance_name!r} needs its own state_dir and log_dir "
                              f"(e.g. state/{s.instance_name} and logs/{s.instance_name})")


def _validate_signal(s: Settings) -> None:
    """[signal]: one entry per traded symbol, venue "binance" (symbol) or "ctrader" (account, symbol_id)."""
    import re as _re
    sig = s.signal
    if not isinstance(sig, dict) or not sig:
        raise ConfigError("[signal] must be a table with one entry per symbols entry")
    if s.data_binance_symbol is not None or s.data_binance_symbols is not None:
        raise ConfigError("[signal] replaces data.binance_symbol / data.binance_symbols: use only one of them")
    if not isinstance(s.symbols, list) or not s.symbols:
        raise ConfigError("[signal] needs a non-empty symbols list")
    for c in s.symbols:
        if c not in sig:
            raise ConfigError(f"[signal] has no entry for symbols entry {c!r}")
    extra = sorted(set(sig) - set(s.symbols))
    if extra:
        raise ConfigError(f"[signal] has entries that are not in symbols: {extra}")
    for c, e in sig.items():
        if not isinstance(e, dict):
            raise ConfigError(f"[signal] {c} must be an inline table, e.g. "
                              f"{{ venue = \"binance\", symbol = \"BTCUSDT\" }}")
        v = e.get("venue")
        if v == "binance":
            want = {"venue", "symbol"}
            if not isinstance(e.get("symbol"), str) or not _re.match(r"^[A-Z0-9]{2,20}$", e["symbol"]):
                raise ConfigError(f"[signal] {c}: symbol must be a Binance symbol like \"BTCUSDT\", "
                                  f"got {e.get('symbol')!r}")
        elif v == "ctrader":
            want = {"venue", "account", "symbol_id"}
            a = e.get("account")
            if isinstance(a, int) and not isinstance(a, bool) and a > 0:
                e["account"] = a = str(a)
            if not isinstance(a, str) or not _re.match(r"^[0-9]{1,18}$", a):
                raise ConfigError(f"[signal] {c}: account must be the collection account id (digits), got {a!r}")
            sid = e.get("symbol_id")
            if isinstance(sid, bool) or not isinstance(sid, int) or sid <= 0:
                raise ConfigError(f"[signal] {c}: symbol_id must be a positive integer, got {sid!r}")
        else:
            raise ConfigError(f"[signal] {c}: venue must be 'binance' or 'ctrader', got {v!r}")
        bad = sorted(set(e) - want)
        if bad:
            raise ConfigError(f"[signal] {c}: unknown keys {bad} for venue {v!r}")
    ct = any(e["venue"] == "ctrader" for e in sig.values())
    if ct and s.data_source not in ("kql", "questdb", "auto"):
        raise ConfigError("[signal] with venue = 'ctrader' entries needs data.source = 'kql', 'questdb' or 'auto' "
                          f"(the store the collected account is read from), got {s.data_source!r}")
    if not ct and s.data_source != "questdb_binance":
        raise ConfigError("[signal] with only venue = 'binance' entries needs data.source = 'questdb_binance'")
    if s.data_shadow not in (None, "", "off", "none"):
        raise ConfigError("data.shadow is not supported together with [signal]")


TAKE_PROFIT_K_MIN, TAKE_PROFIT_K_MAX = 0.5, 10.0


def _validate_take_profit(s: Settings) -> None:
    """[strategy] take_profit_k: absent or 0 = off; otherwise a finite number in [0.5, 10] (x the stop distance)."""
    v = s.take_profit_k
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        raise ConfigError(f"strategy.take_profit_k must be a number (0 = off, or {TAKE_PROFIT_K_MIN:g} to "
                          f"{TAKE_PROFIT_K_MAX:g} x the stop distance), got {v!r}")
    if v != 0 and not TAKE_PROFIT_K_MIN <= v <= TAKE_PROFIT_K_MAX:
        raise ConfigError(f"strategy.take_profit_k must be 0 (off) or between {TAKE_PROFIT_K_MIN:g} and "
                          f"{TAKE_PROFIT_K_MAX:g} (x the stop distance), got {v!r}")


def validate(s: Settings) -> None:
    """Reject bad instance, strategy-role, take-profit, daily-reset, kill-switch and data-source settings at
    start-up."""
    _validate_instance(s)
    from . import roles as _roles
    try:
        roles = _roles.resolve(s)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    _validate_take_profit(s)
    from .resetday import parse_reset
    try:
        parse_reset(s.daily_reset, s.daily_reset_tz)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    if not isinstance(s.kill_enabled, bool):
        raise ConfigError(f"kill.enabled must be true or false, got {s.kill_enabled!r}")
    _num("kill.max_loss", s.kill_max_loss, positive=True)
    _num("kill.profit_target", s.kill_profit_target)
    _num("kill.daily_max_loss", s.kill_daily_max_loss)
    _num("kill.check_interval_s", s.kill_check_interval_s)
    if s.kill_check_interval_s < 1:
        raise ConfigError("kill.check_interval_s must be >= 1 (it also paces the server P&L request)")
    _num("sweep_interval_s", s.sweep_interval_s)
    if 0 < s.sweep_interval_s < 30:
        raise ConfigError("sweep_interval_s must be 0 (off) or >= 30 (one reconcile request per sweep)")
    if s.kill_profit_action not in ("kill", "pause"):
        raise ConfigError(f"kill.profit_action must be 'kill' or 'pause', got {s.kill_profit_action!r}")
    if s.kill_since is not None:
        from .killswitch import parse_since
        parse_since(s.kill_since)
    if s.data_source not in DATA_SOURCES:
        raise ConfigError(f"data.source must be one of {', '.join(map(repr, DATA_SOURCES))}, got {s.data_source!r}")
    if s.signal is not None:
        _validate_signal(s)
    elif s.data_source == "questdb_binance":
        import re as _re
        sym_re = r"^[A-Z0-9]{2,20}$"
        if s.data_binance_symbols is not None:
            if s.data_binance_symbol is not None:
                raise ConfigError("data.binance_symbol and data.binance_symbols are mutually exclusive")
            m = s.data_binance_symbols
            if not isinstance(s.symbols, list) or not s.symbols:
                raise ConfigError("data.source = 'questdb_binance' needs a non-empty symbols list")
            if not isinstance(m, dict) or not m:
                raise ConfigError("data.binance_symbols must be a table {CTRADER = \"BINANCE\", ...}, "
                                  f"got {m!r}")
            for c in s.symbols:
                if c not in m:
                    raise ConfigError(f"data.binance_symbols has no entry for symbols entry {c!r}")
            extra = sorted(set(m) - set(s.symbols))
            if extra:
                raise ConfigError(f"data.binance_symbols has keys that are not in symbols: {extra}")
            for c, b in m.items():
                if not isinstance(b, str) or not _re.match(sym_re, b):
                    raise ConfigError(f"data.binance_symbols[{c!r}] must be a Binance symbol like \"BTCUSDT\", "
                                      f"got {b!r}")
        else:
            if not isinstance(s.data_binance_symbol, str) or not _re.match(sym_re, s.data_binance_symbol):
                raise ConfigError("data.source = 'questdb_binance' needs data.binance_symbol (e.g. \"BTCUSDT\") "
                                  "or data.binance_symbols (one entry per symbols entry)")
            if not isinstance(s.symbols, list) or len(s.symbols) != 1:
                raise ConfigError(f"data.binance_symbol maps one Binance symbol to ONE cTrader symbol: "
                                  f"symbols must have exactly one entry, got {s.symbols!r}; use "
                                  f"data.binance_symbols for several")
        if not isinstance(s.data_qdb_url, str) or not _re.match(r"^https?://[^\s/]+(:\d+)?/?$", s.data_qdb_url):
            raise ConfigError(f"data.qdb_url must be an http(s)://host[:port] URL, got {s.data_qdb_url!r}")
    elif s.data_binance_symbol is not None or s.data_binance_symbols is not None:
        raise ConfigError("data.binance_symbol(s) is only used with data.source = 'questdb_binance'")
    if s.signal is not None:
        import re as _re
        if not isinstance(s.data_qdb_url, str) or not _re.match(r"^https?://[^\s/]+(:\d+)?/?$", s.data_qdb_url):
            raise ConfigError(f"data.qdb_url must be an http(s)://host[:port] URL, got {s.data_qdb_url!r}")
    if s.data_shadow in ("", "off", "none"):
        s.data_shadow = None
    if s.data_shadow is not None:
        if s.data_shadow not in SHADOW_SOURCES:
            raise ConfigError(f"data.shadow must be one of {', '.join(map(repr, SHADOW_SOURCES))} (or absent), "
                              f"got {s.data_shadow!r}")
        if s.data_source != "kql":
            raise ConfigError("data.shadow compares against the KQL buckets: it needs data.source = 'kql'")
    if s.data_source in CT_QDB_SOURCES or s.data_shadow is not None:
        import re as _re
        if not isinstance(s.data_qdb_url, str) or not _re.match(r"^https?://[^\s/]+(:\d+)?/?$", s.data_qdb_url):
            raise ConfigError(f"data.qdb_url must be an http(s)://host[:port] URL, got {s.data_qdb_url!r}")
    if s.data_source == "questdb":
        from . import timeframe as _tfm
        from .qdb_source import RETENTION_H
        need_h = max(s.warmup_hours, _tfm.of(s).history_minutes(roles.history_bars(_tfm.of(s))) / 60)
        if need_h > RETENTION_H:
            raise ConfigError(f"data.source = 'questdb': the warm-up needs {need_h:g} h of buckets but QuestDB "
                              f"ct_depth keeps about {RETENTION_H:g} h (TTL 47 h); use source = 'auto' (KQL for "
                              "the older part)")
    for name in ("grace_s", "retry_s", "deadline_s", "timeout_s", "freshness_s", "gap_max_s"):
        v = getattr(s, f"data_{name}")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v < float("inf") \
                or (v == 0 and name != "grace_s"):
            raise ConfigError(f"data.{name} must be a {'non-negative' if name == 'grace_s' else 'positive'} "
                              f"number of seconds, got {v!r}")
    if isinstance(s.data_retries, bool) or not isinstance(s.data_retries, int) or s.data_retries < 0:
        raise ConfigError(f"data.retries must be an integer >= 0, got {s.data_retries!r}")
    if s.data_grace_s >= s.data_deadline_s:
        raise ConfigError("data.grace_s must be below data.deadline_s")
    from . import timeframe
    slot_s = timeframe.of(s).slot_s
    if s.data_source in PULL_SOURCES and s.data_grace_s < s.grace_s:
        # the strategy's time exit is due at slot_end + grace_s: a decision before it would see "not_due"
        raise ConfigError(f"data.grace_s ({s.data_grace_s!r}) must be >= strategy grace_s ({s.grace_s!r})")
    if s.data_freshness_s >= slot_s / 2:
        raise ConfigError(f"data.freshness_s must be below half a {slot_s} s slot, got {s.data_freshness_s!r}")
    from .execution import EXIT_BACKSTOP_S
    if s.data_deadline_s >= s.grace_s + EXIT_BACKSTOP_S:
        # past it the order manager has already time-exited a position the strategy might roll over
        raise ConfigError(f"data.deadline_s must be below strategy grace_s + {EXIT_BACKSTOP_S:g} "
                          f"(the order manager's exit backstop), got {s.data_deadline_s!r}")
    if s.grace_s + EXIT_BACKSTOP_S >= slot_s / 2:
        # the backstop must fire well before the next slot closes
        raise ConfigError(f"grace_s + {EXIT_BACKSTOP_S:g} s backstop must be below half a {slot_s} s slot")
    if s.limit_ttl_s >= 2 * slot_s:
        raise ConfigError(f"limit_ttl_s must be below two {slot_s} s slots, got {s.limit_ttl_s!r}")


def _load_execution_secrets(env: Mapping[str, str], data: dict) -> Secrets:
    """[execution] account: the account id and token pair from the account file; clientID / clientSecret (the
    application's credentials, not the account's) from .env as before. A live account is refused."""
    from .account_store import AccountStore, AccountStoreError
    missing = [k for k in ("clientID", "clientSecret") if not env.get(k)]
    if missing:
        raise ConfigError("missing required .env names: " + ", ".join(missing))
    if "execution_account" not in data:
        raise ConfigError("[execution] needs account = \"<ctidTraderAccountId>\"")
    unknown = sorted(k for k in data if k.startswith("execution_")
                     and k not in ("execution_account", "execution_token_dir"))
    if unknown:
        raise ConfigError("unknown [execution] keys: " + ", ".join(k[len("execution_"):] for k in unknown))
    token_dir = data.get("execution_token_dir", Settings.execution_token_dir)
    if not isinstance(token_dir, str) or not Path(token_dir).is_absolute():
        raise ConfigError(f"execution.token_dir must be an absolute path, got {token_dir!r}")
    try:
        store = AccountStore(token_dir, data["execution_account"])
        rec = store.read()
    except AccountStoreError as exc:
        raise ConfigError(str(exc)) from None
    data["execution_account"] = store.account
    if rec["is_live"]:
        raise ConfigError(f"execution account {store.account} is a LIVE account: {LIVE_UNSUPPORTED}")
    return Secrets(env["clientID"], env["clientSecret"], rec["accessToken"], int(store.account),
                   rec["refreshToken"])


def load(env_path=None, toml_path=None, overrides: Optional[Mapping[str, Any]] = None,
         allow_live_host: bool = False) -> Settings:
    """Load secrets and settings.

    A host other than demo.ctraderapi.com is refused unless allow_live_host=True. That flag
    exists only to permit dry-run against another host; real orders are still refused elsewhere
    (session handshake requires isLive == false and DemoBroker asserts verified_demo).
    """
    env_path = Path(env_path) if env_path else ROOT / ".env"
    if not toml_path:
        toml_path = ROOT / "config.toml"
        if not toml_path.is_file():
            # the default instance can be deleted (admin page): never run its defaults on an empty config
            raise ConfigError("config.toml not found; pass --config")
    toml_path = Path(toml_path)
    if not toml_path.is_file():
        # a stale --config (an instance deleted from the admin page) must fail, never run on the defaults
        raise ConfigError(f"config file not found: {toml_path.name}")
    if not env_path.is_file():
        raise ConfigError(f"env file not found: {env_path.name}")
    env = parse_env(env_path.read_text())

    data: dict[str, Any] = {}
    if toml_path.is_file():
        with open(toml_path, "rb") as fh:
            data = _flatten(tomllib.load(fh))
    data.update(_flatten(dict(overrides or {})))
    if any(k.startswith("execution_") for k in data):
        # [execution]: account and tokens from the account store (host: demo, the only one the bot trades)
        secrets = _load_execution_secrets(env, data)
    else:
        secrets = _load_secrets(env)
    if "label" in data:
        raise ConfigError("'label' is replaced by [instance] name (the order label; the default instance "
                          f"{DEFAULT_INSTANCE!r} still owns its pre-instance label {PRE_INSTANCE_LABEL!r})")
    if "reject_breaker" in data:  # e.g. [3, 10] = 3 rejects in 10 min
        data["reject_breaker_count"], data["reject_breaker_window_min"] = data.pop("reject_breaker")
    known = {f.name for f in dataclasses.fields(Settings)} - {"secrets"}
    unknown = set(data) - known
    if unknown:
        raise ConfigError("unknown settings: " + ", ".join(sorted(unknown)))
    data.pop("allow_live_host", None)
    s = Settings(**data, allow_live_host=allow_live_host, secrets=secrets)
    validate(s)
    if s.host != DEMO_HOST and not allow_live_host:
        raise ConfigError(f"host {s.host!r} refused: only {DEMO_HOST} is allowed")
    return s
