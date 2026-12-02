"""Admin Flask app (host admin.axiomanalytics.info, gunicorn on 127.0.0.1:8100).

Everything except /admin/login needs an admin session. No token value is ever rendered or logged.

cTrader ID login: /ctrader/login sends the admin to cTrader (one authorization for all accounts of a cTrader ID);
the callback (/auto-trade/callback or /data-collector/callback, which differ only by their registered redirect
URI) exchanges the code, reads the ID and its accounts over the Open API (ctrader_accounts.OpenApiCtidClient)
and writes one token pair to every listed account (ctid_store.apply_login). The old /*/start routes redirect
to /ctrader/login.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
import subprocess
import time
from datetime import datetime, timezone
from functools import wraps
from urllib.parse import parse_qsl, urlencode

from flask import (Flask, abort, jsonify, redirect, render_template_string, request, send_from_directory,
                   session, url_for)
from werkzeug.datastructures import MultiDict

from . import (account_tokens, auth, binance_collectors, collector_guard, collectors, ctid_pages, ctid_store,
               ctrader_accounts, ctrader_oauth, deploy, deploy_pages, dual_investment, dual_investment_pages, dual_positions,
               dual_positions_pages, instances, research_pages, token_store)

log = logging.getLogger("axioma_admin")
STATE_MAX_AGE_S = 600
ADOPT_BUDGET_S = 60  # gunicorn worker timeout is 90 s; each group snapshot may take up to 30 s
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATUS_UPSTREAM = "http://127.0.0.1:8000/api/status"
STATUS_TIMEOUT_S = 10

_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin</title>
<body style="font-family:sans-serif;max-width:48rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""
LOGIN_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>Admin login</h1>
{% if error %}<p style="color:#b00">{{ error }}</p>{% endif %}
<form method="post" action="/admin/login">
<p><input name="username" placeholder="user" autocomplete="username" required></p>
<p><input name="password" type="password" placeholder="password" autocomplete="current-password" required></p>
<button>Log in</button></form>""")
_WIDE = _PAGE.replace("max-width:48rem", "max-width:84rem")
INSTANCES_HTML = _WIDE.replace("{% block b %}{% endblock %}", """<h1>Autotrade instances</h1>
<p>Counts are the bot's own view from its journal (last state per symbol). Delete also asks the broker.
Pause: no new entries, open positions still exit on schedule.</p>
<table border="1" cellpadding="5"><tr><th>Name</th><th>TF</th><th>Symbols</th><th>Signal source</th><th>Host / account</th>
<th>Unit</th><th>Paused</th><th>Open trades</th><th>Pending orders</th><th>Actions</th></tr>
{% for i in rows %}<tr>
<td>{{ i.name }}<br><small>{{ i.config }}</small></td><td>{{ i.timeframe }}</td><td>{{ i.symbols }}</td><td>{{ i.source }}</td>
<td>{% if i.live %}<b style="color:#b00">LIVE</b> {% endif %}{{ i.host }}<br><small>account {{ i.account_id if i.account_id is not none else "-" }}</small></td>
<td>{{ i.unit }}<br><small>{{ i.active }}/{{ i.sub }}, {{ i.unit_file }}{% if i.killed %}, KILL present{% endif %}</small></td>
<td>{{ "yes" if i.paused else "no" }}</td>
<td>{{ i.open_positions if i.journal_ok else "?" }}</td><td>{{ i.pending_orders if i.journal_ok else "?" }}</td>
<td>
<form method="post" action="/admin/instances/{{ i.name }}/{{ 'resume' if i.paused else 'pause' }}" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>{{ "Resume" if i.paused else "Pause" }}</button></form>
<form method="post" action="/admin/instances/{{ i.name }}/flatten" style="display:inline"
 onsubmit="return confirm('Flatten {{ i.name }}: closes {{ i.open_positions if i.journal_ok else 'all' }} positions and cancels {{ i.pending_orders if i.journal_ok else 'all' }} pending orders{{ ' (the running bot is stopped and started again)' if i.running else '' }}.')">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Flatten</button></form>
{% if not i.running and i.has_unit %}
<form method="post" action="/admin/instances/{{ i.name }}/start" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Start</button></form>
{% endif %}
{% if i.running %}
<form method="post" action="/admin/instances/{{ i.name }}/stop" style="display:inline-block;border:1px solid #ccc;padding:2px">
<input type="hidden" name="csrf" value="{{ csrf }}">
{% if (i.open_positions or i.pending_orders) or not i.journal_ok %}
{% for key, label in stop_labels.items() %}<label><input type="radio" name="orders" value="{{ key }}"{% if key == "leave" %} checked{% endif %}> {{ label }}</label><br>{% endfor %}
{% else %}<input type="hidden" name="orders" value="leave">{% endif %}
<button>Stop</button></form>
{% endif %}
{% if i.delete_block %}<button disabled title="{{ i.delete_block }}">Delete</button> <small>{{ i.delete_block }}</small>
{% else %}<a href="/admin/instances/{{ i.name }}/delete"><button>Delete</button></a>{% endif %}
</td></tr>{% endfor %}</table>
{% if not rows %}<p>No instances found.</p>{% endif %}
<p><a href="/admin/catalog">Deploy a new instance from a strategy artifact</a> | <a href="/admin/">Back to the dashboard</a></p>""")
DELETE_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>Delete instance {{ i.name }}</h1>
<p>This disables {{ i.unit }} and moves its unit file, {{ i.config }}, its state dir (journal) and its log dir
into /root/axioma-archive/{{ i.name }}-&lt;UTC time&gt;/. Nothing is destroyed. The helper refuses while the bot runs or
while the broker shows open positions or pending orders of this instance.</p>
<form method="post" action="/admin/instances/{{ i.name }}/delete">
<input type="hidden" name="csrf" value="{{ csrf }}">
<p>Type the instance name to confirm: <input name="confirm_name" autocomplete="off" required></p>
<button>Delete {{ i.name }}</button></form>
<p><a href="/admin/instances">Cancel</a></p>""")
ACTION_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>{{ action }} {{ name }}: {{ "done" if ok else "not done" }}</h1>
<p>{{ outcome }}</p>
<p><a href="/admin/instances">Back to the instances</a></p>""")


def create_app(config: dict | None = None) -> Flask:
    cfg = {
        "token_dir": os.environ.get("AXIOMA_TOKEN_DIR", token_store.DEFAULT_DIR),
        "users_path": os.environ.get("AXIOMA_ADMIN_USERS", auth.USERS_PATH),
        "creds_path": os.environ.get("AXIOMA_APP_CREDS", ctrader_oauth.APP_CREDS_PATH),
        "secret_key_file": os.environ.get("AXIOMA_ADMIN_SESSION_KEY", "/etc/axioma/admin_session.key"),
        "http": None,
        "ctid_client": None,     # anything with snapshot / account_details / list_symbols (default OpenApiCtidClient)
        "collector_run": None,   # subprocess.run stand-in for the collector-ctl helper (tests)
        "binance_run": None,     # subprocess.run stand-in for the binance-collector-ctl helper (tests)
        "binance_http": None,    # requests stand-in for Binance exchangeInfo (tests)
        "clock": time.time,
        "limiter": None,
        "status_key_file": os.environ.get("AXIOMA_STATUS_PROXY_KEY", "/etc/axioma/status_proxy.key"),
        "status_secret": None,
        "status_http": None,
        "status_url": STATUS_UPSTREAM,
        "instances_ct_dir": None,     # default: the helper's CT_DIR (ctrader_autotrade of the main checkout)
        "instances_unit_dir": None,   # default: /etc/systemd/system
        "systemctl_run": None,        # subprocess.run stand-in for systemctl show (tests)
        "helper_run": None,           # subprocess.run stand-in for the sudo helper (tests)
        "qdb_query": None,            # deploy.qdb_query stand-in (tests): sql -> rows
        "catalog_dir": None,          # strategy artifacts <name>/strategy.toml; default: research/strategy_catalog of the repo
        "streams": None,              # default: deploy/ctrader_streams.toml
        "research_dir": None,         # default: research/strategy_catalog of the repo (read-only pages)
        "dual_refresh": None,         # dual_investment.refresh stand-in (tests)
        "dual_positions_refresh": None,  # dual_positions.refresh stand-in (tests)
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
    ctid_client = cfg["ctid_client"] or ctrader_accounts.OpenApiCtidClient()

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
        v = ctid_store.view(cfg["token_dir"], clock(), bots_by_account() or {}, collectors_by_account())
        return render_template_string(ctid_pages.DASH_HTML, ctids=v["ctids"], unassigned=v["unassigned"],
                                      csrf=csrf_token(), live_ok=deploy.dc().LIVE_TRADING_SUPPORTED)

    def status_failure(reason: str) -> dict:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return {"checked_at": now, "overall": "unknown", "sections": {},
                "notes": [f"status unavailable: {reason}"]}

    @app.get("/admin/status")
    @login_required
    def status_page():
        return send_from_directory(STATIC_DIR, "status.html")

    @app.get("/admin/collectors")
    @login_required
    def collectors_page():
        return send_from_directory(STATIC_DIR, "collectors.html")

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

    def action_page(title, ok, lines, status=200, back=None):
        return render_template_string(ctid_pages.ACTION_HTML, title=title, ok=ok, lines=lines, back=back), status

    @app.get("/ctrader/login")
    @login_required
    def ctid_login():
        try:
            creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
        except Exception:
            log.error("oauth start flow=ctid outcome=no_app_creds")
            return render_template_string(ctid_pages.LOGIN_RESULT_HTML, ok=False,
                                          message="The cTrader app credentials are not readable."), 500
        state = secrets.token_urlsafe(32)
        session["oauth_state_ctid"] = {"state": state, "t": clock(), "redirect": "autotrade"}
        log.info("oauth start flow=ctid")
        return redirect(ctrader_oauth.auth_uri("autotrade", creds["client_id"], state))

    @app.get("/ctrader/login/google")
    @login_required
    def ctid_login_google():
        return render_template_string(ctid_pages.GOOGLE_HTML)

    @app.get("/auto-trade/start")
    @app.get("/data-collector/start")
    @login_required
    def legacy_start():
        return redirect("/ctrader/login")

    def ctid_callback(redirect_key: str):
        saved = session.pop("oauth_state_ctid", None)  # single use, before anything else
        got = request.args.get("state", "")
        # cTrader's redirect may return only the code. When state is echoed it must match; when it is
        # missing, the pending flow itself (this admin session, started within STATE_MAX_AGE_S, single use)
        # is the binding.
        fresh = (isinstance(saved, dict)
                 and 0 <= clock() - float(saved.get("t", 0)) <= STATE_MAX_AGE_S
                 and saved.get("redirect") == redirect_key)
        ok_state = fresh and (hmac.compare_digest(str(saved.get("state", "")), got) if got else True)
        code = request.args.get("code", "")
        if not ok_state or "error" in request.args or not code:
            log.warning("oauth callback flow=ctid redirect=%s outcome=rejected", redirect_key)
            return render_template_string(
                ctid_pages.LOGIN_RESULT_HTML, ok=False,
                message="The authorization could not be completed. Start again from the dashboard."), 400
        try:
            creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
            tokens = ctrader_oauth.exchange_code(cfg["http"], creds, redirect_key, code)
            snap = ctid_client.snapshot(creds, tokens["accessToken"])
            if not snap.user_id or not snap.accounts:
                raise ctrader_accounts.AccountListError("no accounts listed")
            res = ctid_store.apply_login(cfg["token_dir"], snap.user_id, snap.accounts, tokens, clock())
        except Exception as e:
            log.error("oauth callback flow=ctid redirect=%s outcome=failed class=%s", redirect_key, type(e).__name__)
            return render_template_string(
                ctid_pages.LOGIN_RESULT_HTML, ok=False,
                message="The login could not be completed (no accounts were listed or cTrader did not answer). "
                        "Tick ALL accounts on the consent page and try again."), 502
        log.info("oauth callback flow=ctid redirect=%s outcome=ok user=%s accounts=%s", redirect_key, snap.user_id,
                 ",".join(str(i) for i in res["written"]))
        return render_template_string(
            ctid_pages.LOGIN_RESULT_HTML, ok=True, user_id=snap.user_id,
            accounts=[a for a in snap.accounts if a["account_id"] in res["written"]],
            moved={int(k): v for k, v in res["moved"].items()}, not_listed=res["not_listed"])

    @app.get("/auto-trade/callback")
    @login_required
    def callback_autotrade():
        return ctid_callback("autotrade")

    @app.get("/data-collector/callback")
    @login_required
    def callback_collector():
        return ctid_callback("collector")

    # ---- autotrade instances (actions via the root helper, instances.py) ----

    def csrf_token() -> str:
        tok = session.get("csrf")
        if not tok:
            tok = session["csrf"] = secrets.token_urlsafe(32)
        return tok

    def csrf_ok() -> bool:
        want = session.get("csrf") or ""
        got = request.form.get("csrf", "")
        return bool(want) and hmac.compare_digest(want, got)

    def instance_rows():
        return instances.list_instances(cfg["instances_ct_dir"], cfg["instances_unit_dir"],
                                        cfg["systemctl_run"] or subprocess.run)

    def find_row(name: str):
        return next((r for r in instance_rows() if r["name"] == name), None)

    def bots_by_account():
        """{"<account id>": [instance names]} over every discovered instance, running or not; None when discovery
        fails (delete and forget then fail closed)."""
        out: dict = {}
        try:
            rows = instance_rows()
        except Exception as e:
            log.warning("instance discovery failed class=%s", type(e).__name__)
            return None
        for r in rows:
            if r.get("account_id") is not None:
                out.setdefault(str(r["account_id"]), []).append(r["name"])
        return out

    def guarded_blockers(ids: list) -> list:
        """delete_blockers, failing closed when the bot list cannot be read."""
        bots = bots_by_account()
        out = ctid_store.delete_blockers(ids, bots or {}, collectors_by_account())
        if bots is None and ids:
            out.append("bot list unavailable: cannot verify")
        return out

    def collectors_by_account():
        """{"<account id>": [rows]} from the root helper; None when it cannot be asked (fail closed)."""
        return collectors.by_account(collectors.list_collectors(cfg["collector_run"] or subprocess.run))

    def bot_uses():
        """[(bot, signal uses)] of the RUNNING bots (collector_guard); None when discovery fails, so collector
        stop/remove refuse ("cannot verify")."""
        try:
            return collector_guard.running_bot_uses(cfg["instances_ct_dir"], cfg["instances_unit_dir"],
                                                    cfg["systemctl_run"] or subprocess.run)
        except Exception as e:
            log.warning("bot signal discovery failed class=%s", type(e).__name__)
            return None

    def stream_names():
        """(broker, account, symbol_id) -> stream name (repo streams + overlay); None when unreadable (fail
        closed)."""
        try:
            return cfg["streams"] if cfg["streams"] is not None else deploy.dc().load_streams()
        except Exception as e:
            log.warning("streams unreadable class=%s", type(e).__name__)
            return None

    def signal_blockers(venue: str, ident: str) -> list:
        """Why a collector must not be stopped or removed now; [] when no running bot uses it."""
        bots = bot_uses()
        if bots is None:
            return ["bot list unavailable: cannot verify which running bot uses this collector"]
        if venue == "binance":
            return collector_guard.binance_blockers(ident, bots)
        return collector_guard.ctrader_blockers(ident, bots, stream_names())

    def csrf_or_403(what: str):
        if not csrf_ok():
            log.warning("%s rejected: bad csrf", what)
            abort(403)

    def uid_or_404(uid: str) -> int:
        try:
            return int(ctid_store._user_id(uid))
        except ValueError:
            abort(404)

    # ---- cTrader IDs: label, details, token refresh, delete, forget, adopt ----

    @app.post("/admin/ctid/<uid>/label")
    @login_required
    def ctid_label(uid):
        csrf_or_403("ctid label")
        u = uid_or_404(uid)
        try:
            ctid_store.set_label(cfg["token_dir"], u, request.form.get("label", "").strip())
        except ValueError:
            return action_page("Rename", False, ["The label must be at most 40 printable characters, "
                                                 "for an existing cTrader ID."], 400)
        return redirect("/admin/")

    @app.post("/admin/ctid/<uid>/details")
    @login_required
    def ctid_details(uid):
        csrf_or_403("ctid details")
        u = uid_or_404(uid)
        rec = ctid_store.read_ctid(u, cfg["token_dir"])
        if rec is None:
            abort(404)
        token = ctid_store.access_token_for(cfg["token_dir"], u)
        listed = {int(x) for x in rec.get("last_listed") or []}
        accounts = []
        for i in ctid_store.member_account_ids(cfg["token_dir"], u):
            s = token_store.account_summary(token_store.account_path(i, cfg["token_dir"]), clock())
            if s and i in listed:
                accounts.append({"account_id": i, "is_live": bool(s["is_live"])})
        if not token or not accounts:
            return action_page("Refresh account details", False, ["No listed account with a token: log in again."], 409)
        try:
            creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
            details = ctid_client.account_details(creds, token, accounts)
            done = ctid_store.apply_details(cfg["token_dir"], u, details, clock())
        except Exception as e:
            log.error("ctid details user=%s outcome=failed class=%s", u, type(e).__name__)
            return action_page("Refresh account details", False, [f"Failed ({type(e).__name__})."], 502)
        log.info("ctid details user=%s accounts=%s", u, done)
        return redirect("/admin/")

    @app.post("/admin/ctid/<uid>/refresh")
    @login_required
    def ctid_refresh(uid):
        csrf_or_403("ctid refresh")
        u = uid_or_404(uid)
        if not request.form.get("confirm"):
            return action_page("Refresh tokens", False, ["Tick the confirmation box first."], 400)
        members = set(ctid_store.member_account_ids(cfg["token_dir"], u))
        if not members:
            abort(404)
        try:
            out = account_tokens.refresh_accounts(cfg["token_dir"], force=True, creds_path=cfg["creds_path"],
                                                  http=cfg["http"], now=clock(), only_ids=members)
        except Exception as e:
            log.error("ctid refresh user=%s outcome=failed class=%s", u, type(e).__name__)
            return action_page("Refresh tokens", False, [f"Failed ({type(e).__name__})."], 502)
        ok = bool(out) and all(v != "failed" for v in out.values())
        log.info("ctid refresh user=%s ok=%s", u, ok)
        return action_page("Refresh tokens", ok, [f"{k}: {v}" for k, v in sorted(out.items())])

    def delete_context(u: int):
        ids = ctid_store.member_account_ids(cfg["token_dir"], u)
        return ids, guarded_blockers(ids)

    @app.get("/admin/ctid/<uid>/delete")
    @login_required
    def ctid_delete_confirm(uid):
        u = uid_or_404(uid)
        if ctid_store.read_ctid(u, cfg["token_dir"]) is None:
            abort(404)
        ids, blockers = delete_context(u)
        return render_template_string(ctid_pages.DELETE_HTML, user_id=u, ids=ids, blockers=blockers,
                                      csrf=csrf_token()), (409 if blockers else 200)

    @app.post("/admin/ctid/<uid>/delete")
    @login_required
    def ctid_delete(uid):
        csrf_or_403("ctid delete")
        u = uid_or_404(uid)
        if ctid_store.read_ctid(u, cfg["token_dir"]) is None:
            abort(404)
        ids, blockers = delete_context(u)
        if blockers:
            return render_template_string(ctid_pages.DELETE_HTML, user_id=u, ids=ids, blockers=blockers,
                                          csrf=csrf_token()), 409
        if request.form.get("confirm_id", "").strip() != str(u):
            return action_page("Delete cTrader ID", False, ["Not confirmed: the typed ID does not match."], 400)
        gone = ctid_store.delete_ctid(cfg["token_dir"], u)
        return action_page("Delete cTrader ID", True, [f"Deleted cTrader ID {u} and the token files of accounts "
                                                       f"{', '.join(str(i) for i in gone) or '-'}."])

    @app.post("/admin/ctid/<uid>/accounts/<aid>/forget")
    @login_required
    def ctid_forget(uid, aid):
        csrf_or_403("ctid forget")
        u = uid_or_404(uid)
        if not collectors.ACCOUNT_RE.fullmatch(aid):
            abort(404)
        blockers = guarded_blockers([int(aid)])
        if blockers:
            return action_page("Forget account", False, blockers, 409)
        try:
            ctid_store.forget_account(cfg["token_dir"], u, int(aid))
        except ValueError as e:
            return action_page("Forget account", False, [str(e)], 409)
        return redirect("/admin/")

    @app.post("/admin/accounts/adopt")
    @login_required
    def accounts_adopt():
        csrf_or_403("accounts adopt")
        try:
            creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
        except Exception:
            return action_page("Identify", False, ["The cTrader app credentials are not readable."], 500)
        lines, ok = [], True
        started = time.monotonic()
        for g in ctid_store.unassigned_groups(cfg["token_dir"]):
            ids = ", ".join(str(i) for i in g["account_ids"])
            if time.monotonic() - started > ADOPT_BUDGET_S:
                lines.append(f"Accounts {ids}: skipped (time budget); press Identify again.")
                ok = False
                continue
            try:
                snap = ctid_client.snapshot(creds, g["access_token"])
                done = ctid_store.adopt_group(cfg["token_dir"], g["account_ids"], snap.user_id, snap.accounts, clock())
            except Exception as e:
                log.error("adopt group failed class=%s", type(e).__name__)
                why = str(e) if isinstance(e, ctrader_accounts.AccountListError) else type(e).__name__
                lines.append(f"Accounts {ids}: failed ({why}).")
                ok = False
                continue
            lines.append(f"Accounts {ids}: cTrader ID {snap.user_id}, identified {', '.join(str(i) for i in done) or 'none'}.")
        if not lines:
            lines = ["Nothing to identify."]
        return action_page("Identify", ok, lines)

    # ---- collectors (collector-ctl via sudo; collectors.py) ----

    def collector_form(account, broker, symbols, errors, suggestions=(), status=200):
        s = token_store.read_store(token_store.account_path(int(account), cfg["token_dir"]))
        host = "live" if s.get("is_live") else "demo"
        return render_template_string(ctid_pages.COLLECTOR_HTML, account=account, host=host, broker=broker,
                                      symbols=symbols, errors=errors, suggestions=suggestions,
                                      csrf=csrf_token()), status

    def account_file(account: str):
        if not collectors.ACCOUNT_RE.fullmatch(account or ""):
            abort(404)
        try:
            s = token_store.read_store(token_store.account_path(int(account), cfg["token_dir"]))
        except (OSError, ValueError):
            s = None
        if not isinstance(s, dict):
            abort(404)
        return s

    @app.get("/admin/collectors/new")
    @login_required
    def collector_new():
        account = request.args.get("account", "")
        s = account_file(account)
        return collector_form(account, s.get("broker") or "", [], [])

    @app.post("/admin/collectors/new")
    @login_required
    def collector_create():
        csrf_or_403("collector create")
        account = request.form.get("account", "")
        s = account_file(account)
        broker = request.form.get("broker", "").strip()
        typed = [v for v in (request.form.get(f"sym{i}", "").strip() for i in range(1, collectors.MAX_SYMBOLS + 1)) if v]
        errors = []
        if not collectors.BROKER_RE.fullmatch(broker):
            errors.append("The broker must be 2-32 characters of a-z 0-9.")
        if not 1 <= len(typed) <= collectors.MAX_SYMBOLS:
            errors.append("Enter 1 to 4 symbols.")
        if errors:
            return collector_form(account, broker, typed, errors, status=400)
        host = "live" if s.get("is_live") else "demo"
        try:
            creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
            listing = ctid_client.list_symbols(host, creds, s["accessToken"], int(account))
        except Exception as e:
            log.error("collector symbols failed account=%s class=%s", account, type(e).__name__)
            return collector_form(account, broker, typed, [f"The symbol list could not be read ({type(e).__name__})."], status=502)
        names = [x["name"] for x in listing if x.get("name")]
        resolved, suggestions = [], []
        for t in typed:
            hit = next((x for x in listing if x.get("name") == t), None)
            if hit is None:
                ci = [x for x in listing if x.get("name", "").lower() == t.lower()]
                hit = ci[0] if len(ci) == 1 else None
            if hit is None:
                prefix = t[:3].lower()
                suggestions.append((t, sorted(n for n in names if n.lower().startswith(prefix))[:10]))
            else:
                resolved.append((hit["name"], hit["symbol_id"]))
        if suggestions:
            return collector_form(account, broker, typed,
                                  ["Symbol not found on this account: " + ", ".join(n for n, _ in suggestions)],
                                  suggestions, 400)
        try:
            argv = collectors.create_argv(account, host, broker, resolved)
        except ValueError as e:
            return collector_form(account, broker, typed, [f"Invalid {e}."], status=400)
        ok, outcome = instances.run_helper(argv, cfg["collector_run"] or subprocess.run,
                                           timeout=collectors.CREATE_TIMEOUT_S)
        log.info("collector create account=%s ok=%s", account, ok)
        return action_page("Create collector", ok, [outcome])

    @app.post("/admin/collectors/<instance>/<action>")
    @login_required
    def collector_action(instance, action):
        csrf_or_403("collector action")
        if action not in collectors.ACTIONS:
            abort(404)
        try:
            argv = collectors.action_argv(action, instance)
        except ValueError:
            abort(404)
        if action == "remove" and request.form.get("confirm_name", "") != instance:
            return action_page("Remove collector", False, ["Not confirmed: the typed name does not match."], 400,
                               back="/admin/collectors")
        if action in ("stop", "remove"):
            blockers = signal_blockers("ctrader", instance)
            if blockers:
                log.info("collector action=%s instance=%s refused: used by a running bot", action, instance)
                return action_page(f"{action.capitalize()} collector {instance}", False,
                                   ["Refused: a running bot takes its signal from this collector. Stop the bot "
                                    "first."] + blockers, 409, back="/admin/collectors")
        ok, outcome = instances.run_helper(argv, cfg["collector_run"] or subprocess.run,
                                           timeout=collectors.CREATE_TIMEOUT_S)
        log.info("collector action=%s instance=%s ok=%s", action, instance, ok)
        return action_page(f"{action.capitalize()} collector {instance}", ok, [outcome], back="/admin/collectors")

    # ---- Binance collectors (binance-collector-ctl via sudo; binance_collectors.py) ----

    @app.post("/admin/binance-collectors/new")
    @login_required
    def binance_collector_create():
        csrf_or_403("binance collector create")
        title, back = "Add Binance collector", "/admin/collectors"
        symbol = request.form.get("symbol", "").strip().upper()
        if not binance_collectors.SYMBOL_RE.fullmatch(symbol):
            return action_page(title, False, ["Enter a Binance USD-M futures symbol: 1-16 letters or digits "
                                              "followed by USDT or USDC (e.g. SOLUSDT)."], 400, back=back)
        http = cfg["binance_http"]
        if http is None:
            import requests
            http = requests
        try:
            tradable = binance_collectors.tradable_perpetuals(http)
        except binance_collectors.ExchangeInfoError as e:
            log.warning("binance exchangeInfo failed: %s", e)
            return action_page(title, False, [f"{e}. Nothing was changed; try again."], 502, back=back)
        if symbol not in tradable:
            near = binance_collectors.suggestions(symbol, tradable)
            return action_page(title, False, [f"{symbol} is not a TRADING USD-M perpetual on Binance. Nothing was "
                                              f"changed.", "Near names: " + (", ".join(near) or "(none)")],
                               400, back=back)
        ok, outcome = instances.run_helper(binance_collectors.create_argv(symbol),
                                           cfg["binance_run"] or subprocess.run,
                                           timeout=binance_collectors.CREATE_TIMEOUT_S)
        log.info("binance collector create symbol=%s ok=%s", symbol, ok)
        return action_page(f"{title} {symbol}", ok, [outcome], back=back)

    @app.post("/admin/binance-collectors/<symbol>/<action>")
    @login_required
    def binance_collector_action(symbol, action):
        csrf_or_403("binance collector action")
        try:
            argv = binance_collectors.action_argv(action, symbol)
        except ValueError:
            abort(404)
        title, back = f"{action.capitalize()} Binance collector {symbol}", "/admin/collectors"
        if action == "remove" and request.form.get("confirm_name", "") != symbol:
            return action_page(title, False, ["Not confirmed: the typed name does not match."], 400, back=back)
        if action in ("stop", "remove"):
            blockers = signal_blockers("binance", symbol)
            if blockers:
                log.info("binance collector action=%s symbol=%s refused: used by a running bot", action, symbol)
                return action_page(title, False, ["Refused: a running bot takes its signal from this collector. "
                                                  "Stop the bot first."] + blockers, 409, back=back)
        ok, outcome = instances.run_helper(argv, cfg["binance_run"] or subprocess.run,
                                           timeout=binance_collectors.CREATE_TIMEOUT_S)
        log.info("binance collector action=%s symbol=%s ok=%s", action, symbol, ok)
        return action_page(title, ok, [outcome], back=back)

    @app.get("/admin/api/collectors")
    def collectors_api():
        """Controls data for /admin/collectors: the CSRF token, both helpers' listings (stopped collectors with
        env files included) with the running bots that use each, and the connected accounts. No secrets."""
        if not session.get("admin_user"):
            return jsonify(error="login required"), 401
        bots = bot_uses()
        streams = stream_names()
        ct = collectors.list_collectors(cfg["collector_run"] or subprocess.run)
        bn = binance_collectors.list_collectors(cfg["binance_run"] or subprocess.run)
        if ct is not None:
            ct = [dict(r, used_by=collector_guard.ctrader_blockers(r["instance"], bots or [], streams))
                  for r in ct]
        if bn is not None:
            bn = [dict(r, used_by=collector_guard.binance_blockers(r["symbol"], bots or [])) for r in bn]
        try:
            accounts = [dict(account_id=a["account_id"], is_live=a["is_live"], broker=a.get("broker"))
                        for a in deploy.account_rows(cfg["token_dir"])]
        except Exception as e:
            log.warning("account list failed class=%s", type(e).__name__)
            accounts = None
        return jsonify(csrf=csrf_token(), ctrader=ct, binance=bn, accounts=accounts, bots_ok=bots is not None)

    @app.get("/admin/instances")
    @login_required
    def instances_page():
        return render_template_string(INSTANCES_HTML, rows=instance_rows(), csrf=csrf_token(),
                                      stop_labels=instances.STOP_LABELS)

    @app.get("/admin/instances/<name>/delete")
    @login_required
    def instance_delete_confirm(name):
        row = find_row(name)
        if row is None:
            abort(404)
        if row["delete_block"]:
            return render_template_string(ACTION_HTML, action="delete", name=name, ok=False,
                                          outcome=f"blocked: {row['delete_block']}"), 409
        return render_template_string(DELETE_HTML, i=row, csrf=csrf_token())

    @app.post("/admin/instances/<name>/<action>")
    @login_required
    def instance_action(name, action):
        if not csrf_ok():
            log.warning("instance action rejected: bad csrf")
            abort(403)
        if action not in instances.POST_ACTIONS:
            abort(404)
        row = find_row(name)
        if row is None:
            abort(404)
        option = None
        if action == "stop":
            option = request.form.get("orders", "leave")
            if option not in instances.STOP_OPTIONS:
                abort(400)
        if action == "delete" and request.form.get("confirm_name", "") != name:
            return render_template_string(ACTION_HTML, action=action, name=name, ok=False,
                                          outcome="not confirmed: the typed name does not match"), 400
        argv = instances.helper_argv(action, name, option)
        ok, outcome = instances.run_helper(argv, cfg["helper_run"] or subprocess.run)
        log.info("instance action=%s instance=%s ok=%s", action, name, ok)
        return render_template_string(ACTION_HTML, action=action, name=name, ok=ok, outcome=outcome)

    # ---- strategy catalog and deploy (deploy.py; installs through the root helper's "deploy") ----

    def deploy_inputs():
        accounts = deploy.account_rows(cfg["token_dir"])
        streams = cfg["streams"] if cfg["streams"] is not None else deploy.dc().load_streams()
        retired = set() if cfg["streams"] is not None else deploy.dc().retired_streams()
        choices = deploy.signal_choices(cfg["qdb_query"] or deploy.qdb_query, streams, retired)
        taken = deploy.taken_names(cfg["instances_ct_dir"], cfg["instances_unit_dir"])
        return accounts, choices, taken, streams

    def deploy_result(name, ok, outcome, status=200):
        return render_template_string(deploy_pages.RESULT_HTML, name=name, ok=ok, outcome=outcome), status

    def deploy_form(form, errors, status=200):
        d = deploy.dc()
        try:
            t = d.get_template(form.get("strategy", ""), cfg["catalog_dir"])
        except d.CatalogError:
            abort(404)
        accounts, choices, _, _ = deploy_inputs()
        return render_template_string(deploy_pages.DEPLOY_HTML, t=t, form=form, errors=errors, accounts=accounts,
                                      choices=choices, rows=range(1, deploy.FORM_ROWS + 1),
                                      ovrows=deploy.override_rows(t, form), style=research_pages.VERDICT_STYLE,
                                      dstyle=research_pages.DEPLOY_STYLE, csrf=csrf_token(),
                                      same_ok=any(c[1] == a["account_id"] for c in choices["ctrader"] for a in accounts if a["tradable"]),
                                      data_accounts=sorted(set(f"{c[1]} ({c[0]})" for c in choices["ctrader"]))), status

    # ---- Binance Dual Investment APR ranking (dual_investment.py; public data, refresh is the only action) ----
    dual_cache: dict = {"res": None}

    @app.get("/admin/dual-investment")
    @login_required
    def dual_investment_page():
        return render_template_string(dual_investment_pages.PAGE_HTML, res=dual_cache["res"], csrf=csrf_token(),
                                      v=dual_investment_pages.view(dual_cache["res"], dual_investment_pages.parse_filters(request.args)))

    @app.post("/admin/dual-investment/refresh")
    @login_required
    def dual_investment_refresh():
        csrf_or_403("dual investment refresh")
        f = dual_investment_pages.fetch_selection(dual_cache["res"], dual_investment_pages.parse_filters(request.form))
        try:
            res = (cfg["dual_refresh"] or dual_investment.refresh)(types=f["optionType"], invest=f["invest"], target=f["target"])
            dual_cache["res"] = dict(res, fetched_for={k: f[k] for k in ("optionType", "invest", "target", "tenor", "minapr")})
        except dual_investment.CredentialsError as e:
            return f"Refresh failed: {e}", 500
        q = {k: f[k] for k in ("optionType", "invest", "target", "minapr", "tenor", "dedupe") if f[k] not in ([], "", None)}
        if f["show"] == "top100":
            q["show"] = "top100"
        return redirect("/admin/dual-investment" + ("?" + urlencode(q, doseq=True) if q else ""))

    # ---- Binance Dual Investment positions of this account (dual_positions.py; signed read, refresh is the only action) ----
    positions_cache: dict = {"res": None, "error": None}

    def positions_load():
        try:
            positions_cache["res"] = (cfg["dual_positions_refresh"] or dual_positions.refresh)()
            positions_cache["error"] = None
        except (dual_positions.PositionsError, dual_investment.CredentialsError) as e:
            positions_cache["error"] = str(e)[:300]

    @app.get("/admin/dual-investment/positions")
    @login_required
    def dual_positions_page():
        if positions_cache["res"] is None and positions_cache["error"] is None:
            positions_load()  # first view reads once; later reads only on Refresh
        ctx = dual_positions_pages.view(positions_cache["res"], dual_positions_pages.parse_filters(request.args))
        return render_template_string(dual_positions_pages.PAGE_HTML, csrf=csrf_token(), error=positions_cache["error"],
                                      v=ctx, **ctx)

    @app.post("/admin/dual-investment/positions/refresh")
    @login_required
    def dual_positions_refresh():
        csrf_or_403("dual investment positions refresh")
        positions_load()
        fargs = MultiDict(parse_qsl(request.form.get("q", "")))  # the filters the user had on the page
        qs = dual_positions_pages.view(None, dual_positions_pages.parse_filters(fargs))["q"]
        return redirect("/admin/dual-investment/positions" + ("?" + qs if qs else ""))

    # ---- research strategy catalog (research_pages.py; read-only; deploying goes through the deploy page) ----
    @app.get("/admin/research")
    @login_required
    def research_list():
        return render_template_string(research_pages.LIST_HTML, deploy_status=research_pages.DEPLOY_STATUS,
                                      deploy_purpose=research_pages.DEPLOY_PURPOSE,
                                      deploy_style=research_pages.DEPLOY_STYLE,
                                      rows=research_pages.list_rows(research_pages.catalog_root(cfg["research_dir"])))

    @app.get("/admin/research/<name>")
    @login_required
    def research_card(name):
        got = research_pages.load_card(research_pages.catalog_root(cfg["research_dir"]), name)
        if got is None:
            abort(404)
        return render_template_string(research_pages.DETAIL_HTML, **research_pages.detail_context(name, *got))

    @app.get("/admin/catalog")
    @login_required
    def catalog_page():
        ts = deploy.dc().list_templates(cfg["catalog_dir"])
        account = request.args.get("account", "")
        return render_template_string(deploy_pages.CATALOG_HTML, templates=ts,
                                      account=account if collectors.ACCOUNT_RE.fullmatch(account) else "",
                                      style=research_pages.VERDICT_STYLE, dstyle=research_pages.DEPLOY_STYLE,
                                      card_names=set(t.id for t in ts if t.origin == "research"
                                                     and research_pages.NAME_RE.match(t.id)))

    @app.get("/admin/deploy")
    @login_required
    def deploy_page():
        account = request.args.get("account", "")
        return deploy_form(dict(strategy=request.args.get("strategy", ""),
                                account=account if collectors.ACCOUNT_RE.fullmatch(account) else ""), [])

    @app.post("/admin/deploy/preview")
    @login_required
    def deploy_preview():
        if not csrf_ok():
            log.warning("deploy preview rejected: bad csrf")
            abort(403)
        accounts, choices, taken, streams = deploy_inputs()
        res, errors = deploy.build(request.form, accounts, choices, taken, cfg["catalog_dir"], streams)
        if errors:
            return deploy_form(request.form.to_dict(), errors, 400)
        token = secrets.token_urlsafe(32)
        session["deploy_preview"] = dict(token=token, t=clock(), params=res["params"], sha=res["sha"])
        return render_template_string(deploy_pages.PREVIEW_HTML, s=res["summary"], toml=res["toml"], sha=res["sha"],
                                      token=token, csrf=csrf_token(), strategy=res["params"]["strategy"],
                                      style=research_pages.VERDICT_STYLE, dstyle=research_pages.DEPLOY_STYLE)

    @app.post("/admin/deploy/confirm")
    @login_required
    def deploy_confirm():
        if not csrf_ok():
            log.warning("deploy confirm rejected: bad csrf")
            abort(403)
        saved = session.pop("deploy_preview", None)          # single use, before anything else
        got = request.form.get("token", "")
        fresh = isinstance(saved, dict) and 0 <= clock() - float(saved.get("t", 0)) <= deploy.PREVIEW_MAX_AGE_S
        if not (fresh and got and hmac.compare_digest(str(saved.get("token", "")), got)):
            log.warning("deploy confirm rejected: no valid preview token")
            return deploy_result("-", False, "not confirmed: preview the config first (a preview is valid once, "
                                             "for 10 minutes)", 400)
        accounts, choices, taken, streams = deploy_inputs()
        res, errors = deploy.build(deploy.form_from_params(saved.get("params") or dict()), accounts, choices,
                                   taken, cfg["catalog_dir"], streams)
        name = str((saved.get("params") or dict()).get("name", "-"))
        if errors or res["sha"] != saved.get("sha"):
            why = "; ".join(errors) if errors else "the config would differ from the preview"
            return deploy_result(name, False, f"not deployed: {why}. Preview again.", 409)
        d = deploy.dc()
        acct = res["account"]
        if acct["is_live"]:
            if not d.LIVE_TRADING_SUPPORTED:
                return deploy_result(name, False, "not deployed: live accounts are not supported for trading yet", 400)
            if not d.live_confirmed(acct["account_id"], request.form.get("typed_account", ""),
                                    request.form.get("typed_word", "")):
                log.warning("deploy confirm rejected: live confirmation not typed")
                return deploy_result(name, False, "not confirmed: type the account number and the word LIVE", 400)
        try:
            deploy.stage(cfg["instances_ct_dir"], name, res["toml"])
        except (OSError, ValueError) as exc:
            log.error("deploy staging failed instance=%s class=%s", name, type(exc).__name__)
            return deploy_result(name, False, f"not deployed: staging failed ({type(exc).__name__}); see INSTALL.md "
                                              f"(ctrader_autotrade/staging)", 500)
        ok, outcome = instances.run_helper(deploy.deploy_argv(name), cfg["helper_run"] or subprocess.run,
                                           timeout=deploy.DEPLOY_TIMEOUT_S)
        log.info("deploy instance=%s account=%s ok=%s", name, acct["account_id"], ok)
        return deploy_result(name, ok, outcome)

    @app.get("/")
    def root():
        return redirect("/admin/")

    return app
