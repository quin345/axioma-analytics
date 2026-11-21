#!/bin/sh
# Backfill both brokers one after the other (one connection at a time). Re-runnable.
cd "$(dirname "$0")/../.." || exit 1
PY=${PY:-/root/axioma-analytics/venv/bin/python}
for b in icmarketssc-48664595 acgmarkets-49208255; do
  $PY -m tools.ctrader_backfill --env-file /etc/ctrader-collector/$b-XAUUSD.env --from "${FROM:-2025-12-11}" "$@" || exit 1
done
