#!/bin/sh
# Backfill the active broker(s) one after the other (one connection at a time). Re-runnable.
# BROKERS overrides the list (env files live in /etc/ctrader-collector/<broker>-XAUUSD.env; they supply the app
# credentials, host and symbol, the access token comes from the account store /etc/axioma/tokens/accounts/<account>.json).
cd "$(dirname "$0")/../.." || exit 1
PY=${PY:-/root/axioma-analytics/venv/bin/python}
for b in ${BROKERS:-icmarketssc-48449283}; do   # the live data account 48449283 (live host) since 2026-11-23; acgmarkets (2025-12-11..2026-11-20) and 48664595 history stays in ct_tick
  $PY -m tools.ctrader_backfill --env-file /etc/ctrader-collector/$b-XAUUSD.env --from "${FROM:-2025-12-11}" "$@" || exit 1
done
