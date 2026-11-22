# Admin app install (run as root; none of this has been run)

Prerequisite: DNS A record admin.axiomanalytics.info points at this server; the cTrader app's
redirect URIs include https://admin.axiomanalytics.info/data-collector/callback and
https://admin.axiomanalytics.info/auto-trade/callback. The code must be merged to main first.

```bash
# 1. user, group, directories
id axioma >/dev/null 2>&1 || useradd --system --home /nonexistent --shell /usr/sbin/nologin axioma
install -d -o root   -g axioma -m 0750 /etc/axioma
install -d -o axioma -g axioma -m 0700 /etc/axioma/tokens

# 2. cTrader app credentials (owner types the values; keep them out of shell history)
install -o root -g axioma -m 0640 /dev/null /etc/axioma/ctrader-app.env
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
cp deploy/admin-app/axioma-admin.service deploy/token-refresh-*.service deploy/token-refresh-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now axioma-admin.service
systemctl enable --now token-refresh-collector.timer token-refresh-autotrade.timer

# 6. nginx + TLS
cp deploy/admin-app/nginx-admin.axiomanalytics.info.conf /etc/nginx/sites-available/admin.axiomanalytics.info
ln -s /etc/nginx/sites-available/admin.axiomanalytics.info /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d admin.axiomanalytics.info
```

Then log in at https://admin.axiomanalytics.info/admin/ (system status: /admin/status) and press "Connect collector" / "Connect autotrade".
Note: setpass runs as root, so the users file is owned by root; step 4 sets the group.
The /root/axioma-analytics tree must be traversable by user axioma (or deploy a copy), otherwise the units fail.

## Phase 1: per-account token files (after feat/account-tokens is merged; none of this has been run)

Layout: /etc/axioma/tokens/accounts/<ctidTraderAccountId>.json (0600 axioma), plus <id>.json.prev,
<id>.json.lock and <id>.status.json (no secrets). The callback now writes these files only.

```bash
cd /root/axioma-analytics
# 1. the running admin app must load the new code (it writes account files from now on)
systemctl restart axioma-admin.service
# 2. one-shot migration of collector.json / autotrade.json (lists the accounts with each stored
#    access token; never deletes or edits the old files; writes <consumer>.migrated.json markers)
sudo -u axioma venv/bin/python -m token_refresh --migrate --host demo
ls -l /etc/axioma/tokens/accounts/        # one <id>.json per account; do not cat the files
# 3. new refresh timer; the legacy timers then only log outcome=migrated for migrated stores
cp deploy/token-refresh-accounts.service deploy/token-refresh-accounts.timer /etc/systemd/system/
systemctl daemon-reload
sudo -u axioma venv/bin/python -m token_refresh --accounts      # first run by hand: expect outcome=skipped (it refreshes only pairs with less than 24 h left)
systemctl enable --now token-refresh-accounts.timer
# 4. once both stores report migrated, the legacy timers can be disabled
systemctl disable --now token-refresh-collector.timer token-refresh-autotrade.timer
```

If step 2 reports outcome=list_failed for a store, nothing was written for it and its legacy refresh
continues unchanged; reconnect that login from the dashboard instead.

## Autotrade instance controls (after feat/instance-controls is merged; none of this has been run)

/admin/instances lists the ctrader-autotrade instances and offers Pause/Resume, Stop, Flatten and Delete.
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
  It is also refused for the default instance ax5m (config.toml; its state/ and logs/ hold the other
  instances' dirs).
- The configs are tracked by git: after a delete, the main checkout shows the config as deleted. Commit
  the removal (git rm), otherwise a later checkout restores the file and the page lists the instance again
  as "not installed".
- Daily reports under ctrader_autotrade/reports/<name>/ and the journald log stay where they are.
