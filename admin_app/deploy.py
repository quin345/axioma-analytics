"""Strategy artifacts and instance deploy for the admin page (Phase 4, docs/ACCOUNT_CATALOG_PLAN.md; artifacts:
docs/STRATEGY_ARTIFACTS.md).

The artifact catalog, the parameter overrides and the TOML rendering live next to the bot
(ctrader_autotrade/ops/deploy_catalog.py, loaded from the repo like the helper). The rendered text is validated
with the bot's own loader (autotrade.config.load, the check the root helper runs again as "autotrade check"). This module gathers the form's choices, read-only and as user axioma:
- execution accounts: the per-account token files (account id, demo/live, broker; never a token value);
- signal sources: QuestDB over HTTP (127.0.0.1:9000/exec, SELECT only): Binance symbols with bn_book_ticker rows
  and cTrader (broker, account, symbol_id) streams with ct_depth rows in the last 24 h; stream names from
  deploy/ctrader_streams.toml + the overlay, per (broker, account, symbol_id) (a symbol id is per broker and
  account: a name is never shared across accounts or brokers);
- names already taken: instance names and labels of every config*.toml, unit names, reserved names.
It stages the previewed TOML as ctrader_autotrade/staging/<name>.toml and calls the root helper
("sudo -n /usr/local/sbin/autotrade-ctl deploy <name>"), which validates and installs it.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from . import instances, token_store

CATALOG_SRC = instances.REPO / "ctrader_autotrade" / "ops" / "deploy_catalog.py"
QDB_URL = "http://127.0.0.1:9000"
QDB_TIMEOUT_S = 5
DEPLOY_TIMEOUT_S = 85        # helper: check <= 20 s, probe <= 65 s, enable; gunicorn and nginx allow 90 s
FORM_ROWS = 4
PREVIEW_MAX_AGE_S = 600
BN_SQL = "SELECT DISTINCT symbol FROM bn_book_ticker WHERE ts > dateadd('h', -24, now())"
CT_SQL = "SELECT DISTINCT broker, account, symbol_id FROM ct_depth WHERE ts > dateadd('h', -24, now())"

_dc = None


def dc():
    """ops/deploy_catalog.py, loaded from the repo (stdlib only)."""
    global _dc
    if _dc is None:
        spec = importlib.util.spec_from_file_location("deploy_catalog", CATALOG_SRC)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["deploy_catalog"] = mod
        spec.loader.exec_module(mod)
        _dc = mod
    return _dc


_bot_config = None


def bot_config():
    """The bot's autotrade.config module, imported from the repo (stdlib only; sys.path restored)."""
    global _bot_config
    if _bot_config is None:
        sys.path.insert(0, str(instances.REPO / "ctrader_autotrade"))
        try:
            from autotrade import config
        finally:
            sys.path.pop(0)
        _bot_config = config
    return _bot_config


def bot_validate(text: str) -> Optional[str]:
    """None when the bot's loader accepts the rendered config, else its error message. Runs config.load on the text
    without the [execution] table (the account was checked against the token store already) and with dummy
    credentials in a temporary directory; nothing is read from or written to the real .env or token store."""
    cfg = bot_config()
    plain = re.sub(r'\[execution\]\naccount = "[0-9]+"\n\n?', "", text)
    with tempfile.TemporaryDirectory() as tmp:
        env, toml = Path(tmp) / ".env", Path(tmp) / "config.toml"
        env.write_text('clientID="x"\nclientSecret="x"\naccess_token="x"\nctidTraderAccountId="1"\n')
        toml.write_text(plain)
        try:
            cfg.load(env, toml)
        except cfg.ConfigError as exc:
            return str(exc)
        except Exception as exc:                       # a type the loader did not expect: still a refusal
            return f"config invalid ({type(exc).__name__}: {str(exc)[:200]})"
    return None


def override_field(sec: str, key: str) -> str:
    return f"ov_{sec}_{key}"


def override_keys() -> list:
    d = dc()
    return [(sec, key) for sec in d.OVERRIDE_SECTIONS for key in d.KEY_KINDS[sec]]


def raw_overrides(form) -> dict:
    """{"section.key": text} of the override fields present in the form."""
    out = dict()
    for sec, key in override_keys():
        v = form.get(override_field(sec, key))
        if isinstance(v, str):
            out[f"{sec}.{key}"] = v
    return out


def override_rows(t, form) -> list:
    """The form's parameter section: (section, key, field, value, art_text, kind) for every overridable key; the value
    is the submitted text, else the artifact's (blank for a key the artifact does not set)."""
    d = dc()
    rows = []
    for sec, key in override_keys():
        f = override_field(sec, key)
        art = d.format_value(t.sections[sec].get(key))
        rows.append((sec, key, f, form[f] if f in form else art, art, d.KEY_KINDS[sec][key]))
    return rows


def qdb_query(sql: str, url: str = QDB_URL, timeout: float = QDB_TIMEOUT_S) -> list:
    """Rows of a read-only QuestDB query over HTTP."""
    q = urllib.parse.urlencode(dict(query=sql))
    with urllib.request.urlopen(f"{url}/exec?{q}", timeout=timeout) as r:
        data = json.load(r)
    rows = data.get("dataset") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("bad QuestDB answer")
    return rows


def signal_choices(query: Callable = qdb_query, streams: Optional[dict] = None, retired: Optional[set] = None) -> dict:
    """binance: [symbol], ctrader: [(broker, account, symbol_id, name or None)] collected in the last 24 h (any
    account: there is no account list here, only ct_depth rows) and not marked retired in the streams files; the
    name is looked up by the full (broker, account, symbol_id). error: the failure class when QuestDB could not be
    asked (the lists are then empty). A ct_depth row whose broker is not a valid slug is not offered."""
    d = dc()
    if retired is None:     # the file's retired marks go with the file's labels (tests pass both explicitly)
        retired = d.retired_streams() if streams is None else set()
    streams = d.load_streams() if streams is None else streams
    out = dict(binance=[], ctrader=[], error=None)
    try:
        out["binance"] = sorted(set(str(r[0]) for r in query(BN_SQL) if r and d.BINANCE_RE.match(str(r[0]))))
        ct = set()
        for r in query(CT_SQL):
            if len(r) < 3:
                continue
            b, a, sid = str(r[0]), str(r[1]), str(r[2])
            if d.BROKER_RE.match(b) and d.ACCOUNT_RE.match(a) and sid.isdigit() and int(sid) > 0 \
                    and not d.is_retired(retired, b, a, int(sid)):
                ct.add((b, a, int(sid)))
        out["ctrader"] = [(b, a, sid, streams.get((b, a, sid)))
                          for b, a, sid in sorted(ct, key=lambda x: (x[1], x[2], x[0]))]
    except Exception as exc:
        out.update(binance=[], ctrader=[], error=type(exc).__name__)
    return out


def account_rows(token_dir: Optional[str]) -> list:
    """Connected accounts (no token values): account_id, is_live, broker, ctid_user_id, trader_login, tradable, note."""
    live_ok = dc().LIVE_TRADING_SUPPORTED
    rows = []
    for p in token_store.list_account_paths(token_dir):
        s = token_store.account_summary(p)
        if not s:
            continue
        live = bool(s["is_live"])
        rows.append(dict(account_id=str(s["account_id"]), is_live=live, broker=s.get("broker"),
                         ctid_user_id=s.get("ctid_user_id"),
                         trader_login=s.get("trader_login"), tradable=(not live) or live_ok,
                         note="live: not supported for trading yet" if live and not live_ok else ""))
    return rows


def taken_names(ct_dir=None, unit_dir=None) -> set:
    """Instance names and labels of every config*.toml, config file and unit names, and the reserved names."""
    m = instances.ctl()
    ct = Path(ct_dir) if ct_dir else m.CT_DIR
    ud = Path(unit_dir) if unit_dir else m.UNIT_DIR
    names = set(dc().RESERVED_NAMES)
    for cfg in ct.glob("config[.]" + chr(42) + "toml"):
        if cfg.name.startswith("config.") and cfg.name.endswith(".toml"):
            names.add(cfg.name[len("config."):-len(".toml")])
        try:
            data = tomllib.loads(cfg.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        inst = data.get("instance") if isinstance(data.get("instance"), dict) else dict()
        names.add(str(inst.get("name", m.DEFAULT_INSTANCE)))
        for lab in inst.get("legacy_labels") or ():
            names.add(str(lab))
    if ud.is_dir():
        for f in ud.glob("ctrader-autotrade-" + chr(42) + ".service"):
            names.add(f.name[len("ctrader-autotrade-"):-len(".service")])
    return names


def _ct_signal(b: str, a: str, sid: int, symbol: str, choices: dict) -> tuple:
    """(bot [signal] entry, broker) of the collected stream (b, a, sid). The bot's [signal] entry selects ct_depth
    rows by account and symbol id only, so a pair collected under two brokers is refused as ambiguous."""
    d = dc()
    others = sorted(set(x[0] for x in choices["ctrader"] if x[1] == a and x[2] == sid and x[0] != b))
    if others:
        raise d.CatalogError(f"{symbol}: account {a} symbol id {sid} is collected under several brokers "
                             f"({', '.join([b] + others)}); the bot cannot tell their rows apart")
    return d.ctrader_signal(a, sid), b


def resolve_source(choice: str, symbol: str, account: str, choices: dict) -> tuple:
    """A form choice -> ([signal] entry, broker of the cTrader stream or None): "bn:<SYMBOL>",
    "ct:<broker>:<account>:<symbol_id>" or "same" (the execution account's own collected stream whose known name,
    per (broker, account, symbol_id), is the traded symbol). Only collected sources are accepted; the old
    "ct:<account>:<symbol_id>" form value (no broker) is refused."""
    d = dc()
    if choice.startswith("bn:"):
        b = choice[3:]
        if b not in choices["binance"]:
            raise d.CatalogError(f"{symbol}: Binance {b} has no collected data in the last 24 h")
        return d.binance_signal(b), None
    if choice.startswith("ct:"):
        parts = choice.split(":")
        if len(parts) != 4 or not d.BROKER_RE.match(parts[1]) or not parts[3].isdigit():
            raise d.CatalogError(f"{symbol}: choose a signal source")
        b, a, sid = parts[1], parts[2], int(parts[3])
        if not any(x[0] == b and x[1] == a and x[2] == sid for x in choices["ctrader"]):
            raise d.CatalogError(f"{symbol}: cTrader {b} account {a} symbol id {sid} has no collected data in the "
                                 f"last 24 h")
        return _ct_signal(b, a, sid, symbol, choices)
    if choice == "same":
        hit = sorted(set((x[0], x[2]) for x in choices["ctrader"] if x[1] == account and x[3] == symbol))
        if not hit:
            raise d.CatalogError(f"{symbol}: the execution account {account} has no collected {symbol} stream in "
                                 f"the last 24 h (or its name is not in deploy/ctrader_streams.toml for its broker, "
                                 f"or it is retired there): choose a collected account's stream")
        if len(hit) > 1:
            raise d.CatalogError(f"{symbol}: the execution account {account} has several collected {symbol} "
                                 f"streams ({', '.join(f'{b} symbol id {sid}' for b, sid in hit)}): choose one")
        return _ct_signal(hit[0][0], account, hit[0][1], symbol, choices)
    raise d.CatalogError(f"{symbol}: choose a signal source")


def resolve_choice(choice: str, symbol: str, account: str, choices: dict) -> dict:
    """The [signal] entry of a form choice (resolve_source without the broker)."""
    return resolve_source(choice, symbol, account, choices)[0]


def build(form, accounts: list, choices: dict, taken: set, catalog_dir=None, streams: Optional[dict] = None):
    """Validate the deploy form; returns (result, errors). result: template, params (JSON-safe, what the preview
    stores; "ov" = the changed override fields as typed), overrides, account row, symbols, signals, toml, sha256,
    summary. The artifact's research grade and bot gaps never refuse a deploy; the bot's loader does."""
    d = dc()
    errors = []
    try:
        t = d.get_template(form.get("strategy", ""), catalog_dir)
    except d.CatalogError as exc:
        return None, [str(exc)]
    name = (form.get("name") or "").strip()
    account = (form.get("account") or "").strip()
    acct = next((a for a in accounts if a["account_id"] == account), None)
    if acct is None:
        errors.append("execution account: choose one of the connected accounts")
    elif acct["is_live"] and not d.LIVE_TRADING_SUPPORTED:
        errors.append(f"account {account} is a LIVE account: not supported for trading yet "
                      f"(the bot trades demo accounts only); it can still be a signal source")
    rows, symbols, signals, brokers = [], [], dict(), dict()
    for i in range(1, FORM_ROWS + 1):
        sym = (form.get(f"sym{i}") or "").strip().upper()
        sig = (form.get(f"sig{i}") or "").strip()
        if not sym and not sig:
            continue
        rows.append([sym, sig])
        if not sym:
            errors.append(f"row {i}: symbol name missing")
            continue
        symbols.append(sym)
        try:
            signals[sym], b = resolve_source(sig, sym, account, choices)
            if b:
                brokers[sym] = b
        except d.CatalogError as exc:
            errors.append(str(exc))
    try:
        d.validate_name(name, taken)
    except d.CatalogError as exc:
        errors.append(str(exc))
    try:
        d.validate_symbols(symbols)
    except d.CatalogError as exc:
        errors.append(str(exc))
    raw = raw_overrides(form)
    overrides, ov_errors = d.parse_overrides(t, raw)
    errors += ov_errors
    if errors:
        return None, errors
    try:
        text = d.render(t, name, account, symbols, signals, taken, overrides)
    except d.CatalogError as exc:
        return None, [str(exc)]
    why = bot_validate(text)
    if why:
        return None, [f"the bot's loader refuses this configuration: {why}"]
    params = dict(strategy=t.id, name=name, account=account, rows=rows,
                  ov=dict((f"{sec}.{key}", raw[f"{sec}.{key}"].strip()) for (sec, key) in overrides))
    return dict(template=t, params=params, overrides=overrides, account=acct, symbols=symbols, signals=signals,
                toml=text, sha=hashlib.sha256(text.encode()).hexdigest(),
                summary=d.summary(t, name, acct, symbols, signals, streams, overrides, brokers)), []


def form_from_params(params: dict) -> dict:
    f = dict(strategy=params.get("strategy", ""), name=params.get("name", ""), account=params.get("account", ""))
    for i, (sym, sig) in enumerate(params.get("rows") or (), start=1):
        f[f"sym{i}"], f[f"sig{i}"] = sym, sig
    for path, text in (params.get("ov") or dict()).items():
        sec, _, key = str(path).partition(".")
        f[override_field(sec, key)] = text
    return f


def stage(ct_dir, name: str, text: str) -> Path:
    """Write ctrader_autotrade/staging/<name>.toml atomically (0640). The directory must exist (INSTALL.md)."""
    dc().validate_name(name)
    m = instances.ctl()
    staging = (Path(ct_dir) if ct_dir else m.CT_DIR) / m.STAGING_SUBDIR
    if staging.is_symlink() or not staging.is_dir():
        raise OSError("staging directory missing")
    fd, tmp = tempfile.mkstemp(dir=str(staging), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o640)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        dest = staging / f"{name}.toml"
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return dest


def deploy_argv(name: str) -> list:
    """The exact helper argv for a deploy; ValueError for a name outside the pattern."""
    dc().validate_name(name)
    return [instances.SUDO, "-n", instances.HELPER, "deploy", name]
