# Conceptual model: tick analytics

What the tick analytics slice knows about, in business terms. No keys, types or engines. The next level,
[03-LOGICAL.md](03-LOGICAL.md), gives each entity below its identifier, attributes and rules. The platform-wide conceptual model is
[../CONCEPTUAL.md](../CONCEPTUAL.md); the names here are specialisations of its entities.

## Entities

| Entity | Meaning | Platform entity it refines |
| --- | --- | --- |
| Broker and account | A cTrader broker and one of its trading accounts. The account that collects data is the one whose feed is stored | Venue, Account |
| Instrument | A tradable symbol as one account lists it. The same symbol on two accounts is two instruments | Instrument |
| Quote event | One depth-of-market event: the order book after it, with the best prices and the derived imbalance and spreads. Called a "tick" by the analytics | Depth event |
| Spot quote | One change of the best bid or ask on the spot stream | Quote event |
| Historical tick | One bid or one ask price from the broker's history, fetched after the fact | Quote event |
| Analytics slot metric | The tick analytics of one instrument over one closed time slot (1, 5, 15, 30 or 60 minutes), kept for research | Metrics bar |
| Volume-at-price profile | Where activity concentrated over a lookback window, with its price levels, point of control and value area | Volume profile |
| Backfill run | The record that one side of one day of historical ticks was fetched, and how many rows it returned | Backfill log |

## Relationships

- A Broker has many Accounts. An Account lists many Instruments.
- An Instrument produces many Quote events, many Spot quotes and many Historical ticks.
- An Analytics slot metric and a Volume-at-price profile are each derived from the Quote events of one Instrument. They summarise
  them; they never exist without them.
- A Backfill run covers one day of Historical ticks for one broker and symbol, one side per run.
- Historical ticks and Quote events describe the same market from two sources. They are not joined by key; research compares them by time.

```mermaid
erDiagram
    BROKER ||--o{ ACCOUNT : has
    ACCOUNT }o--o{ INSTRUMENT : lists
    INSTRUMENT ||--o{ QUOTE_EVENT : produces
    INSTRUMENT ||--o{ SPOT_QUOTE : produces
    INSTRUMENT ||--o{ HISTORICAL_TICK : has
    INSTRUMENT ||--o{ ANALYTICS_SLOT_METRIC : summarised_in
    INSTRUMENT ||--o{ VOLUME_AT_PRICE_PROFILE : profiled_in
    QUOTE_EVENT }o..o{ ANALYTICS_SLOT_METRIC : feeds
    QUOTE_EVENT }o..o{ VOLUME_AT_PRICE_PROFILE : feeds
    BACKFILL_RUN ||--o{ HISTORICAL_TICK : fetched
```

## Subject areas

1. **Capture**: Quote event, Spot quote, Historical tick, Backfill run.
2. **Reference**: Broker, Account, Instrument.
3. **Derived**: Analytics slot metric, Volume-at-price profile. The per-request analytics (spread, volatility, autocorrelation, tick gaps, flow, impact) are computed on demand from Quote events and are not stored.
