"""Admin Flask app (host admin.axiomanalytics.info, gunicorn on 127.0.0.1:8100).

Everything except /admin/login needs an admin session. No token value is ever rendered or logged.

OAuth: /data-collector/start and /auto-trade/start (optional ?host=demo|live, default demo) send the
admin to cTrader; the callback exchanges the code, lists the accounts the new access token authorizes
(ProtoOAGetAccountListByAccessTokenReq on the chosen Open API host) and writes one token file per
account under <token_dir>/accounts/. The two routes differ only by their registered redirect URI.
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

from flask import (Flask, abort, jsonify, redirect, render_template_string, request, send_from_directory,
                   session, url_for)

from . import account_tokens, auth, ctrader_accounts, ctrader_oauth, deploy, deploy_pages, instances, research_pages, token_store

log = logging.getLogger("axioma_admin")
STATE_MAX_AGE_S = 600
ROUTE_PREFIX = {"collector": "/data-collector", "autotrade": "/auto-trade"}
LABEL = {"collector": "collector", "autotrade": "autotrade"}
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
DASH_HTML = _PAGE.replace("{% block b %}{% endblock %}", """<h1>Connected cTrader accounts</h1>
{% if accounts %}
<table border="1" cellpadding="6"><tr><th>Account</th><th>Login</th><th>Type</th><th>Broker</th><th>Expires</th><th>Days left</th><th>Obtained</th></tr>
{% for a in accounts %}<tr><td>{{ a.account_id }}</td><td>{{ a.trader_login if a.trader_login is not none else "-" }}</td>
<td>{{ "live" if a.is_live else "demo" }}</td><td>{{ a.broker or "-" }}</td><td>{{ a.expires_at }}</td><td>{{ a.days_left }}</td><td>{{ a.obtained_at }}</td></tr>{% endfor %}</table>
{% else %}<p>No accounts connected yet.</p>{% endif %}
<p>Connect a cTrader login (writes one token file per account it authorizes):<br>
<a href="/auto-trade/start?host=demo"><button>Connect (demo host)</button></a>
<a href="/auto-trade/start?host=live"><button>Connect (live host)</button></a>
<a href="/data-collector/start?host=demo"><button>Connect via collector route (demo)</button></a>
<a href="/data-collector/start?host=live"><button>Connect via collector route (live)</button></a></p>
<h2>Legacy token stores</h2>
<table border="1" cellpadding="6"><tr><th>Store</th><th>Status</th><th>Expires</th><th>Days left</th><th>Obtained</th></tr>
{% for c, s, migrated in stores %}<tr><td>{{ c }}</td>
{% if s %}<td>present{% if migrated %} (migrated){% endif %}</td><td>{{ s.expires_at }}</td><td>{{ s.days_left }}</td><td>{{ s.obtained_at }}</td>
{% else %}<td>missing</td><td>-</td><td>-</td><td>-</td>{% endif %}</tr>{% endfor %}</table>
<p><a href="/admin/status">System status</a> | <a href="/admin/instances">Autotrade instances</a> |
<a href="/admin/catalog">Strategy artifacts (deploy)</a> | <a href="/admin/research">Research catalog</a></p>
<form method="post" action="/admin/logout"><button>Log out</button></form>""")
RESULT_HTML = _PAGE.replace("{% block b %}{% endblock %}", """{% if ok %}<h1>Connected via {{ consumer }} ({{ host }} host)</h1>
<table border="1" cellpadding="6"><tr><th>Account</th><th>Login</th><th>Type</th><th>Store</th><th>Expires</th><th>Days left</th></tr>
{% for a in accounts %}<tr><td>{{ a.account_id }}</td><td>{{ a.trader_login if a.trader_login is not none else "-" }}</td><td>{{ "live" if a.is_live else "demo" }}</td>
<td>accounts/{{ a.account_id }}.json</td><td>{{ a.expires_at }}</td><td>{{ a.days_left }}</td></tr>{% endfor %}</table>
{% else %}<h1>Connection failed</h1><p>The authorization could not be completed. Start again from the dashboard.</p>{% endif %}
<p><a href="/admin/">Back to the dashboard</a></p>""")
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
        "account_lister": None,  # anything with list_accounts(host, creds, access_token)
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
    lister = cfg["account_lister"] or ctrader_accounts.OpenApiAccountLister()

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
        now = clock()
        accounts = [s for s in (token_store.account_summary(p, now)
                               for p in token_store.list_account_paths(cfg["token_dir"])) if s]
        stores = [(c, token_store.store_summary(token_store.store_path(c, cfg["token_dir"]), now),
                   account_tokens.is_migrated(c, cfg["token_dir"]))
                  for c in token_store.CONSUMERS]
        return render_template_string(DASH_HTML, accounts=accounts, stores=stores)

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
            host = request.args.get("host", "demo")
            if host not in ctrader_accounts.HOSTS:
                return render_template_string(RESULT_HTML, ok=False), 400
            try:
                creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
            except Exception:
                log.error("oauth start consumer=%s outcome=no_app_creds", consumer)
                return render_template_string(RESULT_HTML, ok=False), 500
            state = secrets.token_urlsafe(32)
            session[key] = {"state": state, "t": clock(), "host": host}
            log.info("oauth start consumer=%s host=%s", consumer, host)
            return redirect(ctrader_oauth.auth_uri(consumer, creds["client_id"], state))

        @login_required
        def callback():
            saved = session.pop(key, None)  # single use, before anything else
            got = request.args.get("state", "")
            # cTrader's redirect may return only the code. When state is echoed it must match; when it is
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
            host = saved.get("host", "demo")
            if host not in ctrader_accounts.HOSTS:
                host = "demo"
            try:
                creds = ctrader_oauth.load_app_creds(cfg["creds_path"])
                resp = ctrader_oauth.exchange_code(cfg["http"], creds, consumer, code)
                accounts = lister.list_accounts(host, creds, resp["accessToken"])
                if not accounts:
                    raise ctrader_accounts.AccountListError("no accounts")
                obtained = int(clock())
                res = token_store.write_account_stores(cfg["token_dir"], accounts, resp, obtained)
                rows = [token_store.account_summary(token_store.account_path(i, cfg["token_dir"]), clock())
                        for i in res["written"]]
            except Exception as e:
                log.error("oauth callback consumer=%s host=%s outcome=failed class=%s",
                          consumer, host, type(e).__name__)
                return render_template_string(RESULT_HTML, ok=False), 502
            log.info("oauth callback consumer=%s host=%s outcome=ok accounts=%s",
                     consumer, host, ",".join(str(i) for i in res["written"]))
            return render_template_string(RESULT_HTML, ok=True, consumer=consumer, host=host,
                                          accounts=[r for r in rows if r])

        app.add_url_rule(f"{prefix}/start", f"start_{consumer}", start, methods=["GET"])
        app.add_url_rule(f"{prefix}/callback", f"callback_{consumer}", callback, methods=["GET"])

    for c in token_store.CONSUMERS:
        make_flow(c)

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
                                      same_ok=any(c[0] == a["account_id"] for c in choices["ctrader"] for a in accounts if a["tradable"]),
                                      data_accounts=sorted(set(c[0] for c in choices["ctrader"]))), status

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
        return render_template_string(deploy_pages.CATALOG_HTML, templates=ts,
                                      style=research_pages.VERDICT_STYLE, dstyle=research_pages.DEPLOY_STYLE,
                                      card_names=set(t.id for t in ts if t.origin == "research"
                                                     and research_pages.NAME_RE.match(t.id)))

    @app.get("/admin/deploy")
    @login_required
    def deploy_page():
        return deploy_form(dict(strategy=request.args.get("strategy", "")), [])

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
