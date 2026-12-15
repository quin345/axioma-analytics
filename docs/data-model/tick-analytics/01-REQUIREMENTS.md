# Requirements: questions the tick analytics answer

Each row is one business question. Routes are in `webapp/app.py`, functions in `webapp/analytics.py` unless stated, panels in
`terminal/src/panels/`. The terminal calls the routes through `terminal/src/api/endpoints.ts` and `terminal/src/hooks/useMarketData.ts`.

All routes take an instrument as (account, symbol id) and, for cTrader, read the 10-second book buckets built from `ct_depth`
(see [03-LOGICAL.md](03-LOGICAL.md)). "Tick" in the questions below means a depth event.

| # | Question | Route | Function | Panel | Raw input |
| --- | --- | --- | --- | --- | --- |
| Q1 | How wide is the bid-ask spread, and how does it vary? | `GET /api/spread` | `spread` | `BidAskSpreadCard.tsx` | 10 s buckets |
| Q2 | How volatile is the price (annualised, rolling)? | `GET /api/volatility` | `rolling_volatility` | `RollingVolatilityCard.tsx` | 10 s buckets |
| Q3 | Do returns repeat or revert (autocorrelation by lag)? | `GET /api/acf` | `autocorrelation` | `PriceAutocorrelationCard.tsx` | 10 s buckets |
| Q4 | When in the day is the feed active? | `GET /api/activity` (hour of day), `GET /api/activity-days` (calendar) | SQL counts in `PlatformDepth.activity`, `activity_days` (`webapp/depth_source.py`) | `ActivityByHourCard.tsx`, `ActivityCalendarPanel.tsx` | event counts |
| Q5 | How long are the gaps between ticks, and how many share a timestamp? | `GET /api/tick-gaps` | `tick_gaps` | `TickInterArrivalCard.tsx` | per-millisecond counts |
| Q6 | Is buying or selling pressure dominant? | `GET /api/order-flow` | `order_flow` | `OrderFlowImbalanceCard.tsx` | 10 s or wider buckets |
| Q7 | What does the price do after an activity burst (large-trade proxy)? | `GET /api/impact` | `burst_impact` | `LargeTradeImpactCard.tsx` | 10 s buckets |
| Q8 | At which prices did activity concentrate (point of control, value area)? | `GET /api/volume-at-price`, `/windows`, `POST /refresh` | `volume_at_price`, `profiles_by_window` | `VolumeAtPriceCard.tsx`, `PriceVolumeCard.tsx` | 10 s buckets (scan of the widest window) |
| Q9 | What does the order book look like now? | `GET /api/book` | none (route parses `bids`/`asks`) | `BookDepthCard.tsx` | latest `ct_depth` row |
| Q10 | What were the latest raw updates and their direction? | `GET /api/ticks` | `raw_ticks` | `RawTickDataPanel.tsx` | newest rows |
| Q11 | How does the cTrader price differ from the paired Binance perpetual? | `GET /api/compare` | `binance_source.basis` (not `analytics.py`) | `VenueComparisonCard.tsx` | 10 s buckets of both venues |
| Q12 | Which instruments are collected, and are they live? | `GET /api/symbols`, `GET /api/asset-classes` | `_instrument`, mapping join in `webapp/app.py` | `InstrumentCoveragePanel.tsx` (asset classes) and the instrument picker | stream list, catalogue |
| Q13 | What is the price series and summary of the window? | `GET /api/series`, `GET /api/kpis` | `kpis` | `PriceVolumeCard.tsx` (series via `useSeries`) | 10 s buckets |
| Q14 | What were these metrics in past slots, for research? | none (batch) | same functions applied per slot by `webapp/export_flat.py` | none; SQLite and Fabric `metrics_*` | per-slot buckets |

Notes

- Q6 and Q7 are proxies. The feed carries depth events only: no trade prints and no aggressor side. Direction comes from the tick
  rule applied to the mid; a burst is a 10 s bucket in the top 5 % (`BURST_QUANTILE = 0.95`) of event counts. Each payload names its
  proxy (`proxy` field).
- Q8 weights each bucket by its event count (`_level_weight`) because the feed has no traded volume; the value area is 70 %
  (`VALUE_AREA_SHARE`), 60 price bins (`VAP_BINS`), windows 60, 120, 180 and 240 minutes (`WINDOWS`).
- Q13: `/api/kpis` is served, but no call to it was found in `terminal/src/api/endpoints.ts` (UI use not verified).
- Q14 runs on the cron in [05-DATA-FLOW.md](05-DATA-FLOW.md); it is the only path by which tick-derived metrics persist beyond QuestDB's 47 hours.
- Binance instruments take the same routes with real trades (`webapp/binance_source.py`); that path is outside this model.
