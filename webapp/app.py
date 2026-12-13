import hmac
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from flask import Flask, abort, jsonify, redirect, request, send_from_directory, session
from werkzeug.security import safe_join

import analytics
import binance_source
import db
import depth_source
import queries
import status as system_status
import trade_reports
from config import load_config
from kusto_client import KustoReader

BOOK_LEVELS = 10
BIN_SECONDS = 10  # series bucket width; must match the bin_seconds the UI uses
SYMBOL_PATTERN = re.compile(r"^\d+$")
# The fixed lookback windows a volume-at-price profile is recorded for. Mirrors
# terminal/src/lib/window.ts (1h/2h/3h/4h).
WINDOWS = (60, 120, 180, 240)
# The refresh grid: the cron/systemd job runs every this many minutes.
REFRESH_MINUTES = int(os.environ.get("CACHE_REFRESH_MINUTES", "5") or 5) or 5

# The feed's broker spelling -> the metadata catalogue's spelling.
#
# The two surfaces do not agree on how a broker's name is written: the order-book
# feed ships `icmarkets` while the Fabric `ctrader_metadata` catalogue records the
# same broker as `icmarketssc`. The catalogue is the authority on identity (it
# owns the account and symbol catalogue), so the feed's spelling is normalised to
# it before the join - a raw string comparison would silently fail to match and
# every one of that broker's instruments would come through unmapped.
#
# Only spellings that are *known* variants belong here; an unmapped name is left
# as-is, so a genuinely new broker shows up as unmapped rather than being guessed
# onto an existing one. Keys are the feed's (lowercased) spelling.
BROKER_ALIASES = {
    "icmarkets": "icmarketssc",
}

cfg = load_config()
# None when no Kusto cluster is configured, which load_config allows only with WEBAPP_RAW_SOURCE=platform
# (that path never queries Kusto).
reader = KustoReader(cfg) if cfg.cluster_uri else None
# Raw market data for ranges within QuestDB's 47 h horizon (depth_source.QUESTDB_HORIZON_HOURS) (DATA_PLATFORM.md P7d). WEBAPP_RAW_SOURCE=questdb
# serves /api/series (and every analytic built on it) and /api/tick-gaps from `ct_depth`; anything older, any
# instrument QuestDB has no recent row for, and any QuestDB error falls back to Kusto. Default: kusto.
RAW_SOURCE = os.environ.get("WEBAPP_RAW_SOURCE", "").strip().lower() or "kusto"
qdb = depth_source.make_source(RAW_SOURCE, os.environ.get("QUESTDB_URL", "").strip() or None) \
    if RAW_SOURCE == "questdb" else None
# WEBAPP_RAW_SOURCE=platform (since 2026-11-23, Kusto agg_dom receives nothing new): EVERY cTrader read - instrument
# list, series and its analytics, book, ticks, tick gaps, activity, volume-at-price, the status page's stream
# freshness - comes from QuestDB ct_depth (<= 47 h) and Fabric market.ct_depth (older, or a stream QuestDB no longer
# holds); Kusto is never queried. Requests without an account get no rows (the UI always sends it).
plat = depth_source.make_platform(os.environ.get("QUESTDB_URL", "").strip() or None,
                                  log=lambda msg: app.logger.warning(msg)) if RAW_SOURCE == "platform" else None
# The Binance USD-M venue (broker "binance", account "usdm"): QuestDB bn_* for the last 23 h, Fabric market.bn_*
# for older ranges; see binance_source.py. On by default; WEBAPP_BINANCE=0 removes the venue (its requests 400).
bn = binance_source.make_source(os.environ.get("QUESTDB_URL", "").strip() or None)
# Two Vite builds share this server: the landing page owns `/` (its bundle is
# served from landing/dist/assets at /assets) and the terminal lives under
# /terminal/ (built with base "/terminal/", so its bundle asks for
# /terminal/assets/...).
app = Flask(__name__, static_folder=os.path.join(cfg.landing_dist, "assets"), static_url_path="/assets")
# The holding page lives next to this module, not in the built bundle, so it
# still renders while the dashboard is being worked on.
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# --- Pilot login wall ----------------------------------------------------------
#
# The site sits behind a shared pilot login (TERMINAL_USERNAME /
# TERMINAL_PASSWORD in .env), deny by default: every route needs a session
# except the allow-list below (the public landing page, its bundle, the login
# page and the sign-in endpoints), so a new route or an unknown path is gated
# without anyone having to remember to add it. The check lives here, not in the
# browser. A signed, HttpOnly session cookie carries the login; SECRET_KEY must
# be the same for every gunicorn worker. With no credentials configured the wall
# is off and everything is public.
app.secret_key = cfg.secret_key or None
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=cfg.cookie_secure,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
# Reachable without a login: the sign-in endpoints themselves.
PUBLIC_API = {"/api/login", "/api/logout", "/api/session"}
# Where a signed-out visitor is sent: the standalone login page.
LOGIN_PAGE = "/login"
# Root-level icons the landing page's index.html links to. Public, so the login
# page (and its tab) has an icon before anyone has signed in.
LANDING_ICONS = {
    "favicon.png": None,
    "favicon.svg": "image/svg+xml",
    "favicon.ico": None,
    "icon-32.png": None,
    "icon-180.png": None,
    "icon-512.png": None,
}
PUBLIC_PATHS = {LOGIN_PAGE} | PUBLIC_API | {"/" + name for name in LANDING_ICONS}
# The public landing page, matched on the endpoint Flask resolved rather than on
# a "/assets/" path prefix: "index" is exactly "/" and "static" is only the
# landing bundle (GET/HEAD, served by send_from_directory, which refuses
# anything outside landing_dist/assets). "/assets", "/assetsX", a POST to "/" and
# "/terminal/assets/..." resolve to other endpoints or to none, so they stay gated.
PUBLIC_ENDPOINTS = {"index", "static"}


def _auth_enabled():
    return bool(cfg.auth_username)


def _signed_in():
    return not _auth_enabled() or session.get("user") == cfg.auth_username


def _safe_next(target):
    """A same-site path to continue to after signing in, else "/".

    Only a path starting with a single "/" is accepted: no scheme or host, no
    "//" (protocol-relative), no backslashes (browsers read "/\\" as "//") and
    no control characters - so the redirect cannot leave this site.
    """
    if (
        not target
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(char) < 32 or ord(char) == 127 for char in target)
    ):
        return "/"
    return target


STATUS_PROXY_KEY_FILE = "/etc/axioma/status_proxy.key"


def _status_proxy_ok():
    """True only for the admin app's proxy call: loopback peer, no X-Forwarded-For
    and an X-Status-Proxy header equal to the secret in STATUS_PROXY_KEY_FILE. An
    unreadable or empty key file means the header is never accepted."""
    if request.remote_addr != "127.0.0.1" or "X-Forwarded-For" in request.headers:
        return False
    given = request.headers.get("X-Status-Proxy", "")
    try:
        with open(STATUS_PROXY_KEY_FILE) as f:
            secret = f.read().strip()
    except OSError:
        return False
    return bool(secret) and bool(given) and hmac.compare_digest(given.encode(), secret.encode())


@app.before_request
def _require_login():
    path = request.path
    if path in PUBLIC_PATHS or request.endpoint in PUBLIC_ENDPOINTS or _signed_in():
        return None
    if path == "/api/status" and _status_proxy_ok():
        return None
    if path.startswith("/api/"):
        return jsonify(error="login required"), 401
    # Remember where the visitor was headed; the login page sends them back.
    target = path + ("?" + request.query_string.decode("latin-1") if request.query_string else "")
    return redirect(f"{LOGIN_PAGE}?next={quote(target, safe='')}", code=302)


@app.get("/login")
def login_page():
    """The standalone sign-in page; already signed in (or no wall) goes straight on."""
    if _signed_in():
        return redirect(_safe_next(request.args.get("next", "")), code=302)
    return send_from_directory(STATIC_DIR, "login.html")


@app.post("/api/login")
def login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", ""))
    password = str(body.get("password", ""))
    if not _auth_enabled():
        return jsonify(authenticated=True)
    # Compare both fields in constant time, and always both, so the response
    # time does not reveal which one was wrong.
    user_ok = hmac.compare_digest(username.encode(), cfg.auth_username.encode())
    pass_ok = hmac.compare_digest(password.encode(), cfg.auth_password.encode())
    if not (user_ok and pass_ok):
        return jsonify(error="Incorrect username or password"), 401
    session.clear()
    session.permanent = True
    session["user"] = cfg.auth_username
    return jsonify(authenticated=True)


@app.post("/api/logout")
def logout():
    if _auth_enabled():
        session.clear()
    return jsonify(authenticated=False)


@app.get("/api/session")
def session_status():
    return jsonify(authenticated=_signed_in())


def _scale(value):
    return None if value is None else value / cfg.price_scale


def _holding_page():
    """The 'service not available' page, sent with a 503.

    503 rather than 200 so proxies and uptime checks do not treat the holding
    page as a healthy dashboard.
    """
    return send_from_directory(STATIC_DIR, "maintenance.html"), 503


def _symbol_arg():
    value = request.args.get("symbol", "")
    if not SYMBOL_PATTERN.match(value):
        abort(400, "symbol must be a numeric symbol id")
    return value


def _int_arg(name, default, low, high):
    raw = request.args.get(name, str(default))
    if not raw.isdigit():
        abort(400, f"{name} must be a whole number")
    value = int(raw)
    if not low <= value <= high:
        abort(400, f"{name} must be between {low} and {high}")
    return value


@app.get("/")
def index():
    """The product landing page (public, outside the pilot login)."""
    return send_from_directory(cfg.landing_dist, "index.html")


@app.get("/terminal")
def terminal_redirect():
    return redirect("/terminal/", code=301)


@app.get("/terminal/")
def terminal():
    # While we are still working on the terminal, signed-in visitors get the
    # holding page with a 503 here; only this route changes. The landing page,
    # /research/ and /api routes are unaffected by MAINTENANCE_MODE; all but the
    # landing page (this route included) sit behind the pilot login. Flip
    # MAINTENANCE_MODE off in .env and restart to serve the dashboard again.
    if cfg.maintenance:
        return _holding_page()
    return send_from_directory(cfg.terminal_dist, "index.html")


@app.get("/terminal/<path:filename>")
def terminal_file(filename):
    """The terminal's built assets, favicons and app icons."""
    return send_from_directory(cfg.terminal_dist, filename)


@app.get("/research")
def research_redirect():
    return redirect("/research/", code=301)


@app.get("/research/")
def research():
    """The published quant research report (built by research/studies/build_report.py).
    Behind the pilot login, like the terminal; a 404 page until a report is published."""
    if not os.path.exists(os.path.join(cfg.research_dist, "index.html")):
        return ("<!doctype html><title>Research</title><p>No research report has been published yet. "
                "Run <code>research/studies/run_studies.py</code> and "
                "<code>research/studies/build_report.py</code>.</p>"), 404
    return send_from_directory(cfg.research_dist, "index.html")


@app.get("/research/<path:filename>")
def research_file(filename):
    """Report items and their assets (charts, slides, downloadable CSV/JSON).

    A research item is a folder with its own index.html: /research/<item>/ serves
    it and /research/<item> redirects there. safe_join keeps the lookup inside
    the research site."""
    path = safe_join(cfg.research_dist, filename)
    if path and os.path.isdir(path):
        if not filename.endswith("/"):
            return redirect(f"/research/{filename}/", code=301)
        filename = filename + "index.html"
    return send_from_directory(cfg.research_dist, filename)


@app.get("/unavailable")
def unavailable():
    """The holding page at its own path, so it can be previewed even when the
    dashboard is live (/terminal/ only swaps to it under MAINTENANCE_MODE)."""
    return send_from_directory(STATIC_DIR, "maintenance.html")


@app.get("/<any(%s):filename>" % ", ".join(f'"{name}"' for name in LANDING_ICONS))
def landing_icon(filename):
    return send_from_directory(cfg.landing_dist, filename, mimetype=LANDING_ICONS[filename])


@app.get("/api/symbols")
def symbols():
    """The collected instruments, enriched with the broker/symbol mapping.

    The feed is the source of truth for *what is collected*, and it carries the
    same triple the metadata catalogue is keyed on -
    `(broker, ctidTraderAccountId, symbolId)`. The local `symbol_mapping`
    snapshot (from the Fabric `ctrader_metadata` database) is what turns that
    triple into an instrument: its broker name, the standardized name and the
    canonical asset class.

    The join is on the **full triple**, never on `symbolId` alone: a symbol id is
    shared across brokers and means a different instrument on each - the same
    id is `XAUUSD.pro` on one broker and something else on another - so matching
    on the id by itself would mislabel instruments. A collected triple with no
    mapping row still comes through, with null metadata rather than being
    dropped: that is the honest answer for an instrument the catalogue does not
    (yet) describe.
    """
    collected = _ctrader_instruments()

    conn = db.connect(cfg.db_path)
    try:
        mapping = _mapping_by_triple(conn)
    finally:
        conn.close()

    return jsonify([_instrument(row, mapping.get(_triple(row)))
                    for row in collected] + _binance_instruments())


def _binance_instruments():
    """The Binance venue's instruments (a separate broker/account, so they never collide with a cTrader triple)."""
    return bn.instruments() if bn is not None else []


# The only cTrader broker the web app lists (owner decision, 2026-11-22). Other brokers stay in the
# collector and the catalogue; they are simply not offered in the terminal.
CTRADER_BROKER = "icmarketssc"


def _ctrader_instruments():
    """The collected rows of CTRADER_BROKER only (names compared after canonical_broker)."""
    return [row for row in _collected_instruments()
            if canonical_broker(_first(row, "broker")) == CTRADER_BROKER]


def _collected_instruments():
    """The collected (broker, account, symbol) rows from the feed.

    If the feed cannot be reached, fall back to the local catalogue (manual rows
    over the Fabric snapshot) so the instrument list is not empty. Those rows
    carry no `last_seen`, which the UI reads as not live. The failure is logged,
    so an outage is visible in the journal rather than hidden by the fallback.
    """
    try:
        if plat is not None:
            conn = db.connect(cfg.db_path)
            try:
                catalogue = list(_mapping_by_triple(conn))
            finally:
                conn.close()
            return plat.symbols(catalogue)
        return reader.run(queries.symbols(cfg.table))
    except Exception:
        app.logger.warning("feed unreachable; listing instruments from the local catalogue",
                           exc_info=True)
        conn = db.connect(cfg.db_path)
        try:
            catalogue = _mapping_by_triple(conn)
        finally:
            conn.close()
        return [{"broker": row["broker"],
                 "ctidTraderAccountId": row["ctid_trader_account"],
                 "symbolId": row["symbol_id"],
                 "last_seen": None}
                for row in catalogue.values()]


def _triple(row):
    """The join key: broker + account + symbol id, all as text.

    Works on both sides of the join, which name the columns differently: the
    feed (Kusto) says `ctidTraderAccountId` / `symbolId`, the local snapshot says
    `ctid_trader_account` / `symbol_id`. Either spelling is accepted so the two
    produce the same key. Everything is normalised to text, so an integer id on
    one side matches the string on the other, and the broker is normalised
    through `BROKER_ALIASES` so the feed's spelling meets the catalogue's.
    """
    return (
        canonical_broker(_first(row, "broker")),
        _text(_first(row, "ctidTraderAccountId", "ctid_trader_account", "account")),
        _text(_first(row, "symbolId", "symbol_id")),
    )


def canonical_broker(name):
    """A broker's catalogue name for its feed spelling.

    The feed and the catalogue write some brokers differently (`icmarkets` vs
    `icmarketssc`); the catalogue owns identity, so the feed's spelling is mapped
    onto it. A name with no alias is returned as it stands - normalised to text
    but otherwise untouched - so an unknown broker is left to come through
    unmapped rather than being guessed onto a known one.
    """
    text = _text(name)
    if text is None:
        return None
    return BROKER_ALIASES.get(text.strip().lower(), text)


def _first(row, *names):
    for name in names:
        if row.get(name) is not None:
            return row[name]
    return None


def _text(value):
    return None if value is None else str(value)


def _mapping_by_triple(conn):
    """The mapping keyed by (broker, account, symbol id) - the catalogue's key.

    The Fabric snapshot is the base. Hand-maintained `symbol_manual` rows are
    laid over it, so a manual name wins for its triple and survives a re-run of
    the snapshot (which replaces `symbol_mapping` wholesale).
    """
    mapping = {_triple(row): row for row in db.load_symbol_mapping(conn)}
    mapping.update({_triple(row): row for row in db.load_symbol_manual(conn)})
    return mapping


def _binance_pair(account, symbol_id):
    symbol = binance_source.pair_for_ctrader(account, symbol_id) if bn is not None else None
    if symbol is None:
        return None
    return {"broker": binance_source.BROKER, "account": binance_source.ACCOUNT, "symbolId": symbol, "name": symbol}


def _instrument(row, mapped):
    """One `/api/symbols` entry: the collected triple plus whatever the map knows."""
    out = {
        "symbolId": _text(_first(row, "symbolId", "symbol_id")),
        # Provenance: the canonical broker name and the account. Reported from
        # the feed when there is no catalogue row, so an unmapped instrument
        # still shows where it came from.
        "broker": canonical_broker(_first(row, "broker")),
        "account": _text(_first(row, "ctidTraderAccountId", "ctid_trader_account", "account")),
        "name": None,
        "standardizedName": None,
        "assetClass": None,
        # When the feed last ticked for this instrument. A closed market (gold
        # at the weekend) is still listed; the UI shows it as not live.
        "lastSeen": _text(row.get("last_seen")),
        "venue": "ctrader",
        # The Binance instrument this one is compared against (/api/compare), if any.
        "pair": _binance_pair(_text(_first(row, "ctidTraderAccountId", "ctid_trader_account", "account")),
                              _text(_first(row, "symbolId", "symbol_id"))),
    }
    if mapped is not None:
        out["name"] = mapped["symbol_name"]
        # The display name the UI shows; falls back to the broker's own name.
        out["standardizedName"] = mapped["standardized_name"] or mapped["symbol_name"]
        out["assetClass"] = mapped["asset_class"]
    return out


@app.get("/api/asset-classes")
def asset_classes():
    """The canonical asset classes and how many collected instruments are in each.

    Counted over the same collected triples `/api/symbols` serves, so the two
    agree. The canonical order is fixed so the UI does not reshuffle between
    polls; a class with no instruments still appears, with a zero, and anything
    unmapped is reported under its own key rather than being hidden.
    """
    collected = _ctrader_instruments()

    conn = db.connect(cfg.db_path)
    try:
        mapping = _mapping_by_triple(conn)
    finally:
        conn.close()

    names = list(db.ASSET_CLASSES)
    counts = {name: 0 for name in names}
    keys = [(mapping.get(_triple(row)) or {}).get("asset_class") for row in collected]
    keys += [row["assetClass"] for row in _binance_instruments()]
    for key in keys:
        if key not in counts:
            # Unmapped, or a class the map did not recognise (e.g. "Other").
            key = key or db.ASSET_CLASS_UNKNOWN
            counts.setdefault(key, 0)
            if key not in names:
                names.append(key)
        counts[key] += 1

    return jsonify([{"assetClass": name, "count": counts[name]} for name in names])



def _account_arg():
    """The optional trader account that scopes a symbol id to one broker.

    Omitted, queries fall back to the bare symbol id (the old behaviour); the
    UI always sends it, because a symbol id alone is shared across brokers.
    """
    value = request.args.get("account", "")
    if value and not SYMBOL_PATTERN.match(value):
        abort(400, "account must be a numeric ctidTraderAccountId")
    return value or None


def _instrument_args():
    """(symbol, account). The Binance venue (account `usdm`) takes its exchange symbol, checked against the
    venue's whitelist; every other account is a cTrader one (numeric ids)."""
    if bn is not None and binance_source.is_binance(request.args.get("account", "")):
        symbol = request.args.get("symbol", "")
        if not binance_source.valid_symbol(symbol):
            abort(400, "symbol must be one of the Binance venue's symbols")
        return symbol, binance_source.ACCOUNT
    return _symbol_arg(), _account_arg()


def _is_binance(account):
    return bn is not None and binance_source.is_binance(account)


def _binance(load):
    """Run one Binance read and answer it: the payload; `{"na": reason}` (200) when the data does not exist
    here; 503 when no store answers. Headers say which stores served it and why anything is missing."""
    bn.begin()
    try:
        payload = load()
    except binance_source.NotAvailable as exc:
        payload = {"na": exc.reason}
    except binance_source.BinanceError as exc:
        app.logger.warning("Binance read failed", exc_info=True)
        response = jsonify(error=f"Binance data unavailable: {exc}")
        response.status_code = 503
        return response
    response = jsonify(payload)
    used, notes = bn.provenance()
    response.headers["X-Binance-Source"] = used
    if notes:
        response.headers["X-Binance-Note"] = notes[:500]
    return response


def _qdb_window(symbol_id, minutes, account):
    """The (start, end) of the instrument's trailing `minutes` in QuestDB, or None to use Kusto.

    Mirrors queries._window: anchored on the instrument's newest tick, half-open on the left
    (`timestamp > end - minutes and <= end`). Only when the whole window lies inside the QuestDB horizon.
    """
    if qdb is None or not account:
        return None
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=depth_source.QUESTDB_HORIZON_HOURS) + timedelta(minutes=minutes)
    if since > now:
        return None
    try:
        newest = qdb.newest_tick(account, symbol_id, since)
    except depth_source.DepthSourceError:
        app.logger.warning("QuestDB unreachable; reading the window from Kusto", exc_info=True)
        return None
    if newest is None:
        return None
    one = timedelta(microseconds=1)
    return newest - timedelta(minutes=minutes) + one, newest + one


def _raw_series(symbol_id, minutes, account=None, bin_seconds=BIN_SECONDS):
    """Buckets with raw (x PRICE_SCALE) prices: QuestDB/Fabric (platform), else QuestDB with Kusto fallback."""
    if plat is not None:
        return plat.series(account, symbol_id, minutes, bin_seconds) if account else []
    rows = None
    window = _qdb_window(symbol_id, minutes, account)
    if window is not None:
        try:
            rows = qdb.series(account, symbol_id, window[0], window[1], bin_seconds)
        except depth_source.DepthSourceError:
            app.logger.warning("QuestDB series failed; reading from Kusto", exc_info=True)
    if rows is None:
        rows = reader.run(queries.series(cfg.table, symbol_id, minutes, bin_seconds, account))
    return rows


def _series_rows(symbol_id, minutes, account=None, bin_seconds=BIN_SECONDS):
    rows = _raw_series(symbol_id, minutes, account, bin_seconds)
    for row in rows:
        row["best_bid"] = _scale(row["best_bid"])
        row["best_ask"] = _scale(row["best_ask"])
    return rows


@app.get("/api/series")
def series():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 60, 1, 1440)
    bin_seconds = _int_arg("bin_seconds", 10, 1, 3600)
    if _is_binance(account):
        return _binance(lambda: bn.series(symbol_id, minutes, bin_seconds))
    return jsonify(_series_rows(symbol_id, minutes, account, bin_seconds))


@app.get("/api/book")
def book():
    symbol_id, account = _instrument_args()
    if _is_binance(account):
        return _binance(lambda: bn.book(symbol_id))
    if plat is not None:
        one = plat.book(account, symbol_id) if account else None
        rows = [one] if one else []
    else:
        rows = reader.run(queries.latest_book(cfg.table, symbol_id, account))
    if not rows:
        return jsonify(None)

    row = rows[0]
    bids = json.loads(row["bids"]) if row["bids"] else []
    asks = json.loads(row["asks"]) if row["asks"] else []

    return jsonify({
        "timestamp": row["timestamp"],
        "best_bid": _scale(row["best_bid"]),
        "best_ask": _scale(row["best_ask"]),
        "total_bid": row.get("total_bid"),
        "total_ask": row.get("total_ask"),
        "bids": [[_scale(price), volume] for price, volume in bids[:BOOK_LEVELS]],
        "asks": [[_scale(price), volume] for price, volume in asks[:BOOK_LEVELS]],
    })


@app.get("/api/kpis")
def kpis():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    if _is_binance(account):
        return _binance(lambda: analytics.kpis(bn.series(symbol_id, minutes, BIN_SECONDS), BIN_SECONDS))
    return jsonify(analytics.kpis(_series_rows(symbol_id, minutes, account), BIN_SECONDS))


@app.get("/api/spread")
def spread():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    if _is_binance(account):
        return _binance(lambda: analytics.spread(bn.series(symbol_id, minutes, BIN_SECONDS)))
    return jsonify(analytics.spread(_series_rows(symbol_id, minutes, account)))


@app.get("/api/volatility")
def volatility():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    window = _int_arg("window", 30, 2, 1000)
    if _is_binance(account):
        return _binance(lambda: analytics.rolling_volatility(
            bn.series(symbol_id, minutes, BIN_SECONDS), BIN_SECONDS, window))
    return jsonify(analytics.rolling_volatility(
        _series_rows(symbol_id, minutes, account), BIN_SECONDS, window))


@app.get("/api/acf")
def acf():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    max_lag = _int_arg("max_lag", 30, 1, 100)
    if _is_binance(account):
        return _binance(lambda: analytics.autocorrelation(bn.series(symbol_id, minutes, BIN_SECONDS), max_lag))
    return jsonify(analytics.autocorrelation(_series_rows(symbol_id, minutes, account), max_lag))


@app.get("/api/activity")
def activity():
    symbol_id, account = _instrument_args()
    days = _int_arg("days", 1, 1, 30)
    if _is_binance(account):
        return _binance(lambda: bn.activity(symbol_id, days))
    if plat is not None:
        return jsonify(plat.activity(account, symbol_id, days) if account else [])
    return jsonify(reader.run(queries.activity(cfg.table, symbol_id, days, account)))


@app.get("/api/activity-days")
def activity_days():
    """Event count per UTC day - the activity calendar."""
    symbol_id, account = _instrument_args()
    days = _int_arg("days", 42, 1, 120)
    if _is_binance(account):
        return _binance(lambda: bn.activity_days(symbol_id, days))
    if plat is not None:
        rows = plat.activity_days(account, symbol_id, days) if account else []
    else:
        rows = reader.run(queries.activity_days(cfg.table, symbol_id, days, account))
    return jsonify([{"day": str(r["day"])[:10], "events": r["events"]} for r in rows])


@app.get("/api/tick-gaps")
def tick_gaps():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 60, 1, 1440)
    if _is_binance(account):
        return _binance(lambda: bn.tick_gaps(symbol_id, minutes))
    rows = None
    if plat is not None:
        rows = plat.ticks(account, symbol_id, minutes) if account else []
    window = _qdb_window(symbol_id, minutes, account) if rows is None else None
    if window is not None:
        try:
            rows = qdb.ticks(account, symbol_id, window[0], window[1])
        except depth_source.DepthSourceError:
            app.logger.warning("QuestDB ticks failed; reading from Kusto", exc_info=True)
    if rows is None:
        rows = reader.run(queries.tick_times(cfg.table, symbol_id, minutes, account))
    return jsonify(analytics.tick_gaps(rows))


# --- Trade-flow proxies ------------------------------------------------------
# The feed has no trades; these routes serve the closest book-derived stand-in
# (see analytics' "Trade-flow proxies" section). Each payload names its proxy.

@app.get("/api/order-flow")
def order_flow():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    bin_seconds = _int_arg("bin_seconds", 60, 10, 3600)
    if _is_binance(account):
        # Binance has trades: real aggressor-signed quantity, not the tick-rule proxy.
        return _binance(lambda: bn.order_flow(symbol_id, minutes, bin_seconds))
    return jsonify(analytics.order_flow(_series_rows(symbol_id, minutes, account, bin_seconds)))


@app.get("/api/impact")
def impact():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    if _is_binance(account):
        return _binance(lambda: bn.trade_impact(symbol_id, minutes, BIN_SECONDS))
    return jsonify(analytics.burst_impact(
        _series_rows(symbol_id, minutes, account), bin_seconds=BIN_SECONDS))


@app.get("/api/ticks")
def ticks():
    symbol_id, account = _instrument_args()
    limit = _int_arg("limit", 14, 1, 200)
    if _is_binance(account):
        # Trades (aggressor side from Binance's buyer-maker flag) with the prevailing top of book.
        return _binance(lambda: bn.trades(symbol_id, limit))
    if plat is not None:
        rows = plat.recent(account, symbol_id, limit + 1) if account else []
    else:
        rows = reader.run(queries.recent_ticks(cfg.table, symbol_id, limit, account))
    return jsonify(analytics.raw_ticks(rows, cfg.price_scale)[:limit])


# --- Volume-at-price ---------------------------------------------------------

def _vap_scan_minutes():
    """The widest window, so one Kusto scan feeds every lookback."""
    return max(WINDOWS)


def _vap_as_of(rows):
    """The stop a frame is 'as of' - its newest stamp, floored to the 5-min grid.

    Flooring to the grid (not the raw tick time) is what makes two refreshes
    inside one 5-minute slot collapse onto the same row, so record-keeping stays
    one row per stop instead of one per run.
    """
    stamps = [s for s in (analytics._stamp(r) for r in rows) if s is not None]
    if not stamps:
        return datetime.now(timezone.utc).isoformat()

    newest = datetime.fromtimestamp(max(stamps) / 1000, tz=timezone.utc)
    floored = newest.replace(second=0, microsecond=0)
    return floored.replace(
        minute=(floored.minute // REFRESH_MINUTES) * REFRESH_MINUTES
    ).isoformat()


def _compute_vap(symbol_id, account=None):
    """Read the tick frame once, derive every window's profile, and record it.

    Prices come back raw (x PRICE_SCALE) from Kusto, which is exactly what
    `analytics.profiles_by_window` expects - it divides them down itself - so the
    stored bins are in display units and match `/api/series`. The record is
    keyed on `db.instrument_key`, so two brokers sharing an id never collide.
    """
    if plat is not None:     # the same 10 s buckets (raw prices, event counts) as queries.vap_ticks
        rows = _raw_series(symbol_id, _vap_scan_minutes(), account, 10)
    else:
        rows = reader.run(queries.vap_ticks(cfg.table, symbol_id, _vap_scan_minutes(), account))
    profiles = analytics.profiles_by_window(rows, cfg.price_scale, WINDOWS)
    as_of = _vap_as_of(rows)

    conn = db.connect(cfg.db_path)
    try:
        db.save_profiles(conn, db.instrument_key(symbol_id, account), profiles, as_of)
        # `vap_run` is the durable record: never capped here. Only the ladder
        # detail (`vap_level`) is trimmed, on the configured hour window.
        db.prune_runs(conn, keep=cfg.vap_keep_runs)
        db.prune_levels(conn, keep_hours=cfg.vap_level_hours)
    finally:
        conn.close()
    return symbol_id, as_of, profiles


def _vap_payload(symbol_id, window, source, account=None):
    conn = db.connect(cfg.db_path)
    try:
        stored = db.load_profile(conn, db.instrument_key(symbol_id, account), window)
    finally:
        conn.close()
    if stored is None:
        return None
    stored["source"] = source
    return stored


@app.get("/api/volume-at-price")
def volume_at_price():
    symbol_id, account = _instrument_args()
    window = _int_arg("window", max(WINDOWS), min(WINDOWS), max(WINDOWS))
    if window not in WINDOWS:
        abort(400, f"window must be one of {', '.join(map(str, WINDOWS))}")
    refresh = request.args.get("refresh", "") in ("1", "true", "yes")

    if _is_binance(account):
        # Real traded quantity per trade price, computed on request (never written to the vap_run record).
        return _binance(lambda: bn.volume_at_price(symbol_id, window, fresh=refresh))

    if refresh:
        _compute_vap(symbol_id, account)
        return jsonify(_vap_payload(symbol_id, window, "kusto", account))

    stored = _vap_payload(symbol_id, window, "local", account)
    if stored is not None:
        return jsonify(stored)

    # Nothing on record yet (first ever run): derive and store on demand.
    _compute_vap(symbol_id, account)
    return jsonify(_vap_payload(symbol_id, window, "kusto", account))


@app.get("/api/volume-at-price/windows")
def volume_at_price_windows():
    """Every lookback's stored profile for one symbol, newest stop each."""
    symbol_id, account = _instrument_args()
    out = {}
    if _is_binance(account):
        def every_window():
            for minutes in WINDOWS:
                try:
                    out[str(minutes)] = bn.volume_at_price(symbol_id, minutes)
                except binance_source.NotAvailable:
                    pass
            return out
        return _binance(every_window)
    for window in WINDOWS:
        stored = _vap_payload(symbol_id, window, "local", account)
        if stored is not None:
            out[str(window)] = stored
    return jsonify(out)


@app.post("/api/volume-at-price/refresh")
def volume_at_price_refresh():
    """Compute and record every window's profile for the symbol.

    Called by the scheduled refresh (cron) and by the terminal on demand."""
    symbol_id, account = _instrument_args()
    if _is_binance(account):
        return _binance(lambda: _binance_vap_refresh(symbol_id, account))
    _, as_of, profiles = _compute_vap(symbol_id, account)
    return jsonify({
        "symbol": symbol_id,
        "account": account,
        "as_of": as_of,
        "windows": {
            str(w): {"poc": p["poc"], "value_area": p["value_area"],
                     "total_volume": p["total_volume"], "bins": len(p["bins"])}
            for w, p in profiles.items()
        },
    })


def _binance_vap_refresh(symbol_id, account):
    """The Run button on a Binance instrument: recompute every window from QuestDB/Fabric (nothing is stored)."""
    profiles = {w: bn.volume_at_price(symbol_id, w, fresh=True) for w in WINDOWS}
    return {
        "symbol": symbol_id,
        "account": account,
        "as_of": max(p["as_of"] for p in profiles.values()),
        "windows": {str(w): {"poc": p["poc"], "value_area": p["value_area"],
                             "total_volume": p["total_volume"], "bins": len(p["bins"])}
                    for w, p in profiles.items()},
    }


# --- Cross-venue comparison ----------------------------------------------------
#
# GET /api/compare?symbol=..&account=..&minutes=..: a Binance perpetual against the cTrader instrument it is
# paired with (binance_source.PAIRS), either side selectable. Both mids per 10 s bucket on one time axis and the
# basis in bp, Binance mid / cTrader mid - 1. The window is the cTrader instrument's trailing `minutes` (read through
# the current cTrader source path, `_series_rows`: Kusto, or QuestDB ct_depth when switched on); the Binance side is
# read over exactly that range, so a closed cTrader market (gold at the weekend) compares its last session. When the
# cTrader side has nothing, the Binance window stands alone (basis null). Funding: the bn_mark_price row at the end.

def _compare(symbol_id, account, minutes):
    if binance_source.is_binance(account):
        bn_symbol = symbol_id
    else:
        bn_symbol = binance_source.pair_for_ctrader(account, symbol_id)
    pair = binance_source.PAIRS.get(bn_symbol) if bn_symbol else None
    if pair is None:
        raise binance_source.NotAvailable("n/a: no Binance / cTrader pair is mapped for this instrument")
    ct_broker, ct_account, ct_symbol, ct_name = pair

    ct_rows, ct_error = [], None
    try:
        ct_rows = _series_rows(ct_symbol, minutes, ct_account)
    except Exception as exc:  # noqa: BLE001 - the Binance side is still worth showing
        app.logger.warning("cTrader series for the comparison failed", exc_info=True)
        ct_error = f"cTrader feed unavailable ({type(exc).__name__})"
    stamps = [depth_source._utc(r["bucket"]) for r in ct_rows if r.get("bucket")]
    if stamps:
        start, end = min(stamps), max(stamps) + timedelta(seconds=BIN_SECONDS)
        bn_rows = bn.series_range(bn_symbol, start, end, BIN_SECONDS)
    else:
        bn_rows = bn.series(bn_symbol, minutes, BIN_SECONDS)
        end = depth_source._utc(bn_rows[-1]["bucket"]) + timedelta(seconds=BIN_SECONDS) if bn_rows else None
    points, summary = binance_source.basis(bn_rows, ct_rows)
    funding = bn.mark(bn_symbol, end) if end is not None else None
    return {
        "binance": {"broker": binance_source.BROKER, "account": binance_source.ACCOUNT, "symbolId": bn_symbol,
                    "name": bn_symbol, "venue": binance_source.VENUE_LABEL},
        "ctrader": {"broker": ct_broker, "account": ct_account, "symbolId": ct_symbol, "name": ct_name,
                    "error": ct_error},
        "bin_seconds": BIN_SECONDS,
        "definition": "basis_bp = (binance_mid / ctrader_mid - 1) * 10000, per 10 s bucket (last quote)",
        "series": points,
        "basis": summary,
        "funding": funding,
    }


@app.get("/api/compare")
def compare():
    symbol_id, account = _instrument_args()
    minutes = _int_arg("minutes", 240, 1, 1440)
    if bn is None:
        return jsonify(na="n/a: the Binance venue is switched off (WEBAPP_BINANCE=0)")
    return _binance(lambda: _compare(symbol_id, account, minutes))


# --- System status -------------------------------------------------------------
#
# GET /api/status (JSON): is the data pipeline healthy? The page lives in the admin
# app (/admin/status), which fetches this over localhost with the X-Status-Proxy
# secret (see _status_proxy_ok); otherwise it sits behind the login wall like every
# other route (deny by default - it is deliberately NOT in PUBLIC_PATHS). The collection lives in status.py; this
# only wires it to the app's Kusto reader, record store and symbol catalogue,
# and caches the payload so several viewers cause one collection per ~10 s per
# gunicorn worker. Read-only: there are no start/stop/restart actions.

_status_cache = system_status.StatusCache()
# Environment variables whose values must never appear in the payload.
_SECRET_ENV = re.compile(r"SECRET|PASSWORD|TOKEN|KEY|CREDENTIAL", re.I)


def _status_symbol_names():
    """{(broker, account, symbol id): display name} from the local catalogue,
    read through a read-only connection (manual rows over the Fabric snapshot)."""
    uri = "file:" + quote(os.path.abspath(cfg.db_path)) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        mapping = _mapping_by_triple(conn)
    finally:
        conn.close()
    return {triple: row["standardized_name"] or row["symbol_name"] for triple, row in mapping.items()}


def _status_secrets():
    values = [cfg.auth_password, cfg.secret_key]
    values += [v for k, v in os.environ.items() if _SECRET_ENV.search(k)]
    return [v for v in values if v]


def _collect_status():
    sources = system_status.default_sources(
        kusto=None if plat is not None else reader.run, kql_table=cfg.table, kql_database=cfg.database,
        app_db=cfg.db_path, symbol_names=_status_symbol_names, broker=canonical_broker,
        reports_dir=cfg.analytics_dir, streams_source="questdb" if plat is not None else "kql")
    try:
        payload = system_status.collect(sources)
    except Exception as exc:  # collect() should not raise; never 500 the status page
        app.logger.warning("status collection failed", exc_info=True)
        payload = system_status.failure_payload(datetime.now(timezone.utc).timestamp(), exc)
    return system_status.scrub(payload, _status_secrets())


@app.get("/api/status")
def status_api():
    """Collectors, autotraders, KQL, cron and app units; see README "System status"."""
    try:
        payload = _status_cache.get(_collect_status)
    except Exception as exc:
        app.logger.warning("status endpoint failed", exc_info=True)
        payload = system_status.failure_payload(datetime.now(timezone.utc).timestamp(), exc)
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


# --- Daily trade analytics -----------------------------------------------------
#
# GET /analytics/ (page), GET /api/analytics (instances + their index.json) and
# GET /api/analytics/<instance>/<YYYY-MM-DD> (one day report): the executed-trades
# reports `autotrade trades-report` writes under cfg.analytics_dir (ANALYTICS_DIR).
# Behind the login wall like every other route (not in PUBLIC_PATHS). Read-only;
# trade_reports.py validates both path parts, so no request text reaches a path
# unchecked.

def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/analytics/")
def analytics_page():
    """The trade analytics page (self-contained; reads /api/analytics)."""
    return _no_store(send_from_directory(STATIC_DIR, "analytics.html"))


@app.get("/api/analytics")
def analytics_api():
    """Every instance present under the reports dir with its index.json (empty list when there is none)."""
    return _no_store(jsonify(trade_reports.overview(cfg.analytics_dir)))


@app.get("/api/analytics/<instance>/<day>")
def analytics_day_api(instance, day):
    """One day report of one instance."""
    if not trade_reports.INSTANCE_RE.fullmatch(instance) or not trade_reports.valid_day(day):
        return _no_store(jsonify(error="bad instance or date")), 400
    try:
        payload = trade_reports.day_report(cfg.analytics_dir, instance, day)
    except trade_reports.NotFound:
        return _no_store(jsonify(error="not found")), 404
    return _no_store(jsonify(payload))


if __name__ == "__main__":
    # Bound to localhost only. The whole site is behind the pilot login, but keep the
    # socket local anyway and let the reverse proxy front it.
    app.run(host="127.0.0.1", port=5000, debug=False)
