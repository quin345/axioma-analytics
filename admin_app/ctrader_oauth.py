"""cTrader OAuth helpers (flows as in data-mining-project/src/ctrader_open_api/auth.py).

The HTTP client is injectable (default `requests`); the token endpoint is called with GET, as there.
Nothing here ever puts a token or the client secret into an exception message.
"""
from __future__ import annotations

from urllib.parse import urlencode

# From ctrader_open_api/endpoints.py (EndPoints.AUTH_URI / TOKEN_URI).
AUTH_URI = "https://openapi.ctrader.com/apps/auth"
TOKEN_URI = "https://openapi.ctrader.com/apps/token"
SCOPE = "trading"
# Fixed in code, never taken from a request.
REDIRECT_URIS = {
    "collector": "https://admin.axiomanalytics.info/data-collector/callback",
    "autotrade": "https://admin.axiomanalytics.info/auto-trade/callback",
}
APP_CREDS_PATH = "/etc/axioma/ctrader-app.env"
HTTP_TIMEOUT_S = 15


class OAuthError(Exception):
    """Generic failure; message never contains secrets."""


def load_app_creds(path: str = APP_CREDS_PATH) -> dict:
    vals = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip("'\"")
    cid, sec = vals.get("CTRADER_APP_CLIENT_ID"), vals.get("CTRADER_APP_CLIENT_SECRET")
    if not cid or not sec:
        raise OAuthError("app credentials incomplete")
    return {"client_id": cid, "client_secret": sec}


def auth_uri(consumer: str, client_id: str, state: str) -> str:
    q = urlencode({"client_id": client_id, "redirect_uri": REDIRECT_URIS[consumer],
                   "scope": SCOPE, "state": state})
    return f"{AUTH_URI}?{q}"


def _default_http():
    import requests
    return requests


def _call(http, params: dict) -> dict:
    http = http or _default_http()
    try:
        r = http.get(TOKEN_URI, params=params, timeout=HTTP_TIMEOUT_S)
        return r.json()
    except Exception as e:  # class name only: the exception text may echo the request
        raise OAuthError(f"token request failed: {type(e).__name__}") from None


def validate(resp) -> dict:
    if not isinstance(resp, dict):
        raise OAuthError("invalid token response")
    try:
        ok = bool(resp.get("accessToken")) and bool(resp.get("refreshToken")) and float(resp.get("expiresIn") or 0) > 0
    except (TypeError, ValueError):
        ok = False
    if not ok:
        raise OAuthError("invalid token response")
    return resp


def exchange_code(http, creds: dict, consumer: str, code: str) -> dict:
    return validate(_call(http, {"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": REDIRECT_URIS[consumer],
                                 "client_id": creds["client_id"], "client_secret": creds["client_secret"]}))


def refresh(http, creds: dict, refresh_token: str) -> dict:
    return validate(_call(http, {"grant_type": "refresh_token", "refresh_token": refresh_token,
                                 "client_id": creds["client_id"], "client_secret": creds["client_secret"]}))
