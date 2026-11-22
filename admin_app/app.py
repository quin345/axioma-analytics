"""Admin Flask app (host admin.axiomanalytics.info, gunicorn on 127.0.0.1:8100).

Everything except /admin/login needs an admin session. No token value is ever rendered or logged.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
import socket
import time
from datetime import datetime, timezone
from functools import wraps

from flask import (Flask, abort, jsonify, redirect, render_template_string, request, send_from_directory,
                   session, url_for)

from . import auth, ctrader_oauth, token_store

log = logging.getLogger("axioma_admin")
STATE_MAX_AGE_S = 600
ROUTE_PREFIX = {"collector": "/data-collector", "autotrade": "/auto-trade"}
LABEL = {"collector": "collector", "autotrade": "autotrade"}
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATUS_UPSTREAM = "http://127.0.0.1:8000/api/status"
STATUS_TIMEOUT_S = 10

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin</title>
<body style="font-family:sans-serif;max-width:40rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""
LOGIN_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>Admin login</h1>
{% if error %}<p style="color:#b00">{{ error }}</p>{% endif %}
<form method="post" action="/admin/login">
<p><input name="username" placeholder="user" autocomplete="username" required></p>
<p><input name="password" type="password" placeholder="password" autocomplete="current-password" required></p>
<button>Log in</button></form>""")
DASH_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>Token stores</h1>
<table border="1" cellpadding="6"><tr><th>Store</th><th>Status</th><th>Expires</th><th>Days left</th><th>Obtained</th></tr>
{% for c, s in stores %}<tr><td>{{ c }}</td>
{% if s %}<td>present</td><td>{{ s.expires_at }}</td><td>{{ s.days_left }}</td><td>{{ s.obtained_at }}</td>
{% else %}<td>missing</td><td>-</td><td>-</td><td>-</td>{% endif %}</tr>{% endfor %}</table>
<p><a href="/data-collector/start"><button>Connect collector</button></a>
<a href="/auto-trade/start"><button>Connect autotrade</button></a></p>
<p><a href="/admin/status">System status</a></p>
<form method="post" action="/admin/logout"><button>Log out</button></form>""")
RESULT_HTML = _PAGE.replace("{% block b %}{% endblock %}", """{% if ok %}<h1>Connected: {{ consumer }}</h1>
<p>Store: {{ store }}<br>Expires: {{ s.expires_at }} ({{ s.days_left }} days)<br>Obtained: {{ s.obtained_at }}</p>
{% else %}<h1>Connection failed</h1><p>The authorization could not be completed. Start again from the dashboard.</p>{% endif %}
<p><a href="/admin/">Back to the dashboard</a></p>""")


def create_app(config: dict | None = None) -> Flask:
    cfg = {
        "token_dir": os.environ.get("AXIOMA_TOKEN_DIR", token_store.DEFAULT_DIR),
        "users_path": os.environ.get("AXIOMA_ADMIN_USERS", auth.USERS_PATH),
        "creds_path": os.environ.get("AXIOMA_APP_CREDS", ctrader_oauth.APP_CREDS_PATH),
        "secret_key_file": os.environ.get("AXIOMA_ADMIN_SESSION_KEY", "/etc/axioma/admin_session.key"),
        "http": None,
        "clock": time.time,
        "limiter": None,
        "status_key_file": os.environ.get("AXIOMA_STATUS_PROXY_KEY", "/etc/axioma/status_proxy.key"),
        "status_secret": None,
        "status_http": None,
        "status_url": STATUS_UPSTREAM,
    }
    cfg.update(config or {})
    app = Flask(__name__)
    if cfg.get("secret_key"):
        app.secret_key = cfg["secret_key"]
    else:
        with open(cfg["secret_key_file"]) as f:
            app.secret_key = f.read().strip()
    app.config.update(SESSION_COOKIE_NAME="axioma_admin", SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=8 * 3600)
    status_secret = cfg["status_secret"]
    if status_secret is None:
        try:
            with open(cfg["status_key_file"]) as f:
                status_secret = f.read().strip()
        except OSError:
            log.warning("status proxy key unreadable; /admin/api/status will report unknown")
            status_secret = ""
    limiter = cfg["limiter"] or auth.RateLimiter(clock=cfg["clock"])
    clock = cfg["clock"]

    def client_ip():
        # nginx sets X-Real-IP; the app only listens on 127.0.0.1.
        return request.headers.get("X-Real-IP") or request.remote_addr or "?"

    def login_required(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not session.get("admin_user"):
                return redirect("/admin/login")
            return fn(*a, **kw)
        return wrapper

    @app.after_request
    def headers(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            return render_template_string(LOGIN_HTML, error=None)
        ip = client_ip()
        if limiter.blocked(ip):
            log.warning("admin login rate-limited")
            return render_template_string(LOGIN_HTML, error="Too many attempts. Try later."), 429
        user = request.form.get("username", "")
        if auth.verify(auth.load_users(cfg["users_path"]), user, request.form.get("password", "")):
            limiter.reset(ip)
            session.clear()
            session["admin_user"] = user
            session.permanent = True
            log.info("admin login ok")
            return redirect("/admin/")
        limiter.record_fail(ip)
        log.warning("admin login failed")
        return render_template_string(LOGIN_HTML, error="Invalid credentials."), 401

    @app.post("/admin/logout")
    @login_required
    def logout():
        session.clear()
        return redirect("/admin/login")

    @app.get("/admin/")
    @login_required
    def dashboard():
        stores = [(c, token_store.store_summary(token_store.store_path(c, cfg["token_dir"])))
                  for c in token_store.CONSUMERS]
        return render_template_string(DASH_HTML, stores=stores)

    def status_failure(reason: str) -> dict:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return {"checked_at": now, "overall": "unknown", "sections": {},
                "notes": [f"status unavailable: {reason}"]}

    @app.get("/admin/status")
    @login_required
    def status_page():
        return send_from_directory(STATIC_DIR, "status.html")

    @app.get("/admin/api/status")
    def status_api():
        if not session.get("admin_user"):
            return jsonify(error="login required"), 401
        if not status_secret:
            return jsonify(status_failure("proxy key missing"))
        try:
            http = cfg["status_http"]
            if http is None:
                import requests
                http = requests
            resp = http.get(cfg["status_url"], headers={"X-Status-Proxy": status_secret},
                            timeout=STATUS_TIMEOUT_S)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError("bad payload")
        except Exception as e:
            log.warning("status proxy failed class=%s", type(e).__name__)
            return jsonify(status_failure(type(e).__name__))
        return jsonify(payload)

    def make_flow(consumer: str):
        key = f"oauth_state_{consumer}"
        prefix = ROUTE_PREFIX[consumer]

        @login_required
        def start():
            try:
                creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
            except Exception:
                log.error("oauth start consumer=%s outcome=no_app_creds", consumer)
                return render_template_string(RESULT_HTML, ok=False), 500
            state = secrets.token_urlsafe(32)
            session[key] = {"state": state, "t": clock()}
            log.info("oauth start consumer=%s", consumer)
            return redirect(ctrader_oauth.auth_uri(consumer, creds["client_id"], state))

        @login_required
        def callback():
            saved = session.pop(key, None)  # single use, before anything else
            got = request.args.get("state", "")
            # cTrader's redirect may return only `code`. When `state` is echoed it must match; when it is
            # missing, the pending flow itself (this admin session, started within STATE_MAX_AGE_S, single use)
            # is the binding.
            fresh = (isinstance(saved, dict)
                     and 0 <= clock() - float(saved.get("t", 0)) <= STATE_MAX_AGE_S)
            if got:
                ok_state = fresh and hmac.compare_digest(str(saved.get("state", "")), got)
            else:
                ok_state = fresh
            code = request.args.get("code", "")
            if not ok_state or "error" in request.args or not code:
                log.warning("oauth callback consumer=%s outcome=rejected", consumer)
                return render_template_string(RESULT_HTML, ok=False), 400
            try:
                creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
                resp = ctrader_oauth.exchange_code(cfg["http"], creds, consumer, code)
                path = token_store.store_path(consumer, cfg["token_dir"])
                token_store.write_store(path, {
                    "accessToken": resp["accessToken"], "refreshToken": resp["refreshToken"],
                    "expiresIn": resp["expiresIn"], "obtained_at_epoch": int(clock()),
                    "consumer": consumer, "host": socket.gethostname()})
                summary = token_store.store_summary(path, clock())
            except Exception as e:
                log.error("oauth callback consumer=%s outcome=failed class=%s", consumer, type(e).__name__)
                return render_template_string(RESULT_HTML, ok=False), 502
            log.info("oauth callback consumer=%s outcome=ok", consumer)
            return render_template_string(RESULT_HTML, ok=True, consumer=consumer,
                                          store=f"{consumer}.json", s=summary)

        app.add_url_rule(f"{prefix}/start", f"start_{consumer}", start, methods=["GET"])
        app.add_url_rule(f"{prefix}/callback", f"callback_{consumer}", callback, methods=["GET"])

    for c in token_store.CONSUMERS:
        make_flow(c)

    @app.get("/")
    def root():
        return redirect("/admin/")

    return app
