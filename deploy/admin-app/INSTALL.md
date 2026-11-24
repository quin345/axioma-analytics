# Admin app install (run as root)

State on this host (checked read-only 2026-11-24): everything below is installed. `axioma-admin.service` matches
`deploy/admin-app/axioma-admin.service`, the three root helpers in `/usr/local/sbin/` are byte-identical to their repo
files, the three sudoers files are in `/etc/sudoers.d/`, and `token-refresh-accounts.timer` is enabled. The sections
are the steps for a fresh host or for re-installing after a change.

Prerequisite: DNS A record admin.axiomanalytics.info points at this server; the cTrader app's
redirect URIs include https://admin.axiomanalytics.info/data-collector/callback and
https://admin.axiomanalytics.info/auto-trade/callback. The code must be merged to `main` first (the units run from `/root/axioma-analytics`).

```bash
# 1. user, group, directories
id axioma >/dev/null 2>&1 || useradd --system --home /nonexistent --shell /usr/sbin/nologin axioma
install -d -o root   -g axioma -m 0750 /etc/axioma
install -d -o axioma -g axioma -m 0700 /etc/axioma/tokens

# 2. cTrader app credentials (owner types the values; keep them out of shell history)
# Only on a first install: re-running this line on a live host EMPTIES the file and breaks token refresh (2026-11-23).
[ -s /etc/axioma/ctrader-app.env ] || install -o root -g axioma -m 0640 /dev/null /etc/axioma/ctrader-app.env
${EDITOR:-nano} /etc/axioma/ctrader-app.env     # CTRADER_APP_CLIENT_ID=...  CTRADER_APP_CLIENT_SECRET=...

# 3. session signing key
install -o root -g axioma -m 0640 /dev/null /etc/axioma/admin_session.key
head -c 48 /dev/urandom | base64 > /etc/axioma/admin_session.key

# 3b. system status proxy secret (shared with the web app, which reads it from the same file):
#     /admin/status fetches http://127.0.0.1:8000/api/status with this value as X-Status-Proxy
install -o root -g axioma -m 0640 /dev/null /etc/axioma/status_proxy.key
head -c 32 /dev/urandom | base64 > /etc/axioma/status_proxy.key
# the web app (gunicorn "axioma", user axioma) reads it too via the group; restart axioma and axioma-admin afterwards

# 4. admin account (prompts for the password; file ends up 0640 root:axioma)
cd /root/axioma-analytics && venv/bin/python -m admin_app.setpass --user NAME
chgrp axioma /etc/axioma/admin_users.json && chmod 0640 /etc/axioma/admin_users.json

# 5. units (the axioma user must be able to read the repo and venv)
cp deploy/admin-app/axioma-admin.service /etc/systemd/system/
# (the token refresh timer is installed in the section "Per-account token files" below)
systemctl daemon-reload
systemctl enable --now axioma-admin.service

# 6. nginx + TLS
cp deploy/admin-app/nginx-admin.axiomanalytics.info.conf /etc/nginx/sites-available/admin.axiomanalytics.info
ln -s /etc/nginx/sites-available/admin.axiomanalytics.info /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d admin.axiomanalytics.info
```

Then log in at https://admin.axiomanalytics.info/admin/ (system status: /admin/status; collectors: /admin/collectors; autotrade
instances: /admin/instances; strategy catalog: /admin/catalog; deploy: /admin/deploy; research cards: /admin/research) and
connect a cTrader ID from the dashboard (the OAuth callbacks are `/data-collector/callback` and `/auto-trade/callback`).
Note: setpass runs as root, so the users file is owned by root; step 4 sets the group.
The /root/axioma-analytics tree must be traversable by user axioma (or deploy a copy), otherwise the units fail.

## Per-account token files

Layout: /etc/axioma/tokens/accounts/<ctidTraderAccountId>.json (0600 axioma), plus <id>.json.prev,
<id>.json.lock and <id>.status.json (no secrets). The OAuth callback writes these files only; the legacy
`collector.json` / `autotrade.json` stores, their refresh units and the one-shot `--migrate` step were removed on
2026-11-23 (`python -m token_refresh --migrate` still exists in code but there is nothing left to migrate).
Collectors and bots read their own account's file; the refresher touches only pairs with less than 72 h left.

```bash
cd /root/axioma-analytics
cp deploy/token-refresh-accounts.service deploy/token-refresh-accounts.timer /etc/systemd/system/
systemctl daemon-reload
sudo -u axioma venv/bin/python -m token_refresh --accounts      # first run by hand: expect outcome=skipped
systemctl enable --now token-refresh-accounts.timer
ls -l /etc/axioma/tokens/accounts/        # one <id>.json per account; do not cat the files
```

`deploy/` still holds `token-refresh-collector.*` and `token-refresh-autotrade.*` (legacy, not installed; do not
install them).

## Autotrade instance controls

/admin/instances lists the ctrader-autotrade instances and offers Pause/Resume, Start (a stopped unit), Stop, Flatten and
Delete.
Every action runs ONE root helper, /usr/local/sbin/autotrade-ctl (a copy of
ctrader_autotrade/ops/autotrade_ctl.py), via sudo with a fixed argv. Until steps 2-5 are done the page
lists the instances and every action answers "helper failed".

```bash
cd /root/axioma-analytics
# 1. bots on the stop-mode code (they write state/<dir>/CONTROL.json at start). Until an instance is restarted
#    the helper allows only "Stop: close positions" and Flatten for it (a plain stop flattens:
#    close_on_shutdown = true). A restart flattens too, so restart each one when that is acceptable:
systemctl restart ctrader-autotrade-5m-bn      # and the other ctrader-autotrade* units, one at a time

# 2. the helper: a root-owned copy (the repo file is never run as root); re-install after every change to it
install -o root -g root -m 0755 ctrader_autotrade/ops/autotrade_ctl.py /usr/local/sbin/autotrade-ctl

# 3. sudoers: one line, user axioma may run exactly that file as root without a password
visudo -cf deploy/admin-app/sudoers.d/axioma-autotrade-ctl
install -o root -g root -m 0440 deploy/admin-app/sudoers.d/axioma-autotrade-ctl /etc/sudoers.d/axioma-autotrade-ctl
visudo -c

# 4. archive dir (delete moves unit file, config, state and logs here) and the helper's log dir
install -d -o root -g root -m 0700 /root/axioma-archive
install -d -m 0775 /var/log/axioma              # exists already; the log is /var/log/axioma/autotrade-ctl.log

# 5. admin unit: NoNewPrivileges removed (sudo needs it), write paths for the helper, gunicorn --timeout 90
cp deploy/admin-app/axioma-admin.service /etc/systemd/system/axioma-admin.service
systemctl daemon-reload && systemctl restart axioma-admin.service

# 6. nginx: the installed site file carries certbot's 443 lines, so do NOT copy the repo file over it;
#    add this line inside "location /" of /etc/nginx/sites-available/admin.axiomanalytics.info:
#        proxy_read_timeout 90s;
nginx -t && systemctl reload nginx

# 7. smoke test (read-only: refuses while the bot runs, else asks the broker for counts)
sudo -u axioma sudo -n /usr/local/sbin/autotrade-ctl delete-check ax1h
tail -n 3 /var/log/axioma/autotrade-ctl.log
```

Notes:
- Delete is refused while the unit runs; stop it first (the Stop form asks what happens to the orders).
  The default instance ax5m (config.toml, unit ctrader-autotrade.service) can be deleted too: its state/ and
  logs/ hold the other instances' dirs, so only config.toml, the unit and the top-level regular files of
  state/ and logs/ are archived (sub-directories stay), and ax5m / axq-poc4h-v1 remain reserved names. This
  needs the helper of 2026-11-23 or later: re-install it after the merge with the step 4 command
  (`install -o root -g root -m 0755 ctrader_autotrade/ops/autotrade_ctl.py /usr/local/sbin/autotrade-ctl`)
  and restart the admin app. After deleting ax5m, `git rm ctrader_autotrade/config.toml` in the main checkout.
- The configs are tracked by git: after a delete, the main checkout shows the config as deleted. Commit
  the removal (git rm), otherwise a later checkout restores the file and the page lists the instance again
  as "not installed".
- Daily reports under ctrader_autotrade/reports/<name>/ and the journald log stay where they are.

## Strategy catalog and deploy

/admin/catalog lists the strategy artifacts (research/strategy_catalog/<name>/strategy.toml: the `poc_reversion_*` bot
artifacts and the strategy_factory strategies, with research grade and bot gaps as information only); /admin/deploy?strategy=<name> builds an instance
(and may override any [strategy] / [risk] / [kill] parameter, validated with the bot's loader)
(name, execution account, symbols, a signal source per symbol), POST /admin/deploy/preview shows the exact TOML and a
parameter table (artifact value / deployed value),
and POST /admin/deploy/confirm stages it as ctrader_autotrade/staging/<name>.toml and runs
`sudo -n /usr/local/sbin/autotrade-ctl deploy <name>`. The helper validates the staged file (structure, then
`autotrade --config <root-owned copy> check`), writes ctrader_autotrade/config.<name>.toml and
/etc/systemd/system/ctrader-autotrade-<name>.service (from deploy/ctrader-autotrade-template.service),
daemon-reload, `autotrade probe --require-symbols` (read-only; a failure removes config and unit again), then
`systemctl enable --now`. Deployed instances use `[execution] account = "<id>"`: the bot reads that account's
token pair from /etc/axioma/tokens/accounts/<id>.json (clientID/clientSecret still from ctrader_autotrade/.env).
Live accounts are refused: the bot is demo-only (see the README of ctrader_autotrade, "[execution]").

```bash
cd /root/axioma-analytics
# 1. the bot's code (new: autotrade check, probe --require-symbols, [execution]); no running bot needs a restart
#    for this: the existing configs have no [execution] table and behave as before
ctrader_autotrade/.venv/bin/autotrade --config ctrader_autotrade/config.5m-bn.toml check   # expect "config ok"

# 2. the helper changed (new action "deploy"): re-install the root-owned copy
install -o root -g root -m 0755 ctrader_autotrade/ops/autotrade_ctl.py /usr/local/sbin/autotrade-ctl
/usr/local/sbin/autotrade-ctl deploy nothing-here; echo "exit $?"    # expect one "refused: ..." line, exit 1

# 3. the staging directory: written by the admin app (user axioma), read by the helper (root)
install -d -o axioma -g axioma -m 0750 ctrader_autotrade/staging

# 4. the admin app loads the new pages (sudoers is unchanged: still exactly /usr/local/sbin/autotrade-ctl)
systemctl restart axioma-admin.service

# 5. nginx: deploy waits up to 85 s for the helper (check + probe + start). proxy_read_timeout 90s from the
#    instance-controls step covers it; nothing to change if that line is in place.
```

Notes:
- The unit template allows a deployed bot to write /etc/axioma/tokens/accounts (ReadWritePaths): when the
  broker rejects its token and the daily refresh has not rotated the pair, the bot refreshes over its own
  connection and writes the new pair back to its own account file under <id>.json.lock (keeping .prev, mode
  0600, owner axioma). A pair shared by several account files is never refreshed by a bot (SAFE instead).
- Signal sources offered are only those with data in the last 24 h (QuestDB bn_book_ticker / ct_depth); stream
  names come from deploy/ctrader_streams.toml plus the host overlay /etc/axioma/ctrader_streams.local.toml, keyed by
  (broker, account, symbol_id) (collector-ctl adds the overlay entry itself). On weekends XAUUSD has
  no rows, so XAUUSD streams are not offered then.
- Instance names: 3-16 characters of a-z 0-9 - (16 = the bot's order-label limit), unique against every
  config's instance name and legacy labels and every ctrader-autotrade-*.service.
- A deploy log line goes to /var/log/axioma/autotrade-ctl.log (action=deploy instance=<name> outcome=...).
- After a deploy the main checkout has an untracked ctrader_autotrade/config.<name>.toml: commit it (git add) so
  the instance's config is versioned like the others.

### Artifact catalog and parameter overrides (re-install steps after a change)

```bash
cd /root/axioma-analytics
# 1. the helper now also checks that [strategy] holds only known keys: re-install the root-owned copy
install -o root -g root -m 0755 ctrader_autotrade/ops/autotrade_ctl.py /usr/local/sbin/autotrade-ctl
/usr/local/sbin/autotrade-ctl deploy nothing-here; echo "exit $?"    # expect one "refused: ..." line, exit 1
# 2. the admin app loads the new catalog, pages and the bot's config module (stdlib only)
systemctl restart axioma-admin.service
# 3. check: /admin/catalog lists the artifacts in research/strategy_catalog/; /admin/deploy?strategy=poc_reversion_4h-5m shows the
#    parameter table; preview a deploy without changing anything: "0 changed from the artifact"
```

The templates deploy/catalog/*.toml moved to research/strategy_catalog/<name>/strategy.toml (same values; a legacy
artifact renders the same config as before). Nothing else on this machine changes: no running bot is restarted, no
sudoers or nginx change. The bot code of phase A (the role keys) takes effect for an instance only when it sets one of
them and is restarted.

## cTrader collector control

The collectors page (`/admin/collectors`, data from `GET /admin/api/collectors`) lists every collector with its
state and offers, per cTrader collector, Stop (confirm), Start and Remove (type the name), and per connected
account an "Add cTrader collector" link (`/admin/collectors/new?account=<id>`, `POST /admin/collectors/new`, up to 4
symbols per submit). Stopped collectors that still have an env file stay listed. Stop and Remove are refused while a
running autotrade bot takes its signal from that collector (`admin_app/collector_guard.py`).

All of it runs through a root helper, `ctrader_collector/ops/collector_ctl.py`, installed as
`/usr/local/sbin/collector-ctl` (fixed argv `list | create | stop | start | remove`, one outcome line, log
`/var/log/axioma/collector-ctl.log`, lock `/run/collector-ctl.lock`). An instance is
`<broker>-<ctidTraderAccountId>-<SYMBOL>`; the helper writes `/etc/ctrader-collector/<instance>.env` (root 0600,
`SINK=bus`), adds or retires the stream (keyed by broker, account, symbol id) in the overlay
`/etc/axioma/ctrader_streams.local.toml` (outside git; the deploy page reads it on top of
`deploy/ctrader_streams.toml`) and enables or disables `ctrader-collector@<instance>`. Any account that has a token
file under /etc/axioma/tokens/accounts/ can be collected. Only the helper (root, via sudo) touches these files.
Which binary runs the unit (Rust `ct-collector` via the `rust.conf` drop-in, or the Python collector) is a unit
drop-in matter, not the helper's: see `ctrader_collector/README.md`.

```bash
cd /root/axioma-analytics
install -o root -g root -m 0755 ctrader_collector/ops/collector_ctl.py /usr/local/sbin/collector-ctl
visudo -cf deploy/admin-app/sudoers.d/axioma-collector-ctl
install -o root -g root -m 0440 deploy/admin-app/sudoers.d/axioma-collector-ctl /etc/sudoers.d/axioma-collector-ctl
visudo -c
[ -e /etc/axioma/ctrader_streams.local.toml ] || install -o root -g axioma -m 0640 /dev/null /etc/axioma/ctrader_streams.local.toml
systemctl restart axioma-admin.service
sudo -u axioma sudo -n /usr/local/sbin/collector-ctl list
/usr/local/sbin/collector-ctl create 1 demo x BAD; echo "exit $?"   # expect refused, exit 1
```

Notes:
- Re-install the root-owned helper after every change to the repo file.
- `create` refuses without a token file for the account, when the host does not match the account's demo/live
  flag, when the instance env exists, or above 16 env files. A new unit that fails or restarts within 15 s is
  rolled back (disabled, env and streams entry removed).
- `stop` = disable --now and mark the stream retired in the overlay; `start` unmarks, enables and polls 15 s.
  `remove` is refused unless the unit is inactive or failed, or while the tick backfill reads the env; it moves
  the env into `/root/axioma-archive/collector-<instance>-<UTC>/` and marks the stream retired.
- The helper writes the app client id/secret into the new env files and never prints or logs them.

## Binance collector control

The same collectors page stops, starts, removes and adds Binance collectors (routes `/admin/binance-collectors/new` and `/admin/binance-collectors/<SYMBOL>/<action>`) through a third root
helper, `binance_collector/ops/binance_collector_ctl.py`, installed as `/usr/local/sbin/binance-collector-ctl`
(fixed argv `list | create|stop|start|remove <SYMBOL>`, one outcome line, log
`/var/log/axioma/binance-collector-ctl.log`, lock `/run/binance-collector-ctl.lock`). It writes
`/etc/binance-collector/<SYMBOL>.env` from fixed content (`QUESTDB_HTTP=http://127.0.0.1:9000`, `SINK=bus`; root
0644, no secrets) and runs `systemctl enable --now|disable [--now] binance-collector@<SYMBOL>`. It does no network
access: the admin app checks the symbol against Binance exchangeInfo (a TRADING perpetual) first. The cTrader and
Binance Stop/Remove routes refuse while a running autotrade bot takes its signal from that collector.

```bash
cd /root/axioma-analytics
install -o root -g root -m 0755 binance_collector/ops/binance_collector_ctl.py /usr/local/sbin/binance-collector-ctl
visudo -cf deploy/admin-app/sudoers.d/axioma-binance-collector-ctl
install -o root -g root -m 0440 deploy/admin-app/sudoers.d/axioma-binance-collector-ctl /etc/sudoers.d/axioma-binance-collector-ctl
visudo -c
install -d -o root -g root -m 0775 /var/log/axioma        # exists already (collector-ctl); no-op then
systemctl restart axioma-admin.service
sudo -u axioma sudo -n /usr/local/sbin/binance-collector-ctl list                 # one JSON line, one row per env file
/usr/local/sbin/binance-collector-ctl create solusdt; echo "exit $?"             # expect usage error, exit 2
sudo -u axioma /usr/local/sbin/binance-collector-ctl list; echo "exit $?"        # expect refused (not root), exit 1
```

Notes:
- Re-install the root-owned helper after every change to the repo file.
- SYMBOL is `[A-Z0-9]{1,16}` followed by `USDT` or `USDC` (5-20 characters); anything else is a usage error.
- `create` refuses when the env file exists (use Start), when the unit is already running, without the unit template
  `/etc/systemd/system/binance-collector@.service`, or above 12 collectors (env files plus loaded units). A unit that
  fails, is in auto-restart or has restarted within 15 s is rolled back (disabled, env removed). `start` stops a unit
  that comes up that way again. `remove` is refused unless the unit is inactive or failed and moves the env file and
  any drop-in dir `binance-collector@<SYMBOL>.service.d` into `/root/axioma-archive/binance-collector-<SYMBOL>-<UTC>/`.
- `/etc/binance-collector` must be a real directory owned by root and not world-writable (today 0775 root:root);
  env files or drop-ins that are symlinks are refused, never followed.
- No CPU drop-in is written: a symbol as busy as BTCUSDT/ETHUSDT still needs the `CPUQuota=150%` drop-in by hand
  (docs/OPERATIONS.md section 1, step 3).

## Helper audit log rotation

The helpers (`collector-ctl`, `binance-collector-ctl`, `autotrade-ctl`) append to `/var/log/axioma/<helper>.log`, opening the file per write, so a plain rename rotation is safe:

```bash
install -m 644 -o root -g root /root/axioma-analytics/deploy/axioma-helpers.logrotate /etc/logrotate.d/axioma-helpers
logrotate -d /etc/logrotate.d/axioma-helpers   # dry run: no errors, three logs considered
```
