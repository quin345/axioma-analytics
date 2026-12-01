"""Binance Dual Investment product ranking by APR (read-only; public REST, no API key, never subscribes or orders).

GET /sapi/v1/dci/product/list (weight 1) is queried for every spot pair of the universe, both option types and both
coin orientations (the spec reads exercisedCoin / investCoin per product type, so both orientations are asked instead of
guessing). Every page of a query is read (pageSize 100, pageIndex 1, 2, ... until a short page or `total`). Listings are deduplicated by id; only canPurchase listings are ranked, by apr descending, ties by settleDate
ascending.

APR unit: assumed to be a decimal fraction (0.12 = 12 %) and shown as a percent (apr * 100, 2 decimals). It could not
be verified in the sandbox; the endpoint answers -2014 without a key and needs a signed request.

The request is signed (timestamp + HMAC-SHA256 signature, key in X-MBX-APIKEY); credentials come
from the environment or the main checkout's .env and are never logged. A failing request (non-200, or a body with a negative "code") is counted, never fatal. HTTP 429/418 stops the run
early and marks it partial. The run also stops when the time budget is used up (partial: pairs done / total)."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import requests

BASE = "https://api.binance.com"
EXCHANGE_INFO = "/api/v3/exchangeInfo"
PRODUCT_LIST = "/sapi/v1/dci/product/list"
DEFAULT_QUOTES = ("USDT", "USDC", "FDUSD", "BTC", "ETH", "BNB")
DEFAULT_BUDGET_S = 60.0
WORKERS = 4
PAGE_SIZE = 100
REQUEST_TIMEOUT_S = 10
MAX_PAGES = 100  # safety bound per query (100 x 100 listings)
SHOW_TOP = 10  # default rows on the admin page
SHOW_TOP_MAX = 100  # rows with show=top100
ENV_FILE = "/root/axioma-analytics/.env"  # read-only fallback; only the two names below are parsed
KEY_VAR, SECRET_VAR = "BINANCE_API_KEY", "BINANCE_API_SECRET"


class CredentialsError(Exception):
    """BINANCE_API_KEY / BINANCE_API_SECRET missing (the message never contains a value)."""


def load_credentials(environ=None, env_file: str = ENV_FILE) -> tuple[str, str]:
    """(key, secret) from the environment first, else from env_file (only those two names are read)."""
    env = os.environ if environ is None else environ
    vals = {k: (env.get(k) or "").strip() for k in (KEY_VAR, SECRET_VAR)}
    if not all(vals.values()):
        try:
            with open(env_file) as f:
                for line in f:
                    k, sep, v = line.strip().partition("=")
                    k = k.removeprefix("export ").strip()
                    if sep and k in vals and not vals[k]:
                        vals[k] = v.strip().strip("'\"")
        except OSError:
            pass
    missing = [k for k in (KEY_VAR, SECRET_VAR) if not vals[k]]
    if missing:
        raise CredentialsError(f"missing {', '.join(missing)} (environment or {env_file}); "
                               "the product list needs a signed request, not calling unsigned")
    return vals[KEY_VAR], vals[SECRET_VAR]


def sign_query(params: dict, secret: str) -> str:
    """Query string in the order of params, plus signature = HMAC-SHA256 hex of that exact string."""
    qs = urlencode(params)
    return qs + "&signature=" + hmac.new(secret.encode(), qs.encode(), hashlib.sha256).hexdigest()


def signed_getter(key: str, secret: str, now_ms=lambda: int(time.time() * 1000), send=None):
    """Getter that signs product-list requests (timestamp, signature, X-MBX-APIKEY header); other URLs go unsigned.
    `send(url, headers)` -> (status, body) is the transport (default: requests)."""
    def default_send(url, headers):
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_S)
        try:
            body = r.json()
        except ValueError:
            body = None
        return r.status_code, body

    def get(url, params=None):
        if not url.endswith(PRODUCT_LIST):
            return http_get(url, params)
        full = url + "?" + sign_query(dict(params or {}, timestamp=now_ms()), secret)
        return (send or default_send)(full, {"X-MBX-APIKEY": key})
    return get


class RateLimited(Exception):
    """HTTP 429 or 418: stop the run early."""


class BudgetExhausted(Exception):
    """The time budget ran out between two pages of one query."""


def http_get(url: str, params: dict | None = None):
    """Default getter: returns (status_code, parsed JSON or None)."""
    r = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_S)
    try:
        body = r.json()
    except ValueError:
        body = None
    return r.status_code, body


def build_universe(exchange_info: dict, quotes=DEFAULT_QUOTES) -> list[tuple[str, str]]:
    """(base, quote) of every TRADING spot symbol whose quote asset is in `quotes`, sorted, unique."""
    qs = {q.upper() for q in quotes}
    out = set()
    for s in exchange_info.get("symbols", []):
        if s.get("status") == "TRADING" and s.get("quoteAsset") in qs and s.get("baseAsset"):
            out.add((s["baseAsset"], s["quoteAsset"]))
    return sorted(out)


def queries_for(pair: tuple[str, str], types=(), invest=(), target=()) -> list[dict]:
    """The product queries of a pair that can match the selections: CALL and PUT, each with both coin orientations
    (exercisedCoin, investCoin) = (base, quote) and (quote, base). `types`, `invest` (investCoin) and `target`
    (exercisedCoin) restrict them; an empty selection allows everything."""
    base, quote = pair
    return [dict(optionType=o, exercisedCoin=e, investCoin=i)
            for o in ("CALL", "PUT") if not types or o in types
            for e, i in ((base, quote), (quote, base))
            if (not invest or i in invest) and (not target or e in target)]


def fetch_listings(query: dict, get=http_get, base_url: str = BASE, stop=lambda: False) -> list[dict]:
    """All listings of one query: pageSize 100, pageIndex 1, 2, ... until a page is shorter than 100, empty, or the
    collected count reaches the response `total`. `stop()` is checked before every page (raises BudgetExhausted).
    Raises RateLimited on 429/418 and RuntimeError on any other failed request."""
    got: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        if stop():
            raise BudgetExhausted()
        status, body = get(base_url + PRODUCT_LIST, dict(query, pageSize=PAGE_SIZE, pageIndex=page))
        if status in (429, 418):
            raise RateLimited(status)
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"http {status}")
        code = body.get("code")
        if isinstance(code, (int, float)) and code < 0:
            raise RuntimeError(f"code {code}: {body.get('msg')}")
        items = body.get("list") or []
        got.extend(items)
        if len(items) < PAGE_SIZE or len(got) >= int(body.get("total") or 0):
            break
    return got


def _utc(ms, fmt="%Y-%m-%d %H:%M") -> str:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime(fmt)


def rank(listings: list[dict]) -> tuple[list[dict], int]:
    """Deduplicate by id, keep canPurchase listings, sort by apr desc then settleDate asc.
    Returns (rows, excluded_not_purchasable)."""
    seen: dict = {}
    for x in listings:
        seen.setdefault(x.get("id"), x)
    keep, excluded = [], 0
    for x in seen.values():
        if x.get("canPurchase") is not True:
            excluded += 1
            continue
        try:
            apr = float(x["apr"])
        except (KeyError, TypeError, ValueError):
            excluded += 1
            continue
        keep.append((apr, x))
    keep.sort(key=lambda t: (-t[0], int(t[1].get("settleDate") or 0)))
    rows = []
    for n, (apr, x) in enumerate(keep, 1):
        rows.append(dict(rank=n, optionType=x.get("optionType"), investCoin=x.get("investCoin"),
                         exercisedCoin=x.get("exercisedCoin"), strikePrice=x.get("strikePrice"),
                         apr_pct=round(apr * 100, 2), duration_days=x.get("duration"),
                         settle_utc=_utc(x["settleDate"]) if x.get("settleDate") else "",
                         minAmount=x.get("minAmount"), maxAmount=x.get("maxAmount"),
                         purchaseEnd_utc=_utc(x["purchaseEndTime"]) if x.get("purchaseEndTime") else "",
                         id=x.get("id")))
    return rows, excluded


def _strike_key(v):
    """Strike as a number (so "1705" and "1705.00" are the same); an unparsable one stays a string."""
    try:
        return Decimal(str(v)).normalize()
    except (InvalidOperation, ValueError):
        return str(v)


def dedupe_strikes(rows: list[dict]) -> tuple[list[dict], int]:
    """One row per (optionType, investCoin, exercisedCoin, strike): the highest APR, ties by earlier settle date,
    then lower id. The expiry is not part of the key, so the same strike on another expiry is collapsed too (intended).
    Works on ranked rows (apr_pct is rounded to 2 decimals, settle_utc to the minute), and re-numbers the rank over
    the result. Returns (rows, removed)."""
    best: dict = {}
    for r in rows:
        k = (r["optionType"], r["investCoin"], r["exercisedCoin"], _strike_key(r["strikePrice"]))
        rank = (-r["apr_pct"], r["settle_utc"], str(r["id"]))
        if k not in best or rank < best[k][0]:
            best[k] = (rank, r)
    kept = sorted((v for v in best.values()), key=lambda v: v[0])
    return [dict(v[1], rank=n) for n, v in enumerate(kept, 1)], len(rows) - len(kept)


def refresh(quotes=DEFAULT_QUOTES, budget_s: float = DEFAULT_BUDGET_S, get=None, clock=time.monotonic,
            base_url: str = BASE, workers: int = WORKERS, types=(), invest=(), target=()) -> dict:
    """One refresh: every page of one query per (pair, type, orientation) that can match the selections `types` (CALL|PUT),
    `invest` (investCoin) and `target` (exercisedCoin); an empty selection allows all. pairs_total counts the pairs
    with at least one such request. Returns generated_utc, universe_coins (every coin of the universe),
    partial, pairs_total, pairs_done, failures, excluded_not_purchasable and the ranked rows."""
    if get is None:
        get = signed_getter(*load_credentials())  # raises CredentialsError before any request
    t0 = clock()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    result = dict(generated_utc=now, partial=False, pairs_total=0, pairs_done=0, failures=0,
                  excluded_not_purchasable=0, universe_coins=[], listings_total=0, failure_messages={}, rows=[])
    status, info = get(base_url + EXCHANGE_INFO, None)
    if status != 200 or not isinstance(info, dict):
        result.update(partial=True, failures=1)
        return result
    pairs = build_universe(info, quotes)
    result["universe_coins"] = sorted({c for p in pairs for c in p})
    pairs = [p for p in pairs if queries_for(p, types, invest, target)]
    result["pairs_total"] = len(pairs)
    stop = threading.Event()
    lock = threading.Lock()
    out = dict(done=0, failures=0, listings=[], msgs=Counter())

    def out_of_time() -> bool:
        if stop.is_set() or clock() - t0 >= budget_s:
            stop.set()
        return stop.is_set()

    def work(pair):
        found, fails = [], 0
        for q in queries_for(pair, types, invest, target):
            if out_of_time():
                return  # pair left unfinished: not counted as done
            try:
                found.extend(fetch_listings(q, get, base_url, out_of_time))
            except (RateLimited, BudgetExhausted):
                stop.set()
                return
            except Exception as e:
                fails += 1
                with lock:
                    out["msgs"][str(e)[:120]] += 1
        with lock:
            out["done"] += 1
            out["failures"] += fails
            out["listings"].extend(found)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, pairs))
    rows, excluded = rank(out["listings"])
    result.update(partial=stop.is_set() or out["done"] < len(pairs), pairs_done=out["done"],
                  failures=out["failures"], excluded_not_purchasable=excluded, rows=rows,
                  listings_total=len({x.get("id") for x in out["listings"]}),
                  failure_messages=dict(out["msgs"].most_common(5)))
    return result


COLUMNS = (("rank", "#"), ("optionType", "type"), ("investCoin", "invest"), ("exercisedCoin", "target"),
           ("strikePrice", "strike"), ("apr_pct", "apr %"), ("duration_days", "days"), ("settle_utc", "settle UTC"),
           ("minAmount", "min"), ("maxAmount", "max"), ("purchaseEnd_utc", "purchase end UTC"), ("id", "id"))


def format_table(result: dict, top: int | None = None) -> str:
    rows = result["rows"][:top] if top else result["rows"]
    head = (f"generated {result['generated_utc']} UTC | partial={result['partial']} | pairs "
            f"{result['pairs_done']}/{result['pairs_total']} | failures={result['failures']} | "
            f"not purchasable={result['excluded_not_purchasable']}")
    cells = [[h for _, h in COLUMNS]] + [[str(r.get(k, "")) for k, _ in COLUMNS] for r in rows]
    w = [max(len(c[i]) for c in cells) for i in range(len(COLUMNS))]
    lines = ["  ".join(c.ljust(w[i]) for i, c in enumerate(row)).rstrip() for row in cells]
    return "\n".join([head] + lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m admin_app.dual_investment", description=__doc__.split("\n")[0])
    ap.add_argument("--quotes", default=",".join(DEFAULT_QUOTES), help="comma separated quote assets")
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S, help="time budget in seconds")
    ap.add_argument("--top", type=int, default=None, help="show only the best N rows")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    a = ap.parse_args(argv)
    try:
        res = refresh([q for q in a.quotes.split(",") if q], a.budget)
    except CredentialsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.top:
        res = dict(res, rows=res["rows"][:a.top])
    print(json.dumps(res, indent=1) if a.json else format_table(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
