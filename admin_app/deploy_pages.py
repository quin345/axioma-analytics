"""HTML of the catalog and deploy pages (Jinja, autoescaped by render_template_string). No token is ever shown."""
_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin</title>
<body style="font-family:sans-serif;max-width:72rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


CATALOG_HTML = _page("""<h1>Strategy catalog</h1>
<p>Each template holds the strategy, risk, kill-switch and data-timing defaults of one existing bot. Deploy picks
the symbols, a signal source per symbol and the execution account. max_positions = number of symbols.</p>
<table border="1" cellpadding="5"><tr><th>Template</th><th>TF</th><th>Description</th><th>Trades/day per symbol</th><th></th></tr>
{% for t in templates %}<tr><td><b>{{ t.title }}</b><br><small>{{ t.id }}</small></td><td>{{ t.timeframe }}</td>
<td>{{ t.description }}</td><td>{{ t.trades_per_symbol }}</td>
<td><a href="/admin/deploy?strategy={{ t.id }}"><button>Deploy...</button></a></td></tr>{% endfor %}</table>
{% if not templates %}<p>No templates found under deploy/catalog/.</p>{% endif %}
<p><a href="/admin/instances">Autotrade instances</a> | <a href="/admin/">Dashboard</a></p>""")

DEPLOY_HTML = _page("""<h1>Deploy {{ t.title }}</h1>
<p><small>{{ t.id }} - {{ t.description }}</small></p>
{% if errors %}<div style="color:#b00"><p>Not deployable yet:</p><ul>{% for e in errors %}<li>{{ e }}</li>{% endfor %}</ul></div>{% endif %}
{% if choices.error %}<p style="color:#b00">QuestDB could not be asked for the collected streams ({{ choices.error }}): no signal source can be chosen.</p>{% endif %}
<form method="post" action="/admin/deploy/preview">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="strategy" value="{{ t.id }}">
<p>Instance name (3-16 characters: a-z 0-9 -; it is the order label): <input name="name" value="{{ form.name or '' }}" required pattern="[a-z0-9][a-z0-9-]+" maxlength="16"></p>
<p>Execution account:<br>
{% for a in accounts %}<label><input type="radio" name="account" value="{{ a.account_id }}"{% if not a.tradable %} disabled{% endif %}{% if form.account == a.account_id %} checked{% endif %}>
{{ a.account_id }} ({{ "LIVE" if a.is_live else "demo" }}{% if a.broker %}, {{ a.broker }}{% endif %}{% if a.trader_login is not none %}, login {{ a.trader_login }}{% endif %})
{% if a.note %}<b>{{ a.note }}</b>{% endif %}</label><br>{% endfor %}
{% if not accounts %}No connected accounts: connect one on the dashboard first.{% endif %}</p>
<p>Symbols to trade (cTrader names on the execution account) and the signal source of each:</p>
<table border="1" cellpadding="4"><tr><th>#</th><th>Symbol</th><th>Signal source</th></tr>
{% for i in rows %}<tr><td>{{ i }}</td><td><input name="sym{{ i }}" value="{{ form.get('sym' ~ i, '') }}" maxlength="20" placeholder="e.g. BTCUSD"></td>
<td><select name="sig{{ i }}"><option value="">-</option>
<option value="same"{% if form.get('sig' ~ i) == 'same' %} selected{% endif %}>Same as execution account (its collected stream)</option>
<optgroup label="Binance USD-M (QuestDB bn_book_ticker)">{% for b in choices.binance %}<option value="bn:{{ b }}"{% if form.get('sig' ~ i) == 'bn:' ~ b %} selected{% endif %}>Binance {{ b }}</option>{% endfor %}</optgroup>
<optgroup label="cTrader collected streams (QuestDB ct_depth)">{% for a, sid, nm in choices.ctrader %}<option value="ct:{{ a }}:{{ sid }}"{% if form.get('sig' ~ i) == 'ct:' ~ a ~ ':' ~ sid %} selected{% endif %}>account {{ a }} symbol id {{ sid }}{% if nm %} ({{ nm }}){% endif %}</option>{% endfor %}</optgroup>
</select></td></tr>{% endfor %}</table>
<p><small>Only sources with data in the last 24 h are offered. Live accounts can be chosen as cTrader signal sources.</small></p>
<button>Preview the config</button></form>
<p><a href="/admin/catalog">Back to the catalog</a></p>""")

PREVIEW_HTML = _page("""<h1>Preview: deploy {{ s.name }}</h1>
<table border="1" cellpadding="5">
<tr><th>Strategy</th><td>{{ s.strategy }} ({{ s.timeframe }} bars)</td></tr>
<tr><th>Execution account</th><td>{% if s.live %}<b style="color:#b00">LIVE</b> {% else %}demo {% endif %}{{ s.account }}{% if s.broker %} ({{ s.broker }}){% endif %}</td></tr>
<tr><th>Host</th><td>{{ s.host }}</td></tr>
<tr><th>Symbols</th><td>{{ s.symbols | join(", ") }} (max_positions {{ s.risk.max_positions }}, max_trades_day {{ s.risk.max_trades_day }})</td></tr>
{% for sym, src in s.signals %}<tr><th>Signal {{ sym }}</th><td>{{ src }}</td></tr>{% endfor %}
</table>
<p>This exact file is written as ctrader_autotrade/config.{{ s.name }}.toml (sha256 {{ sha[:16] }}):</p>
<pre style="background:#f4f4f4;padding:8px;border:1px solid #ccc">{{ toml }}</pre>
<p>Deploy: the helper validates the file with the bot's loader, writes it and the unit ctrader-autotrade-{{ s.name }}.service,
runs a read-only probe (every symbol must resolve on account {{ s.account }}; a failed probe removes both again), then
enables and starts the bot (demo orders).</p>
<form method="post" action="/admin/deploy/confirm"
 onsubmit="return confirm('Deploy and START {{ s.name }} on account {{ s.account }}? It will send orders.')">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="token" value="{{ token }}">
{% if s.live %}<p style="color:#b00">LIVE account. Type the account number and the word LIVE to confirm:<br>
Account number: <input name="typed_account" autocomplete="off" required> Word: <input name="typed_word" autocomplete="off" required></p>{% endif %}
<button>Deploy and start {{ s.name }}</button></form>
<p><a href="/admin/deploy?strategy={{ strategy }}">Change the choices</a> | <a href="/admin/catalog">Catalog</a></p>""")

RESULT_HTML = _page("""<h1>Deploy {{ name }}: {{ "done" if ok else "not done" }}</h1>
<p>{{ outcome }}</p>
<p><a href="/admin/instances">Autotrade instances</a> | <a href="/admin/catalog">Catalog</a></p>""")
