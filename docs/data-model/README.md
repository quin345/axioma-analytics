# Data model documentation

The data model of the Axioma platform, in three levels. Read them in order; each level refines the one before it.

| Level | File | Answers | Written by |
| --- | --- | --- | --- |
| Conceptual | [CONCEPTUAL.md](CONCEPTUAL.md) | What things does the platform know about, and how do they relate? No keys, no types, no engine. | by hand |
| Logical | [LOGICAL.md](LOGICAL.md) | Which attributes and identifiers does each entity have, at what grain, with which relationships and rules? Independent of the engine. | by hand |
| Physical | [PHYSICAL.md](PHYSICAL.md) | Which engine holds each entity, how are tables keyed, partitioned, compressed and retained, and what loads them? | by hand |
| Physical catalog | [PHYSICAL_CATALOG.md](PHYSICAL_CATALOG.md) | Every table and column as it exists now (Fabric SQL, QuestDB, SQLite). | **generated** |
| Slice | [tick-analytics/](tick-analytics/README.md) | The same levels for the tick data analytics only (cTrader depth, spot, historical ticks, to the terminal panels), with requirements, data flow and quality. | by hand |

## Traceability

Every conceptual entity appears in LOGICAL.md under the same name, and every logical entity lists the physical tables that
implement it. To find the table behind a concept, go from CONCEPTUAL.md to the LOGICAL.md entry, then to the "Physical" line
of that entry, then to the table in PHYSICAL_CATALOG.md.

## Keeping it current

- PHYSICAL_CATALOG.md is generated from the live catalogs. Regenerate it after any change to a table:

  ```bash
  venv/bin/python -m tools.datamodel.gen_physical
  ```

  It needs the repo `.env` (Fabric), the local QuestDB on port 9000, and `webapp/data/axioma.db`. A source that is not
  reachable is reported in its section and the rest is still rendered.
- A change that adds or alters an entity, a key or a relationship updates CONCEPTUAL.md and LOGICAL.md first, then the
  table, then PHYSICAL.md and the regenerated catalog. `docs/SYSTEM_MAP.md` carries the current state of the services;
  this folder carries the structure of the data.
- Decisions about storage design (why PK rowstore, why `IGNORE_DUP_KEY`, retention) live in `docs/DATA_PLATFORM.md`; PHYSICAL.md
  summarises them and links there.

## Scope and known limits

- Covered: market data (cTrader, Binance), derived bars and microstructure metrics, volume-at-price, reference series (FRED),
  positioning (CFTC), the trading warehouse (`at_*`), data-platform operations tables, and the news embeddings store.
- Covered in depth in a separate folder: the tick data analytics slice, see [tick-analytics/](tick-analytics/README.md).
- Not covered: the per-bot journals (`ctrader_autotrade/state/<instance>/autotrade.db`, mirrored into `trading.at_*`), the
  webapp's browser-side state, Kusto (history only, retired).
- Some tables were added on branches that are not yet merged: `bars.ctrader_ohlcv`, `bars.ctrader_ohlcv_progress`
  (branch `feat/ctrader-xauusd-bars`) and `market.fred_daily`, `market.cftc_*` (branch `feat/research-data`). They exist in
  Fabric now; their code is not on `main` until those branches are merged.
- `meta.datasets` is an older inventory of loaded datasets and does not list the newer tables. Treat PHYSICAL_CATALOG.md as
  the inventory.
