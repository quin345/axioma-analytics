"""HTML of the cTrader ID pages (Jinja, autoescaped by render_template_string): dashboard, login result,
Google sign-in helper, collector creation, delete. No token value is ever shown."""
_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin</title>
<body style="font-family:sans-serif;max-width:84rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


_TABLE = """{% macro table(rows, uid) %}
<table border="1" cellpadding="5"><tr><th>Account</th><th>Login</th><th>Type</th><th>Broker</th><th>Expires</th><th>Days left</th>
<th>Status</th><th>Bots</th><th>Collectors</th><th>Actions</th></tr>
{% for a in rows %}<tr><td>{{ a.account_id }}{% if uid and not a.listed %}<br><small>not listed</small>{% endif %}</td>
<td>{{ a.trader_login if a.trader_login is not none else "-" }}</td>
<td>{% if a.is_live %}<b style="color:#b00">LIVE</b>{% else %}demo{% endif %}</td>
<td>{% if a.broker %}{{ a.broker }}{% if a.broker_name %} ({{ a.broker_name }}){% endif %}{% elif a.details_error %}error: {{ a.details_error }}{% else %}pending{% endif %}</td>
<td>{{ a.expires_at or "-" }}</td><td>{{ a.days_left if a.days_left is not none else "-" }}</td>
<td>{% if a.status %}{{ "ok" if a.status.ok else "error: " ~ (a.status.error_class or "?") }}{% else %}-{% endif %}</td>
<td>{{ a.bots | join(", ") or "-" }}</td>
<td>{% if a.collectors is none %}?{% else %}{% for k in a.collectors %}{{ k.instance }} ({{ "active" if k.active else "stopped" }})
<form method="post" action="/admin/collectors/{{ k.instance }}/{{ 'stop' if k.active else 'start' }}" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>{{ "Stop" if k.active else "Start" }}</button></form>
{% if not k.active and not k.backfill %}<form method="post" action="/admin/collectors/{{ k.instance }}/remove" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><input name="confirm_name" placeholder="type name" size="14" autocomplete="off" required><button>Remove</button></form>{% endif %}
<br>{% else %}-{% endfor %}{% endif %}</td>
<td>{% if a.is_live and not live_ok %}<button disabled title="live: not supported for trading yet">Use for autotrade</button>
{% else %}<a href="/admin/catalog?account={{ a.account_id }}"><button>Use for autotrade</button></a>{% endif %}
<a href="/admin/collectors/new?account={{ a.account_id }}"><button>Make collector</button></a>
{% if uid and not a.listed and not a.bots and a.collectors is not none and not a.collectors %}<form method="post" action="/admin/ctid/{{ uid }}/accounts/{{ a.account_id }}/forget" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Forget</button></form>{% endif %}</td></tr>{% endfor %}</table>
{% endmacro %}
"""

DASH_HTML = _page(_TABLE + """<h1>cTrader IDs and accounts</h1>
<p><a href="/ctrader/login"><button>Log in with cTrader ID</button></a>
<a href="/ctrader/login/google"><button>Sign in with Google</button></a></p>
<p><small>To add a different cTrader ID, sign out at <a href="https://id.ctrader.com/" target="_blank" rel="noopener">id.ctrader.com</a>
first or use a private window. On the consent page tick ALL accounts.</small></p>
{% for c in ctids %}
<h2>cTrader ID {{ c.user_id }}{% if c.label %} ({{ c.label }}){% endif %}</h2>
<form method="post" action="/admin/ctid/{{ c.user_id }}/label" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}">Label: <input name="label" value="{{ c.label or '' }}" maxlength="40"> <button>Rename</button></form>
<p>Last login: {{ c.last_login or "never (adopted)" }} |
Tokens: {% if c.unified %}unified{% elif c.pair_count == 0 %}no listed accounts{% else %}<b style="color:#b00">{{ c.pair_count }} token pairs: log in again</b>{% endif %} |
Earliest expiry: {{ c.expires_at or "-" }} | Days left: {{ c.days_left if c.days_left is not none else "-" }}</p>
<form method="post" action="/admin/ctid/{{ c.user_id }}/details" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><button>Refresh account details</button></form>
<form method="post" action="/admin/ctid/{{ c.user_id }}/refresh" style="display:inline">
<input type="hidden" name="csrf" value="{{ csrf }}"><label><input type="checkbox" name="confirm" value="1" required> I understand this rotates the token pair</label>
<button>Refresh tokens now</button></form>
<a href="/admin/ctid/{{ c.user_id }}/delete"><button>Delete</button></a>
{{ table(c.accounts, c.user_id) }}
{% endfor %}
{% if not ctids %}<p>No cTrader ID logged in yet.</p>{% endif %}
{% if unassigned %}<h2>Unassigned accounts</h2>
<p><small>Token files without a cTrader ID (created before the unified login). Identify asks cTrader which ID owns them (read-only).</small></p>
<form method="post" action="/admin/accounts/adopt"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Identify</button></form>
{{ table(unassigned, none) }}{% endif %}
<p><a href="/admin/status">System status</a> | <a href="/admin/collectors">Collector status</a> | <a href="/admin/instances">Autotrade instances</a> |
<a href="/admin/catalog">Strategy artifacts (deploy)</a> | <a href="/admin/research">Research catalog</a> | <a href="/admin/dual-investment">Dual Investment APR</a> | <a href="/admin/dual-investment/positions">Dual Investment positions</a></p>
<form method="post" action="/admin/logout"><button>Log out</button></form>""")

LOGIN_RESULT_HTML = _page("""{% if ok %}<h1>cTrader ID {{ user_id }} logged in</h1>
<table border="1" cellpadding="6"><tr><th>Account</th><th>Login</th><th>Type</th><th>Broker</th><th>Note</th></tr>
{% for a in accounts %}<tr><td>{{ a.account_id }}</td><td>{{ a.trader_login if a.trader_login is not none else "-" }}</td>
<td>{{ "live" if a.is_live else "demo" }}</td><td>{{ a.broker or "pending" }}</td>
<td>{% if a.account_id in moved %}moved from ID {{ moved[a.account_id] }}{% endif %}</td></tr>{% endfor %}</table>
{% if not_listed %}<p>No longer listed (token kept, not renewed): {{ not_listed | join(", ") }}</p>{% endif %}
{% else %}<h1>Login failed</h1><p>{{ message }}</p>{% endif %}
<p><a href="/admin/">Back to the dashboard</a></p>""")

GOOGLE_HTML = _page("""<h1>Sign in with Google</h1>
<ol><li>Press the button: cTrader ID opens in a new window. Finish the Google sign-in there.</li>
<li>Then press "Continue: authorize accounts" and tick ALL accounts on the consent page.</li></ol>
<p><small>To add a different cTrader ID, sign out at https://id.ctrader.com/ first or use a private window.</small></p>
<p><button id="g">Open Google sign-in</button>
<a id="gl" href="https://id.ctrader.com/connect/google?keepAuth=1" target="_blank" rel="noopener">(popup blocked? open this link)</a></p>
<p><a href="/ctrader/login"><button>Continue: authorize accounts</button></a></p>
<script>document.getElementById("g").addEventListener("click", function () {
  var w = window.open("https://id.ctrader.com/connect/google?keepAuth=1", "ctid", "width=520,height=720");
  if (w) { w.focus(); }
});</script>
<p><a href="/admin/">Back to the dashboard</a></p>""")

ACTION_HTML = _page("""<h1>{{ title }}: {{ "done" if ok else "not done" }}</h1>
{% for line in lines %}<p>{{ line }}</p>{% endfor %}
{% if back %}<p><a href="{{ back }}">Back to the collectors</a></p>{% endif %}
<p><a href="/admin/">Back to the dashboard</a></p>""")

DELETE_HTML = _page("""<h1>Delete cTrader ID {{ user_id }}</h1>
<p>This DESTROYS the token files of its accounts ({{ ids | join(", ") or "none" }}) and the ID record; there is no archive.
Deleting locally does not revoke the app grant in cTrader ID: do that at id.ctrader.com if needed.</p>
{% if blockers %}<p style="color:#b00">Blocked:</p><ul>{% for b in blockers %}<li>{{ b }}</li>{% endfor %}</ul>
{% else %}<form method="post" action="/admin/ctid/{{ user_id }}/delete">
<input type="hidden" name="csrf" value="{{ csrf }}">
<p>Type the cTrader ID to confirm: <input name="confirm_id" autocomplete="off" required></p>
<button>Delete cTrader ID {{ user_id }}</button></form>{% endif %}
<p><a href="/admin/">Cancel</a></p>""")

COLLECTOR_HTML = _page("""<h1>Make a collector for account {{ account }} ({{ host }})</h1>
{% if errors %}<div style="color:#b00"><ul>{% for e in errors %}<li>{{ e }}</li>{% endfor %}</ul></div>{% endif %}
{% for name, near in suggestions %}<p>Near "{{ name }}": {{ near | join(", ") or "(no similar names)" }}</p>{% endfor %}
<form method="post" action="/admin/collectors/new">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="account" value="{{ account }}">
<p>Broker (a-z 0-9, 2-32): <input name="broker" value="{{ broker }}" pattern="[a-z0-9]{2,32}" required></p>
<p>Symbols (cTrader names, 1-4):</p>
{% for i in range(1, 5) %}<p><input name="sym{{ i }}" value="{{ symbols[i - 1] if i <= symbols|length else '' }}" maxlength="24"></p>{% endfor %}
<button>Create collector(s)</button></form>
<p><a href="/admin/">Back to the dashboard</a></p>""")
