# Conceptual model

What the platform knows about, in business terms. No keys, no types, no storage engine. The next level,
[LOGICAL.md](LOGICAL.md), gives each entity below its identifier, attributes and rules.

## Subject areas

1. **Markets**: venues, accounts, instruments and the raw market events they produce.
2. **Bars and metrics**: market events summarised over time.
3. **Reference and positioning**: macro series and positioning reports from outside sources.
4. **Trading**: the automated strategies, their runs, and everything a run decides and executes.
5. **Research and content**: news documents and their embeddings.
6. **Operations**: the data about the data (loads, offsets, gaps, collector events).

## Entities

| Entity | Meaning | Examples |
| --- | --- | --- |
| Venue | A broker or exchange the platform collects from or trades on | cTrader brokers icmarketssc and acgmarkets; Binance USD-M futures |
| Account | A trading account at a venue, either used to collect data or to execute orders | cTrader account 49208255 (collection), demo 48664595 (execution) |
| Instrument | A tradable symbol at a venue | XAUUSD, US500, BTCUSDT |
| Quote event | A change of the best bid and ask, or a historical tick of one side | cTrader spot and historical tick, Binance book ticker |
| Depth event | A change of the order book beyond the top | cTrader depth, Binance depth update, snapshot |
| Trade print | A single executed trade in the market | Binance aggregate trade |
| Mark and funding | Venue reference price, index and funding data | Binance mark price |
| Bar | Open, high, low, close and volume of an instrument over a period | cTrader trendbar M1 to MN1, Binance kline |
| Metrics bar | A bar enriched with microstructure measures for the same period | spread, realised volatility, order-flow imbalance, bursts |
| Volume profile | Where volume traded within a window, with point of control and value area | volume-at-price run and its levels |
| Reference series | A dated value from an outside source | US 10-year yield, VIX, real yield, dollar index |
| Positioning report | A weekly report of how groups of traders are positioned in a futures contract | CFTC gold, euro, ten-year note |
| Strategy | A rule set for generating signals, with a research verdict | entries in the strategy catalog |
| Trading instance | A deployed bot that runs a strategy on an instrument | the seven autotrade bots |
| Run | One start-to-stop execution of a trading instance, with its configuration | |
| Signal | A decision point of a run, with its reasons | enter, skip, exit |
| Order | An instruction sent to the broker, with its timestamps and result | |
| Fill | An execution of part or all of an order | |
| Trade | A round trip: an entry and an exit and the profit and loss | |
| Risk event | A guard that fired during a run | |
| State transition | A change in the life of an order | pending to filled |
| News document | A text item used for research | |
| Embedding | A vector for a news document | |
| Data load | A recorded movement of a dataset into the warehouse | |
| Stream offset | How far a consumer has read a stream | |
| Collector event | Something notable that happened inside a collector | connect, snapshot, resync |
| Data gap | A recorded period in which a stream was missing data | |

## Relationships

- A Venue offers many Instruments and has many Accounts.
- An Account sees many Instruments. The same real-world symbol is a different Instrument on each account that lists it.
- An Instrument produces many Quote, Depth, Trade-print and Mark events, and many Bars. Bars of different periods summarise the
  same events.
- A Metrics bar and a Volume profile each describe one Instrument over one period.
- A Reference series and a Positioning report are not owned by an instrument. Research relates them to instruments by time.
- A Strategy is run by one or more Trading instances. A Trading instance has many Runs on an Account.
- A Run produces many Signals. A Signal may lead to Orders. An Order has many Fills and many State transitions. Fills of a
  position make up a Trade. A Run also records Risk events.
- A News document is about zero or more Instruments and has one Embedding per model.
- Data loads, Stream offsets, Collector events and Data gaps describe how and when the other data arrived.

```mermaid
erDiagram
    VENUE ||--o{ ACCOUNT : has
    VENUE ||--o{ INSTRUMENT : offers
    ACCOUNT }o--o{ INSTRUMENT : sees
    INSTRUMENT ||--o{ QUOTE_EVENT : produces
    INSTRUMENT ||--o{ DEPTH_EVENT : produces
    INSTRUMENT ||--o{ TRADE_PRINT : produces
    INSTRUMENT ||--o{ MARK_AND_FUNDING : produces
    INSTRUMENT ||--o{ BAR : summarised_in
    INSTRUMENT ||--o{ METRICS_BAR : summarised_in
    INSTRUMENT ||--o{ VOLUME_PROFILE : profiled_in
    REFERENCE_SERIES }o..o{ INSTRUMENT : related_by_time
    POSITIONING_REPORT }o..o{ INSTRUMENT : related_by_time
    STRATEGY ||--o{ TRADING_INSTANCE : deployed_as
    TRADING_INSTANCE ||--o{ RUN : executes
    ACCOUNT ||--o{ RUN : trades_on
    RUN ||--o{ SIGNAL : decides
    SIGNAL ||--o{ ORDER : leads_to
    ORDER ||--o{ FILL : filled_by
    ORDER ||--o{ STATE_TRANSITION : moves_through
    FILL }o--|| TRADE : makes_up
    RUN ||--o{ RISK_EVENT : records
    NEWS_DOCUMENT ||--o{ EMBEDDING : has
    NEWS_DOCUMENT }o--o{ INSTRUMENT : about
    DATA_LOAD }o--o{ INSTRUMENT : covers
    COLLECTOR_EVENT }o--|| INSTRUMENT : concerns
    DATA_GAP }o--|| INSTRUMENT : affects
    STREAM_OFFSET }o--o{ DATA_LOAD : tracks
```

Dotted lines in the diagram are relationships made by research by matching time, not by a stored link.
