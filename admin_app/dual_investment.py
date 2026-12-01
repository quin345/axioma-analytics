"""Binance Dual Investment product ranking by APR (read-only; public REST, no API key, never subscribes or orders).

GET /sapi/v1/dci/product/list (weight 1) is queried for every spot pair of the universe, both option types and both
coin orientations (the spec reads exercisedCoin / investCoin per product type, so both orientations are asked instead of
guessing). Listings are deduplicated by id; only canPurchase listings are ranked, by apr descending, ties by settleDate
ascending.

APR unit: assumed to be a decimal fraction (0.12 = 12 %) and shown as a percent (apr * 100, 2 decimals). It could not
be verified against a real value: when this was written the endpoint answered {"code":-2014,"msg":"API-key format
invalid."} without an API key, so every product request counts as a failure until Binance serves it keyless.

A failing request (non-200, or a body with a negative "code") is counted, never fatal. HTTP 429/418 stops the run
early and marks it partial. The run also stops when the time budget is used up (partial: pairs done / total)."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

BASE = "https://api.binance.com"
EXCHANGE_INFO = "/api/v3/exchangeInfo"
PRODUCT_LIST = "/sapi/v1/dci/product/list"
DEFAULT_QUOTES = ("USDT", "USDC", "FDUSD", "BTC", "ETH", "BNB")
DEFAULT_BUDGET_S = 60.0
WORKERS = 4
PAGE_SIZE = 100
REQUEST_TIMEOUT_S = 10
MAX_PAGES = 50  # safety bound per query


class RateLimited(Exception):
    """HTTP 429 or 418: stop the run early."""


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


def queries_for(pair: tuple[str, str]) -> list[dict]:
    """The four product queries of a pair: CALL and PUT, each with both coin orientations."""
    base, quote = pair
    return [dict(optionType=o, exercisedCoin=e, investCoin=i)
            for o in ("CALL", "PUT") for e, i in ((base, quote), (quote, base))]


def fetch_listings(query: dict, get=http_get, base_url: str = BASE) -> list[dict]:
    """All listings of one query, paginated until `total` is reached or a page is empty.
    Raises RateLimited on 429/418 and RuntimeError on any other failed request."""
    got: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        status, body = get(base_url + PRODUCT_LIST, dict(query, pageSize=PAGE_SIZE, pageIndex=page))
        if status in (429, 418):
            raise RateLimited(status)
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"http {status}")
        code = body.get("code")
        if isinstance(code, (int, float)) and code < 0:
            raise RuntimeError(f"code {code}: {body.get('msg')}")
        items = body.get("list") or []
        if not items:
            break
        got.extend(items)
        if len(got) >= int(body.get("total") or 0):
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


def refresh(quotes=DEFAULT_QUOTES, budget_s: float = DEFAULT_BUDGET_S, get=http_get, clock=time.monotonic,
            base_url: str = BASE, workers: int = WORKERS) -> dict:
    """One full refresh. Returns generated_utc, partial, pairs_total, pairs_done, failures,
    excluded_not_purchasable and the ranked rows."""
    t0 = clock()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    result = dict(generated_utc=now, partial=False, pairs_total=0, pairs_done=0, failures=0,
                  excluded_not_purchasable=0, rows=[])
    status, info = get(base_url + EXCHANGE_INFO, None)
    if status != 200 or not isinstance(info, dict):
        result.update(partial=True, failures=1)
        return result
    pairs = build_universe(info, quotes)
    result["pairs_total"] = len(pairs)
    stop = threading.Event()
    lock = threading.Lock()
    out = dict(done=0, failures=0, listings=[])

    def out_of_time() -> bool:
        if stop.is_set() or clock() - t0 >= budget_s:
            stop.set()
        return stop.is_set()

    def work(pair):
        found, fails = [], 0
        for q in queries_for(pair):
            if out_of_time():
                return  # pair left unfinished: not counted as done
            try:
                found.extend(fetch_listings(q, get, base_url))
            except RateLimited:
                stop.set()
                return
            except Exception:
                fails += 1
        with lock:
            out["done"] += 1
            out["failures"] += fails
            out["listings"].extend(found)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, pairs))
    rows, excluded = rank(out["listings"])
    result.update(partial=stop.is_set() or out["done"] < len(pairs), pairs_done=out["done"],
                  failures=out["failures"], excluded_not_purchasable=excluded, rows=rows)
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
    res = refresh([q for q in a.quotes.split(",") if q], a.budget)
    if a.top:
        res = dict(res, rows=res["rows"][:a.top])
    print(json.dumps(res, indent=1) if a.json else format_table(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
