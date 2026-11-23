# Strategy catalog (moved)

The strategy catalog is `research/strategy_catalog/`: one folder per strategy, `<name>/strategy.toml` (the strategy
artifact: parameters baked in, origin "research" or "legacy", research grade, bot gaps). The five templates that were
here (`poc_reversion_4h-5m`, `-15m`, `-30m`, `-1h`, `poc_reversion_1h-1m`; the bots ax5m / ax5m-bn, ax15m, ax30m, ax1h,
ax1m / ax1m-bn) are the legacy artifacts `research/strategy_catalog/<id>/strategy.toml`, with every value unchanged.

Format, origin, parameter overrides and the research -> artifact -> deploy flow: `docs/STRATEGY_ARTIFACTS.md`.
The admin page `/admin/catalog` lists every artifact and `/admin/deploy?strategy=<name>` deploys it
(`ctrader_autotrade/ops/deploy_catalog.py` loads and renders; the root helper installs).
