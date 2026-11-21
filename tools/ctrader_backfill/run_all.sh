#!/bin/sh
# Backfill the active broker(s) one after the other (one connection at a time). Re-runnable.
# BROKERS overrides the list (env files live in /etc/ctrader-collector/<broker>-XAUUSD.env).
cd "$(dirname "$0")/../.." || exit 1
PY=${PY:-/root/axioma-analytics/venv/bin/python}
for b in ${BROKERS:-icmarketssc-48664595}; do   # acgmarkets collector retired 2026-11-21; its history stays in ct_tick
  $PY -m tools.ctrader_backfill --env-file /etc/ctrader-collector/$b-XAUUSD.env --from "${FROM:-2025-12-11}" "$@" || exit 1
done
