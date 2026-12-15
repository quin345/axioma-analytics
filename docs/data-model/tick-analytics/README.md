# Tick analytics data model

The data model of one slice of the platform: the **tick data analytics** of the Axioma app, from the cTrader feed to the terminal
panels. It refines the platform-wide model in [`../`](../README.md) for this slice only and follows its conventions.

## Scope

In scope: cTrader depth, spot and historical tick ingestion; their storage (NATS, QuestDB, Fabric); the analytics computed from
them (`webapp/analytics.py`, `webapp/export_flat.py`, `webapp/build_vap.py`); the API routes (`webapp/app.py`) and terminal panels
(`terminal/src/panels`) that serve them.

Out of scope: OHLCV trendbars (`bars.ctrader_ohlcv`), macro and positioning series, autotrade bots and the trading warehouse
(`at_*`), Binance 5-minute data and the Binance venue's own analytics (`webapp/binance_source.py`), the admin app. Binance appears
only where the venue-comparison card reads it.

"Tick" in this slice has three meanings, kept apart throughout:

| Term | Meaning | Table |
| --- | --- | --- |
| Quote event | One depth-of-market event with the book snapshot after it; what every analytic is built on | `ct_depth` |
| Spot quote | One best bid/ask change from the spot stream | `ct_spot` |
| Historical tick | One bid or ask price from the Open API history, back-filled | `market.ct_tick` |

## Index

| Level | File | Answers |
| --- | --- | --- |
| Requirements | [01-REQUIREMENTS.md](01-REQUIREMENTS.md) | Which business questions do the tick analytics answer, and which route, panel and function serves each? |
| Conceptual | [02-CONCEPTUAL.md](02-CONCEPTUAL.md) | What things does the slice know about, and how do they relate? |
| Logical | [03-LOGICAL.md](03-LOGICAL.md) | Attributes, identifiers, grain, cardinality and business rules of each entity, independent of the engine. |
| Physical | [04-PHYSICAL.md](04-PHYSICAL.md) | Exact tables, columns, keys, partitioning, retention and row counts per store; logical-to-physical mapping. |
| Flows and lineage | [05-DATA-FLOW.md](05-DATA-FLOW.md) | Which process moves a tick from the broker to a panel, at what rate, and what happens on a stall. |
| Quality | [06-QUALITY-AND-ISSUES.md](06-QUALITY-AND-ISSUES.md) | Which rules and checks protect the data, and which defects are observed. |

## Modelling process

1. **Requirements and questions.** List the questions the analytics answer and map each to route, panel and function (01).
2. **Conceptual.** Name the entities and relationships in business terms (02).
3. **Logical.** Give each entity its identifier, attributes, grain, cardinality and rules (03).
4. **Physical.** Map each entity to tables per store with types, keys, partitioning and retention (04).
5. **Flows and lineage.** Trace each table to the process that writes it and each panel to the tables it reads (05), then record the quality rules and issues (06).

Each level may only use names defined by the level before it. The physical column lists are copied from
[`../PHYSICAL_CATALOG.md`](../PHYSICAL_CATALOG.md) (generated 2026-12-14) and checked against the DDL in code.

## Keeping it current

- A change to a tick table, key, route or analytic starts in 01-03, then 04, then 05-06. Regenerate the catalog first
  (`venv/bin/python -m tools.datamodel.gen_physical`) and re-copy the affected tables and row counts into 04.
- Row counts in 04 are approximate values of the 2026-12-14 catalog; they are not live.
- Rates and volumes in 05 are dated; replace them with a new dated measurement, do not edit them silently.
- Update the stale-line checks in 06 when an issue is fixed: move it out of "Observed issues" and into
  `docs/CHANGELOG.md`.

## Scope and known limits

- QuestDB has no row counts in the catalog, so none are given for QuestDB tables; its retention is 47 hours.
- `ct_spot` is stored but no webapp route reads it (checked in `webapp/`); it feeds research only through the Fabric table.
- Only the broker `icmarketssc` is listed by the webapp (`CTRADER_BROKER`, `webapp/app.py`); other brokers' data is stored but not served.
- Facts that could not be checked from the repository are marked "not verified".
