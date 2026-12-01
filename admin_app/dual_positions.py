"""Binance Dual Investment positions of this account (read-only; signed GET /sapi/v1/dci/product/positions).

Reads every position (pageSize 100, pageIndex 1, 2, ... until a short page or `total`), normalises it, and summarises
it for the admin dashboard. Nothing here subscribes, settles or transfers.

Units: `apr` in the positions endpoint is taken as an annual percentage (2.589 = 2.589 % p.a.). That is an assumption
from the magnitudes seen on this account; it is not confirmed against a settled payout. The interest figures derived
from it are therefore labelled as estimates. The positions list does not carry the settlement outcome (exercised or
returned in USDT, actual payout), so the dashboard does not claim one.

Credentials come from dual_investment.load_credentials() (environment or the main checkout's .env) and are never logged."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import requests

from admin_app import dual_investment as di

POSITIONS = "/sapi/v1/dci/product/positions"
PAGE_SIZE = 100
MAX_PAGES = 50
REQUEST_TIMEOUT_S = 10


class PositionsError(Exception):
    """Binance answered with an error, or the request failed. The message never contains a credential."""


def _utc(ms, fmt="%Y-%m-%d %H:%M") -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime(fmt)
    except (TypeError, ValueError, OSError):
        return ""


def _num(v):
    try:
        d = Decimal(str(v))
        return float(d) if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def signed_get(key: str, secret: str, base_url: str = di.BASE, now_ms=lambda: int(time.time() * 1000), send=None):
    """Getter for positions: signs the query (timestamp, HMAC-SHA256) and sends X-MBX-APIKEY. `send(url, headers)`
    -> (status, body) is the transport (default: requests)."""
    def default_send(url, headers):
        r = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_S)
        try:
            body = r.json()
        except ValueError:
            body = None
        return r.status_code, body

    def get(path: str, params: dict):
        full = base_url + path + "?" + di.sign_query(dict(params, timestamp=now_ms(), recvWindow=10000), secret)
        return (send or default_send)(full, {"X-MBX-APIKEY": key})
    return get


def fetch_positions(get) -> list[dict]:
    """All raw position rows: pages of PAGE_SIZE until a short page, an empty page, or `total` is reached."""
    got: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        status, body = get(POSITIONS, dict(pageSize=PAGE_SIZE, pageIndex=page))
        if status != 200 or not isinstance(body, dict):
            raise PositionsError(f"http {status}")
        code = body.get("code")
        if isinstance(code, (int, float)) and code < 0:
            raise PositionsError(f"code {code}: {body.get('msg')}")
        items = body.get("list") or []
        got.extend(items)
        if len(items) < PAGE_SIZE or len(got) >= int(body.get("total") or 0):
            break
    return got


def normalise(raw: dict) -> dict:
    """One dashboard row from one raw position. Interest is an estimate: amount x APR x days / 365."""
    amount = _num(raw.get("subscriptionAmount"))
    apr = _num(raw.get("apr"))
    days = raw.get("duration")
    est = amount * apr / 100 * days / 365 if None not in (amount, apr) and isinstance(days, int) else None
    return dict(id=str(raw.get("id", "")), status=raw.get("purchaseStatus") or "",
                optionType=raw.get("optionType") or "", investCoin=raw.get("investCoin") or "",
                exercisedCoin=raw.get("exercisedCoin") or "", strike=raw.get("strikePrice") or "",
                amount=amount, apr_pct=apr, duration_days=days if isinstance(days, int) else None,
                est_interest=est, subscription_utc=_utc(raw.get("subscriptionTime")),
                purchase_end_utc=_utc(raw.get("purchaseEndTime")), settle_utc=_utc(raw.get("settleDate"), "%Y-%m-%d"),
                settle_ms=int(raw["settleDate"]) if str(raw.get("settleDate", "")).isdigit() else 0)


ACTIVE = ("PURCHASE_SUCCESS",)
SETTLED = ("SETTLED",)


def summarise(rows: list[dict]) -> dict:
    """Totals: counts and amounts by status and coin, estimated interest, amount-weighted APR of all positions."""
    by_status: dict[str, int] = {}
    by_target: dict[str, float] = {}
    by_invest: dict[str, float] = {}
    total = active = settled = est = w_apr = w_amt = 0.0
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        amt = r["amount"] or 0.0
        by_invest[r["investCoin"]] = by_invest.get(r["investCoin"], 0.0) + amt
        by_target[r["exercisedCoin"]] = by_target.get(r["exercisedCoin"], 0.0) + amt
        total += amt
        if r["status"] in ACTIVE:
            active += amt
        if r["status"] in SETTLED:
            settled += amt
        if r["est_interest"] is not None:
            est += r["est_interest"]
        if r["apr_pct"] is not None and amt:
            w_apr += r["apr_pct"] * amt
            w_amt += amt
    return dict(count=len(rows), by_status=by_status, invested_total=round(total, 8),
                invested_active=round(active, 8), invested_settled=round(settled, 8),
                by_target={k: round(v, 8) for k, v in sorted(by_target.items())},
                by_invest={k: round(v, 8) for k, v in sorted(by_invest.items())},
                est_interest=round(est, 8), weighted_apr_pct=round(w_apr / w_amt, 4) if w_amt else None)


def refresh(get=None) -> dict:
    """One read of all positions. Raises PositionsError (Binance error / request failure) or
    dual_investment.CredentialsError (no key) before any data is returned."""
    if get is None:
        get = signed_get(*di.load_credentials())
    rows = [normalise(x) for x in fetch_positions(get)]
    rows.sort(key=lambda r: (r["status"] != "PURCHASE_SUCCESS", r["settle_ms"], r["id"]))
    return dict(generated_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), rows=rows,
                summary=summarise(rows))
