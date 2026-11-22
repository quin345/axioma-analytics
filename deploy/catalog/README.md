# Strategy catalog

One TOML file per strategy template, listed on the admin page /admin/catalog and used by /admin/deploy
(ctrader_autotrade/ops/deploy_catalog.py renders the instance config; the root helper installs it).

- `[catalog]`: `id` (= file name), `title`, `description`, `timeframe` (1m, 5m, 15m, 30m, 1h), `strategy`,
  `max_trades_day_per_symbol` (risk.max_trades_day = this x the number of symbols; risk.max_positions = the
  number of symbols).
- `[strategy]`, `[risk]`, `[kill]`: the bot's settings (autotrade/config.py), without max_positions and
  max_trades_day.
- `[data]`: timing only (grace_s, retry_s, retries, deadline_s, timeout_s, freshness_s, gap_max_s). The source
  follows from the signals chosen on the form: only Binance signals -> `questdb_binance`, any collected cTrader
  stream -> `auto`.
- No account, no symbols, no secrets. A file with any other key is not listed.

The values are those of the existing configs: poc_reversion_4h-5m = config.toml / config.5m-bn.toml,
-15m = config.15m.toml, -30m = config.30m.toml, -1h = config.1h.toml, poc_reversion_1h-1m = config.1m.toml /
config.1m-bn.toml.
