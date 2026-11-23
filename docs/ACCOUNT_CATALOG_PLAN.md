# Plan: strategy catalog, multi-account cTrader, deploy from the admin page

Status: approved in principle (2026-11-22). Owner decisions:
- One token file per cTrader account (execution and data alike), not per consumer.
- Live trading allowed, with a typed confirmation of the account number on each live deployment.
- Deploy writes the config and unit, then starts the bot after a confirmation dialog.
- The admin app manages systemd units only through a narrow root-owned helper, allowed by sudoers.

## Phase 1: per-account tokens
- Token file per account: /etc/axioma/tokens/accounts/<ctidTraderAccountId>.json (0600, owner axioma).
- The admin OAuth flow connects a cTrader login; the app lists the accounts the token authorizes
  (ProtoOAGetAccountListByAccessTokenReq via the vendored library) and writes one file per account.
- Daily refresh iterates over all account files (one timer), under a per-file lock.
- The current collector.json and autotrade.json are migrated to their account files.

## Phase 2: autotrade reads its execution account from the account store
- New config: [execution] account = "<id>" (or the account store path). The account id and tokens come
  from the store, not from .env. Without the key, behaviour stays as today (.env).
- Reload-before-refresh under the account lock, so instances on one account never invalidate each other.

## Phase 3: collectors read from the account store
- The collector takes its account id and token from the account store (the copy in ctrader_collector/).

## Phase 4: strategy catalog and deploy page
- Catalog: strategy templates (timeframe, strategy, risk defaults) as TOML under deploy/catalog/ (since feat/strategy-artifacts: strategy artifacts research/strategy_catalog/<name>/strategy.toml, docs/STRATEGY_ARTIFACTS.md).
- Deploy form: strategy, signal source (Binance symbol, or a collected cTrader account and symbol),
  execution account (from the connected accounts), traded symbols (resolved by name on that account),
  instance name (unique, validated), host (demo or live).
- Live: requires typing the account number and the word LIVE; the page shows the exact config first.
- The app writes config.<name>.toml and a unit only through the sudo helper; the helper validates the
  name against ^[a-z0-9-]{3,32}$ and only accepts paths under the repo's ctrader_autotrade directory.
- Start after confirmation; stop and restart are separate buttons; PAUSE and KILL remain the bot's own.

## Phase 5: rollout
- Migrate ax5m-bn and ax1m-bn to the account store; keep the existing bots on .env until then.
- Every step has a flat-only restart rule and a rollback (restore the previous config and unit).

## Out of scope for now
- Automatic strategy selection, multiple strategies per instance, and any order placement from the
  admin page other than starting a bot.
