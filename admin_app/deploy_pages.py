"""HTML of the strategy artifact and deploy pages (Jinja, autoescaped by render_template_string). No token is ever shown."""
_PAGE = """<!doctype html><meta charset="utf-8"><title>Axioma admin</title>
<body style="font-family:sans-serif;max-width:72rem;margin:2rem auto">{% block b %}{% endblock %}</body>"""


def _page(body: str) -> str:
    return _PAGE.replace("{% block b %}{% endblock %}", body)


CATALOG_HTML = _page("""<h1>Strategy artifacts</h1>
<p>Each artifact is one strategy with its parameters baked in: the output of the research pipeline, or a bot that ran
before it (origin legacy). Every artifact is DEPLOYABLE (forward test / discretionary); the research verdict (grey)
and the bot gaps are information about the research outcome and never block a deploy. Deploy picks the symbols, a signal source per symbol and the execution account, and lets you change any
parameter. max_positions = number of symbols.</p>
<table border="1" cellpadding="5"><tr><th>Artifact</th><th>Origin</th><th>TF</th><th>Deploy status</th><th>Research verdict</th><th>Bot gaps</th>
<th>Description</th><th>Trades/day per symbol</th><th></th></tr>
{% for t in templates %}<tr><td><b>{{ t.title }}</b><br><small>{{ t.id }}</small></td><td>{{ t.origin }}</td><td>{{ t.timeframe }}</td>
<td><b style="{{ dstyle }}">{{ t.deploy_status }}</b><br><small>{{ t.deploy_purpose }}</small></td>
<td><span style="{{ style }}">{{ t.grade }}</span><br><small>{{ t.reason }}</small>
{% if t.id in card_names %}<br><a href="/admin/research/{{ t.id }}">research card</a>{% elif t.info.provenance %}<br><small>{{ t.info.provenance }}</small>{% endif %}</td>
<td>{% if t.gaps %}<ul style="margin:0;padding-left:1.2em">{% for g in t.gaps %}<li><small>{{ g }}</small></li>{% endfor %}</ul>{% else %}none{% endif %}</td>
<td>{{ t.description }}</td><td>{{ t.trades_per_symbol }}</td>
<td><a href="/admin/deploy?strategy={{ t.id }}{% if account %}&account={{ account }}{% endif %}"><button>Deploy...</button></a></td></tr>{% endfor %}</table>
{% if not templates %}<p>No artifacts found under research/strategy_catalog/.</p>{% endif %}
<p><a href="/admin/research">Research catalog</a> | <a href="/admin/instances">Autotrade instances</a> | <a href="/admin/">Dashboard</a></p>""")

DEPLOY_HTML = _page("""<h1>Deploy {{ t.title }}</h1>
<p><small>{{ t.id }} (origin {{ t.origin }}) - {{ t.description }}</small></p>
<p>Deploy status: <b style="{{ dstyle }}">{{ t.deploy_status }}</b> <small>{{ t.deploy_purpose }}</small><br>
Research verdict: <span style="{{ style }}">{{ t.grade }}</span> <small>{{ t.reason }}</small> (information only, it does not block the deploy)
{% if t.gaps %}<br>Bot gaps:<ul style="margin:0">{% for g in t.gaps %}<li><small>{{ g }}</small></li>{% endfor %}</ul>{% endif %}</p>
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
{% if same_ok or form.get('sig' ~ i) == 'same' %}<option value="same"{% if form.get('sig' ~ i) == 'same' %} selected{% endif %}>Same as execution account (its collected stream)</option>
{% endif %}<optgroup label="Binance USD-M (QuestDB bn_book_ticker)">{% for b in choices.binance %}<option value="bn:{{ b }}"{% if form.get('sig' ~ i) == 'bn:' ~ b %} selected{% endif %}>Binance {{ b }}</option>{% endfor %}</optgroup>
<optgroup label="cTrader collected streams (QuestDB ct_depth)">{% for b, a, sid, nm in choices.ctrader %}<option value="ct:{{ b }}:{{ a }}:{{ sid }}"{% if form.get('sig' ~ i) == 'ct:' ~ b ~ ':' ~ a ~ ':' ~ sid %} selected{% endif %}>{{ b }} account {{ a }} symbol id {{ sid }}{% if nm %} ({{ nm }}){% else %} (name unknown){% endif %}</option>{% endfor %}</optgroup>
</select></td></tr>{% endfor %}</table>
{% if t.info.suggested_symbol %}<p><small>Suggested for this artifact: {{ t.info.suggested_symbol }} (traded symbol on the execution account) with the signal feed {{ t.info.signal_feed }}.</small></p>
{% elif t.origin == "legacy" %}<p><small>Legacy artifacts read a cTrader signal. The collected cTrader account{% if data_accounts|length != 1 %}s are{% else %} is{% endif %}
{{ data_accounts | join(", ") or "(none collected in the last 24 h)" }}: choose its stream (e.g. XAUUSD, BTCUSD) under "cTrader collected streams" or a Binance source; the execution account may be a different (demo) account.</small></p>{% endif %}
<p><small>Only sources with data in the last 24 h are offered. Live accounts can be chosen as cTrader signal sources.</small></p>
<h3>Parameters</h3>
<p>The artifact's own values are filled in; change any of them to deploy with different parameters. A blank field keeps the
artifact's value (or the bot's default for a key the artifact does not set). Lists are comma separated ("none" = empty);
the bot's loader checks the values (keys and limits: docs/STRATEGY_ARTIFACTS.md "Bot keys").</p>
<table border="1" cellpadding="3"><tr><th>Parameter</th><th>Artifact value</th><th>Deploy with</th></tr>
{% for sec, key, f, val, art, kind in ovrows %}<tr><td>{{ sec }}.{{ key }} <small>({{ kind }})</small></td><td>{{ art or "(not set)" }}</td>
<td><input name="{{ f }}" value="{{ val }}" size="22" maxlength="80"></td></tr>{% endfor %}</table>
<button>Preview the config</button></form>
<p><a href="/admin/catalog">Back to the artifacts</a></p>""")

PREVIEW_HTML = _page("""<h1>Preview: deploy {{ s.name }}</h1>
<table border="1" cellpadding="5">
<tr><th>Strategy artifact</th><td>{{ s.strategy }} ({{ s.timeframe }} bars, origin {{ s.origin }})</td></tr>
<tr><th>Deploy status</th><td><b style="{{ dstyle }}">{{ s.deploy_status }}</b> <small>{{ s.deploy_purpose }}</small></td></tr>
<tr><th>Research verdict</th><td><span style="{{ style }}">{{ s.grade }}</span> <small>{{ s.reason }}</small> (information only)
{% if s.gaps %}<ul style="margin:0">{% for g in s.gaps %}<li><small>{{ g }}</small></li>{% endfor %}</ul>{% endif %}</td></tr>
<tr><th>Execution account</th><td>{% if s.live %}<b style="color:#b00">LIVE</b> {% else %}demo {% endif %}{{ s.account }}{% if s.broker %} ({{ s.broker }}){% endif %}</td></tr>
<tr><th>Host</th><td>{{ s.host }}</td></tr>
<tr><th>Symbols</th><td>{{ s.symbols | join(", ") }} (max_positions {{ s.risk.max_positions }}, max_trades_day {{ s.risk.max_trades_day }})</td></tr>
{% for sym, src in s.signals %}<tr><th>Signal {{ sym }}</th><td>{{ src }}</td></tr>{% endfor %}
</table>
<h3>Parameters: {{ s.n_changed }} changed from the artifact</h3>
<table border="1" cellpadding="3"><tr><th>Parameter</th><th>Artifact value</th><th>Deployed value</th></tr>
{% for path, art, dep, changed in s.params %}<tr{% if changed %} style="background:#fff3b0"{% endif %}><td>{{ path }}</td><td>{{ art }}</td><td>{% if changed %}<b>{{ dep }}</b>{% else %}{{ dep }}{% endif %}</td></tr>{% endfor %}</table>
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
<p><a href="/admin/deploy?strategy={{ strategy }}">Change the choices</a> | <a href="/admin/catalog">Artifacts</a></p>""")

RESULT_HTML = _page("""<h1>Deploy {{ name }}: {{ "done" if ok else "not done" }}</h1>
<p>{{ outcome }}</p>
<p><a href="/admin/instances">Autotrade instances</a> | <a href="/admin/catalog">Artifacts</a></p>""")
