# Physical catalog (generated)

Generated 2026-12-14 00:42 UTC by `tools/datamodel/gen_physical.py`. Do not edit by hand; regenerate. The reading guide and the storage design are in `PHYSICAL.md`.

## Fabric SQL database `axioma-research`

Source: `sys.*` catalog views. Row counts are approximate (`sys.partitions`).

### Schema `archive`

#### `archive.binance_aggtrades`

- Rows (approx): 109,058,732; compression: PAGE
- Primary key: `(symbol, ts, agg_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| ts | datetime2(6) | no |
| price | float | yes |
| qty | float | yes |
| n_fills | int | yes |
| side | smallint | yes |
| agg_id | bigint | no |

#### `archive.binance_bookdepth`

- Rows (approx): 11,196,408; compression: PAGE
- Primary key: `(symbol, ts, pct)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| ts | datetime2(6) | no |
| pct | float | no |
| depth | float | yes |
| notional | float | yes |

#### `archive.binance_funding`

- Rows (approx): 7,512; compression: PAGE
- Primary key: `(symbol, ts)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| ts | datetime2(6) | no |
| rate | float | yes |
| mark | float | yes |

#### `archive.binance_klines`

- Rows (approx): 14,553,680; compression: PAGE
- Primary key: `(symbol, kind, open_time)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| kind | varchar(32) | no |
| open_time | datetime2(6) | no |
| close_time | datetime2(6) | yes |
| open | float | yes |
| high | float | yes |
| low | float | yes |
| close | float | yes |
| volume | float | yes |
| taker_buy_volume | float | yes |
| count | bigint | yes |

#### `archive.binance_metrics`

- Rows (approx): 98,608; compression: PAGE
- Primary key: `(symbol, ts)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| ts | datetime2(6) | no |
| oi | float | yes |
| oi_value | float | yes |
| top_ls_count | float | yes |
| top_ls_sum | float | yes |
| ls_count | float | yes |
| taker_ls_vol | float | yes |

#### `archive.binance_minute_flow`

- Rows (approx): 483,309; compression: PAGE
- Primary key: `(symbol, ts)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| symbol | varchar(32) | no |
| ts | datetime2(6) | no |
| n_buy | bigint | yes |
| n_sell | bigint | yes |
| ev_buy_n | bigint | yes |
| ev_sell_n | bigint | yes |
| ev_buy_size | float | yes |
| ev_sell_size | float | yes |
| big_signed | float | yes |
| sweep_signed | float | yes |
| qty | float | yes |

#### `archive.kusto_agg_dom_acgmarkets_136`

- Rows (approx): 2,608,046; compression: PAGE
- Primary key: `(ts, ingest_ts, seq)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| ingest_ts | datetime2(6) | no |
| seq | bigint | no |
| bid | float | yes |
| ask | float | yes |

#### `archive.kusto_agg_dom_icmarketssc_41`

- Rows (approx): 0; compression: PAGE
- Primary key: `(ts, ingest_ts, seq)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| ingest_ts | datetime2(6) | no |
| seq | bigint | no |
| bid | float | yes |
| ask | float | yes |

### Schema `bars`

#### `bars.ctrader_ohlcv`

- Rows (approx): 33,133,187; compression: PAGE
- Primary key: `(broker, account, symbol, period, ts)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| broker | varchar(32) | no |
| account | bigint | no |
| symbol | varchar(32) | no |
| period | varchar(4) | no |
| ts | datetime2(6) | no |
| open | float | no |
| high | float | no |
| low | float | no |
| close | float | no |
| volume | bigint | no |

#### `bars.ctrader_ohlcv_progress`

- Rows (approx): 212; compression: NONE
- Primary key: `(broker, account, symbol, period)`, clustered

| column | type | nullable |
| --- | --- | --- |
| broker | varchar(32) | no |
| account | bigint | no |
| symbol | varchar(32) | no |
| period | varchar(4) | no |
| backfill_done | bit | no |
| updated_at | datetime2(6) | no |

#### `bars.metrics_15m`

- Rows (approx): 15,842; compression: PAGE
- Primary key: `(ctid_trader_account, symbol_id, slot_end)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| slot_start | varchar(256) | yes |
| slot_end | varchar(256) | no |
| broker | varchar(256) | yes |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| book_buckets | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| log_return | float | yes |
| change_pct | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| spread_min | float | yes |
| spread_max | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| acf_lag1 | float | yes |
| acf_lag2 | float | yes |
| acf_lag3 | float | yes |
| acf_band | float | yes |
| flow_buy_events | bigint | yes |
| flow_sell_events | bigint | yes |
| flow_imbalance | float | yes |
| book_imbalance | float | yes |
| burst_threshold | float | yes |
| burst_count | bigint | yes |
| burst_impact_60s_bps | float | yes |
| tick_distinct_timestamps | bigint | yes |
| tick_shared_timestamp_share | float | yes |
| tick_median_gap_ms | float | yes |
| vap_60m_poc | float | yes |
| vap_60m_va_low | float | yes |
| vap_60m_va_high | float | yes |
| vap_60m_volume_events | float | yes |
| vap_60m_hvn_count | bigint | yes |
| vap_60m_hvn_top_price | float | yes |
| vap_60m_coverage | float | yes |
| vap_120m_poc | float | yes |
| vap_120m_va_low | float | yes |
| vap_120m_va_high | float | yes |
| vap_120m_volume_events | float | yes |
| vap_120m_hvn_count | bigint | yes |
| vap_120m_hvn_top_price | float | yes |
| vap_120m_coverage | float | yes |
| vap_180m_poc | float | yes |
| vap_180m_va_low | float | yes |
| vap_180m_va_high | float | yes |
| vap_180m_volume_events | float | yes |
| vap_180m_hvn_count | bigint | yes |
| vap_180m_hvn_top_price | float | yes |
| vap_180m_coverage | float | yes |
| vap_240m_poc | float | yes |
| vap_240m_va_low | float | yes |
| vap_240m_va_high | float | yes |
| vap_240m_volume_events | float | yes |
| vap_240m_hvn_count | bigint | yes |
| vap_240m_hvn_top_price | float | yes |
| vap_240m_coverage | float | yes |
| computed_at | varchar(256) | yes |

#### `bars.metrics_1h`

- Rows (approx): 4,070; compression: PAGE
- Primary key: `(ctid_trader_account, symbol_id, slot_end)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| slot_start | varchar(256) | yes |
| slot_end | varchar(256) | no |
| broker | varchar(256) | yes |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| book_buckets | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| log_return | float | yes |
| change_pct | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| spread_min | float | yes |
| spread_max | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| acf_lag1 | float | yes |
| acf_lag2 | float | yes |
| acf_lag3 | float | yes |
| acf_band | float | yes |
| flow_buy_events | bigint | yes |
| flow_sell_events | bigint | yes |
| flow_imbalance | float | yes |
| book_imbalance | float | yes |
| burst_threshold | float | yes |
| burst_count | bigint | yes |
| burst_impact_60s_bps | float | yes |
| tick_distinct_timestamps | bigint | yes |
| tick_shared_timestamp_share | float | yes |
| tick_median_gap_ms | float | yes |
| vap_60m_poc | float | yes |
| vap_60m_va_low | float | yes |
| vap_60m_va_high | float | yes |
| vap_60m_volume_events | float | yes |
| vap_60m_hvn_count | bigint | yes |
| vap_60m_hvn_top_price | float | yes |
| vap_60m_coverage | float | yes |
| vap_120m_poc | float | yes |
| vap_120m_va_low | float | yes |
| vap_120m_va_high | float | yes |
| vap_120m_volume_events | float | yes |
| vap_120m_hvn_count | bigint | yes |
| vap_120m_hvn_top_price | float | yes |
| vap_120m_coverage | float | yes |
| vap_180m_poc | float | yes |
| vap_180m_va_low | float | yes |
| vap_180m_va_high | float | yes |
| vap_180m_volume_events | float | yes |
| vap_180m_hvn_count | bigint | yes |
| vap_180m_hvn_top_price | float | yes |
| vap_180m_coverage | float | yes |
| vap_240m_poc | float | yes |
| vap_240m_va_low | float | yes |
| vap_240m_va_high | float | yes |
| vap_240m_volume_events | float | yes |
| vap_240m_hvn_count | bigint | yes |
| vap_240m_hvn_top_price | float | yes |
| vap_240m_coverage | float | yes |
| computed_at | varchar(256) | yes |

#### `bars.metrics_1m`

- Rows (approx): 177,816; compression: PAGE
- Primary key: `(ctid_trader_account, symbol_id, slot_end)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| slot_start | varchar(256) | yes |
| slot_end | varchar(256) | no |
| broker | varchar(256) | yes |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| book_buckets | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| log_return | float | yes |
| change_pct | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| spread_min | float | yes |
| spread_max | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| acf_lag1 | float | yes |
| acf_lag2 | float | yes |
| acf_lag3 | float | yes |
| acf_band | float | yes |
| flow_buy_events | bigint | yes |
| flow_sell_events | bigint | yes |
| flow_imbalance | float | yes |
| book_imbalance | float | yes |
| burst_threshold | float | yes |
| burst_count | bigint | yes |
| burst_impact_60s_bps | float | yes |
| tick_distinct_timestamps | bigint | yes |
| tick_shared_timestamp_share | float | yes |
| tick_median_gap_ms | float | yes |
| vap_15m_poc | float | yes |
| vap_15m_va_low | float | yes |
| vap_15m_va_high | float | yes |
| vap_15m_volume_events | float | yes |
| vap_15m_hvn_count | bigint | yes |
| vap_15m_hvn_top_price | float | yes |
| vap_15m_coverage | float | yes |
| vap_30m_poc | float | yes |
| vap_30m_va_low | float | yes |
| vap_30m_va_high | float | yes |
| vap_30m_volume_events | float | yes |
| vap_30m_hvn_count | bigint | yes |
| vap_30m_hvn_top_price | float | yes |
| vap_30m_coverage | float | yes |
| vap_60m_poc | float | yes |
| vap_60m_va_low | float | yes |
| vap_60m_va_high | float | yes |
| vap_60m_volume_events | float | yes |
| vap_60m_hvn_count | bigint | yes |
| vap_60m_hvn_top_price | float | yes |
| vap_60m_coverage | float | yes |
| computed_at | varchar(256) | yes |

#### `bars.metrics_30m`

- Rows (approx): 7,998; compression: PAGE
- Primary key: `(ctid_trader_account, symbol_id, slot_end)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| slot_start | varchar(256) | yes |
| slot_end | varchar(256) | no |
| broker | varchar(256) | yes |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| book_buckets | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| log_return | float | yes |
| change_pct | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| spread_min | float | yes |
| spread_max | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| acf_lag1 | float | yes |
| acf_lag2 | float | yes |
| acf_lag3 | float | yes |
| acf_band | float | yes |
| flow_buy_events | bigint | yes |
| flow_sell_events | bigint | yes |
| flow_imbalance | float | yes |
| book_imbalance | float | yes |
| burst_threshold | float | yes |
| burst_count | bigint | yes |
| burst_impact_60s_bps | float | yes |
| tick_distinct_timestamps | bigint | yes |
| tick_shared_timestamp_share | float | yes |
| tick_median_gap_ms | float | yes |
| vap_60m_poc | float | yes |
| vap_60m_va_low | float | yes |
| vap_60m_va_high | float | yes |
| vap_60m_volume_events | float | yes |
| vap_60m_hvn_count | bigint | yes |
| vap_60m_hvn_top_price | float | yes |
| vap_60m_coverage | float | yes |
| vap_120m_poc | float | yes |
| vap_120m_va_low | float | yes |
| vap_120m_va_high | float | yes |
| vap_120m_volume_events | float | yes |
| vap_120m_hvn_count | bigint | yes |
| vap_120m_hvn_top_price | float | yes |
| vap_120m_coverage | float | yes |
| vap_180m_poc | float | yes |
| vap_180m_va_low | float | yes |
| vap_180m_va_high | float | yes |
| vap_180m_volume_events | float | yes |
| vap_180m_hvn_count | bigint | yes |
| vap_180m_hvn_top_price | float | yes |
| vap_180m_coverage | float | yes |
| vap_240m_poc | float | yes |
| vap_240m_va_low | float | yes |
| vap_240m_va_high | float | yes |
| vap_240m_volume_events | float | yes |
| vap_240m_hvn_count | bigint | yes |
| vap_240m_hvn_top_price | float | yes |
| vap_240m_coverage | float | yes |
| computed_at | varchar(256) | yes |

#### `bars.metrics_5m`

- Rows (approx): 37,841; compression: PAGE
- Primary key: `(ctid_trader_account, symbol_id, slot_end)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| slot_start | varchar(256) | yes |
| slot_end | varchar(256) | no |
| broker | varchar(256) | yes |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| book_buckets | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| log_return | float | yes |
| change_pct | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| spread_min | float | yes |
| spread_max | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| acf_lag1 | float | yes |
| acf_lag2 | float | yes |
| acf_lag3 | float | yes |
| acf_band | float | yes |
| flow_buy_events | bigint | yes |
| flow_sell_events | bigint | yes |
| flow_imbalance | float | yes |
| book_imbalance | float | yes |
| burst_threshold | float | yes |
| burst_count | bigint | yes |
| burst_impact_60s_bps | float | yes |
| tick_distinct_timestamps | bigint | yes |
| tick_shared_timestamp_share | float | yes |
| tick_median_gap_ms | float | yes |
| vap_60m_poc | float | yes |
| vap_60m_va_low | float | yes |
| vap_60m_va_high | float | yes |
| vap_60m_volume_events | float | yes |
| vap_60m_hvn_count | bigint | yes |
| vap_60m_hvn_top_price | float | yes |
| vap_60m_coverage | float | yes |
| vap_120m_poc | float | yes |
| vap_120m_va_low | float | yes |
| vap_120m_va_high | float | yes |
| vap_120m_volume_events | float | yes |
| vap_120m_hvn_count | bigint | yes |
| vap_120m_hvn_top_price | float | yes |
| vap_120m_coverage | float | yes |
| vap_180m_poc | float | yes |
| vap_180m_va_low | float | yes |
| vap_180m_va_high | float | yes |
| vap_180m_volume_events | float | yes |
| vap_180m_hvn_count | bigint | yes |
| vap_180m_hvn_top_price | float | yes |
| vap_180m_coverage | float | yes |
| vap_240m_poc | float | yes |
| vap_240m_va_low | float | yes |
| vap_240m_va_high | float | yes |
| vap_240m_volume_events | float | yes |
| vap_240m_hvn_count | bigint | yes |
| vap_240m_hvn_top_price | float | yes |
| vap_240m_coverage | float | yes |
| computed_at | varchar(256) | yes |

#### `bars.symbol_manual`

- Rows (approx): 4; compression: PAGE
- Primary key: `(broker, ctid_trader_account, symbol_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| broker | varchar(256) | no |
| ctid_trader_account | varchar(256) | no |
| symbol_id | bigint | no |
| symbol_name | varchar(256) | yes |
| standardized_name | varchar(256) | yes |
| asset_class | varchar(256) | yes |
| updated_at | varchar(256) | yes |

#### `bars.vap_level`

- Rows (approx): 1,200; compression: NONE
- Primary key: none (heap or no PK)

| column | type | nullable |
| --- | --- | --- |
| run_id | bigint | yes |
| price | float | yes |
| volume | float | yes |
| ticks | bigint | yes |

#### `bars.vap_run`

- Rows (approx): 68; compression: PAGE
- Primary key: `(id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| id | bigint | no |
| symbol_id | varchar(256) | yes |
| window_minutes | bigint | yes |
| as_of | varchar(256) | yes |
| computed_at | varchar(256) | yes |
| poc | float | yes |
| va_low | float | yes |
| va_high | float | yes |
| total_volume | float | yes |
| high_volume_nodes | varchar(1024) | yes |

### Schema `market`

#### `market.bn_agg_trade`

- Rows (approx): 152,582,978; compression: PAGE
- Primary key: `(ts, symbol, agg_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| event_ts | datetime2(6) | yes |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| agg_id | bigint | no |
| price | float | yes |
| qty | float | yes |
| first_trade_id | bigint | yes |
| last_trade_id | bigint | yes |
| is_buyer_maker | bit | yes |

#### `market.bn_book_l2`

- Rows (approx): 1,722,463; compression: PAGE
- Primary key: `(ts, symbol, final_update_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| event_ts | datetime2(6) | yes |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| final_update_id | bigint | no |
| bid_px_1 | float | yes |
| bid_px_2 | float | yes |
| bid_px_3 | float | yes |
| bid_px_4 | float | yes |
| bid_px_5 | float | yes |
| bid_px_6 | float | yes |
| bid_px_7 | float | yes |
| bid_px_8 | float | yes |
| bid_px_9 | float | yes |
| bid_px_10 | float | yes |
| bid_qty_1 | float | yes |
| bid_qty_2 | float | yes |
| bid_qty_3 | float | yes |
| bid_qty_4 | float | yes |
| bid_qty_5 | float | yes |
| bid_qty_6 | float | yes |
| bid_qty_7 | float | yes |
| bid_qty_8 | float | yes |
| bid_qty_9 | float | yes |
| bid_qty_10 | float | yes |
| ask_px_1 | float | yes |
| ask_px_2 | float | yes |
| ask_px_3 | float | yes |
| ask_px_4 | float | yes |
| ask_px_5 | float | yes |
| ask_px_6 | float | yes |
| ask_px_7 | float | yes |
| ask_px_8 | float | yes |
| ask_px_9 | float | yes |
| ask_px_10 | float | yes |
| ask_qty_1 | float | yes |
| ask_qty_2 | float | yes |
| ask_qty_3 | float | yes |
| ask_qty_4 | float | yes |
| ask_qty_5 | float | yes |
| ask_qty_6 | float | yes |
| ask_qty_7 | float | yes |
| ask_qty_8 | float | yes |
| ask_qty_9 | float | yes |
| ask_qty_10 | float | yes |
| bid_qty_sum_10 | float | yes |
| ask_qty_sum_10 | float | yes |
| mid | float | yes |
| microprice | float | yes |

#### `market.bn_book_l5`

- Rows (approx): 72,365,280; compression: PAGE
- Primary key: `(symbol, final_update_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | yes |
| event_ts | datetime2(6) | yes |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| final_update_id | bigint | no |
| bid_px_1 | float | yes |
| bid_px_2 | float | yes |
| bid_px_3 | float | yes |
| bid_px_4 | float | yes |
| bid_px_5 | float | yes |
| bid_qty_1 | float | yes |
| bid_qty_2 | float | yes |
| bid_qty_3 | float | yes |
| bid_qty_4 | float | yes |
| bid_qty_5 | float | yes |
| ask_px_1 | float | yes |
| ask_px_2 | float | yes |
| ask_px_3 | float | yes |
| ask_px_4 | float | yes |
| ask_px_5 | float | yes |
| ask_qty_1 | float | yes |
| ask_qty_2 | float | yes |
| ask_qty_3 | float | yes |
| ask_qty_4 | float | yes |
| ask_qty_5 | float | yes |
| bid_qty_sum_5 | float | yes |
| ask_qty_sum_5 | float | yes |
| mid | float | yes |
| microprice | float | yes |

#### `market.bn_book_ticker`

- Rows (approx): 3,355,585,187; compression: PAGE
- Primary key: `(ts, symbol, update_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| event_ts | datetime2(6) | yes |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| update_id | bigint | no |
| bid_px | float | yes |
| bid_qty | float | yes |
| ask_px | float | yes |
| ask_qty | float | yes |

#### `market.bn_collector_event`

- Rows (approx): 12,622; compression: PAGE
- Primary key: none (heap or no PK)

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | yes |
| symbol | varchar(32) | yes |
| kind | varchar(32) | yes |
| detail | varchar(256) | yes |

#### `market.bn_depth_snapshot`

- Rows (approx): 720,800; compression: PAGE
- Primary key: `(ts, symbol, snapshot_id, side, level)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| snapshot_id | bigint | no |
| side | varchar(32) | no |
| level | int | no |
| price | float | yes |
| qty | float | yes |

#### `market.bn_depth_update`

- Rows (approx): 55,078,787; compression: PAGE
- Primary key: `(ts, symbol, final_update_id, side, price)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| event_ts | datetime2(6) | yes |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| first_update_id | bigint | yes |
| final_update_id | bigint | no |
| prev_final_update_id | bigint | yes |
| side | varchar(32) | no |
| price | float | no |
| qty | float | yes |

#### `market.bn_mark_price`

- Rows (approx): 10,645,302; compression: PAGE
- Primary key: `(ts, symbol)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| recv_ts | datetime2(6) | yes |
| symbol | varchar(32) | no |
| mark_px | float | yes |
| index_px | float | yes |
| est_settle_px | float | yes |
| funding_rate | float | yes |
| next_funding_ts | datetime2(6) | yes |

#### `market.cftc_disagg_weekly`

- Rows (approx): 2,646; compression: PAGE
- Primary key: `(contract_code, report_date)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| contract_code | varchar(16) | no |
| report_date | date | no |
| market_name | varchar(128) | no |
| open_interest | bigint | no |
| mm_long | bigint | no |
| mm_short | bigint | no |
| mm_spread | bigint | no |
| prod_long | bigint | no |
| prod_short | bigint | no |
| swap_long | bigint | no |
| swap_short | bigint | no |
| fetched_at | datetime2(6) | no |

#### `market.cftc_tff_weekly`

- Rows (approx): 3,416; compression: PAGE
- Primary key: `(contract_code, report_date)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| contract_code | varchar(16) | no |
| report_date | date | no |
| market_name | varchar(128) | no |
| open_interest | bigint | no |
| lev_long | bigint | no |
| lev_short | bigint | no |
| am_long | bigint | no |
| am_short | bigint | no |
| dealer_long | bigint | no |
| dealer_short | bigint | no |
| fetched_at | datetime2(6) | no |

#### `market.ct_backfill_log`

- Rows (approx): 1,510; compression: PAGE
- Primary key: none (heap or no PK)

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | yes |
| broker | varchar(32) | yes |
| symbol_id | varchar(32) | yes |
| side | varchar(32) | yes |
| day | datetime2(6) | yes |
| rows | bigint | yes |
| status | varchar(32) | yes |
| detail | varchar(256) | yes |

#### `market.ct_depth`

- Rows (approx): 30,971,176; compression: PAGE
- Primary key: `(account, symbol_id, ts, event_seq)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| ts_recv | datetime2(6) | yes |
| account | varchar(32) | no |
| symbol_id | varchar(32) | no |
| broker | varchar(32) | yes |
| event_seq | bigint | no |
| total_bid | float | yes |
| total_ask | float | yes |
| best_bid | float | yes |
| best_ask | float | yes |
| imbalance | float | yes |
| imbalance_ratio | float | yes |
| vwap_bid | float | yes |
| vwap_ask | float | yes |
| vwap_spread | float | yes |
| rel_spread | float | yes |
| rel_vwap_spread | float | yes |
| valid | bit | yes |
| bids | varchar(max) | yes |
| asks | varchar(max) | yes |

#### `market.ct_spot`

- Rows (approx): 20,309,823; compression: PAGE
- Primary key: `(account, symbol_id, ts, seq)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| ts_recv | datetime2(6) | yes |
| account | varchar(32) | no |
| symbol_id | varchar(32) | no |
| broker | varchar(32) | yes |
| seq | bigint | no |
| bid | float | yes |
| ask | float | yes |

#### `market.ct_tick`

- Rows (approx): 210,769,742; compression: PAGE
- Primary key: `(ts, broker, symbol_id, side, price)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| broker | varchar(32) | no |
| account | varchar(32) | yes |
| symbol_id | varchar(32) | no |
| symbol | varchar(32) | yes |
| side | varchar(32) | no |
| price | float | no |

#### `market.fred_daily`

- Rows (approx): 60,928; compression: PAGE
- Primary key: `(series_id, obs_date)`, clustered

| column | type | nullable |
| --- | --- | --- |
| series_id | varchar(32) | no |
| obs_date | date | no |
| value | float | no |
| source | varchar(32) | no |
| fetched_at | datetime2(6) | no |

#### `market.us_treasury_10y`

- Rows (approx): 16,212; compression: NONE
- Primary key: `(obs_date)`, clustered

| column | type | nullable |
| --- | --- | --- |
| obs_date | date | no |
| yield_pct | float | no |
| source | varchar(32) | no |
| fetched_at | datetime2(6) | no |

#### `market.vix_index`

- Rows (approx): 9,328; compression: NONE
- Primary key: `(obs_date)`, clustered

| column | type | nullable |
| --- | --- | --- |
| obs_date | date | no |
| close | float | no |
| source | varchar(32) | no |
| fetched_at | datetime2(6) | no |

### Schema `meta`

#### `meta.datasets`

- Rows (approx): 34; compression: NONE
- Primary key: `(target_table)`, nonclustered

| column | type | nullable |
| --- | --- | --- |
| target_table | varchar(128) | no |
| source | varchar(128) | yes |
| description | varchar(1000) | yes |
| row_count | bigint | yes |
| min_ts | datetime2(6) | yes |
| max_ts | datetime2(6) | yes |
| last_loaded_at | datetime2(3) | yes |

#### `meta.load_log`

- Rows (approx): 2,515; compression: NONE
- Primary key: `(load_id)`, nonclustered

| column | type | nullable |
| --- | --- | --- |
| load_id | bigint | no |
| source | varchar(128) | no |
| target_table | varchar(128) | no |
| slice_from | datetime2(6) | yes |
| slice_to | datetime2(6) | yes |
| rows_source | bigint | yes |
| rows_target | bigint | yes |
| status | varchar(16) | no |
| started_at | datetime2(3) | no |
| finished_at | datetime2(3) | yes |
| detail | varchar(4000) | yes |

#### `meta.ship_offset`

- Rows (approx): 3; compression: NONE
- Primary key: `(stream, consumer)`, clustered

| column | type | nullable |
| --- | --- | --- |
| stream | varchar(64) | no |
| consumer | varchar(64) | no |
| last_seq | bigint | no |
| last_ts | datetime2(6) | yes |
| rows | bigint | no |
| updated_at | datetime2(3) | no |

### Schema `trading`

#### `trading.at_bar`

- Rows (approx): 208,227; compression: PAGE
- Primary key: `(ts, instance, symbol_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| symbol_id | bigint | no |
| slot_end_ms | bigint | yes |
| has_data | bigint | yes |
| events | bigint | yes |
| mid_open | float | yes |
| mid_high | float | yes |
| mid_low | float | yes |
| mid_close | float | yes |
| spread_mean | float | yes |
| spread_median | float | yes |
| rel_spread_mean | float | yes |
| realised_vol_pct | float | yes |
| vap_poc | float | yes |
| vap_va_low | float | yes |
| vap_va_high | float | yes |
| vap_volume_events | float | yes |
| approx_share | float | yes |

#### `trading.at_fill`

- Rows (approx): 20,368; compression: PAGE
- Primary key: `(ts, instance, id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| id | bigint | no |
| run_id | bigint | yes |
| ts_ms | bigint | yes |
| symbol_id | bigint | yes |
| client_order_id | varchar(256) | yes |
| order_id | bigint | yes |
| position_id | bigint | yes |
| deal | varchar(256) | yes |
| side | varchar(256) | yes |
| price | float | yes |
| volume | bigint | yes |
| commission | bigint | yes |
| gross | bigint | yes |
| swap | bigint | yes |
| money_digits | bigint | yes |
| recv_ms | bigint | yes |
| broker_ts_ms | bigint | yes |
| broker_create_ms | bigint | yes |
| deal_id | bigint | yes |
| deal_volume | bigint | yes |
| bid | float | yes |
| ask | float | yes |
| quote_ms | bigint | yes |
| quote_age_ms | bigint | yes |
| spread | float | yes |

#### `trading.at_order`

- Rows (approx): 18,520; compression: PAGE
- Primary key: `(ts, instance, client_order_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| client_order_id | varchar(256) | no |
| run_id | bigint | yes |
| ts_ms | bigint | yes |
| symbol_id | bigint | yes |
| side | varchar(256) | yes |
| volume | bigint | yes |
| kind | varchar(256) | yes |
| order_type | varchar(256) | yes |
| limit_price | bigint | yes |
| expiry_ms | bigint | yes |
| stop_rel | bigint | yes |
| signal_id | varchar(256) | yes |
| label | varchar(256) | yes |
| order_id | bigint | yes |
| position_id | bigint | yes |
| status | varchar(256) | yes |
| error_code | varchar(256) | yes |
| slot_end_ms | bigint | yes |
| decision_ms | bigint | yes |
| send_ms | bigint | yes |
| ack_recv_ms | bigint | yes |
| ack_broker_ms | bigint | yes |
| order_create_ms | bigint | yes |
| order_update_ms | bigint | yes |
| first_fill_recv_ms | bigint | yes |
| first_fill_broker_ms | bigint | yes |
| last_fill_recv_ms | bigint | yes |
| last_fill_broker_ms | bigint | yes |
| filled_volume | bigint | yes |
| fill_count | bigint | yes |
| vwap | float | yes |
| error_desc | varchar(256) | yes |
| dec_bid | float | yes |
| dec_ask | float | yes |
| dec_quote_ms | bigint | yes |
| dec_quote_age_ms | bigint | yes |
| dec_spread | float | yes |
| send_bid | float | yes |
| send_ask | float | yes |
| send_quote_ms | bigint | yes |
| send_quote_age_ms | bigint | yes |
| send_spread | float | yes |

#### `trading.at_risk_event`

- Rows (approx): 11,390; compression: PAGE
- Primary key: `(ts, instance, id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| id | bigint | no |
| run_id | bigint | yes |
| ts_ms | bigint | yes |
| symbol_id | bigint | yes |
| kind | varchar(256) | yes |
| detail | varchar(512) | yes |
| error_code | varchar(256) | yes |
| error_desc | varchar(256) | yes |
| client_order_id | varchar(256) | yes |
| order_id | bigint | yes |

#### `trading.at_run`

- Rows (approx): 138; compression: PAGE
- Primary key: `(ts, instance, run_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| run_id | bigint | no |
| mode | varchar(256) | yes |
| git_sha | varchar(256) | yes |
| config_json | varchar(4000) | yes |
| account_id | bigint | yes |
| is_live | bigint | yes |
| broker | varchar(256) | yes |
| started_ms | bigint | yes |
| ended_ms | bigint | yes |
| j_instance | varchar(256) | yes |

#### `trading.at_schema_version`

- Rows (approx): 59; compression: PAGE
- Primary key: `(ts, instance, version)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| version | bigint | no |
| applied_ms | bigint | yes |
| note | varchar(256) | yes |

#### `trading.at_signal`

- Rows (approx): 205,147; compression: PAGE
- Primary key: `(ts, instance, signal_id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| signal_id | varchar(256) | no |
| run_id | bigint | yes |
| ts_ms | bigint | yes |
| symbol_id | bigint | yes |
| slot_end_ms | bigint | yes |
| z_poc | float | yes |
| z_range | float | yes |
| events_z | float | yes |
| spread | float | yes |
| approx_share | float | yes |
| decision | varchar(256) | yes |
| reason | varchar(256) | yes |
| taker_entry | float | yes |
| taker_exit | float | yes |
| taker_pnl_bps | float | yes |
| maker_outcome | varchar(256) | yes |
| maker_fill_price | float | yes |
| cf_return_bps | float | yes |
| bid | float | yes |
| ask | float | yes |
| quote_ms | bigint | yes |
| quote_age_ms | bigint | yes |
| z_dir | float | yes |
| z_confirm | float | yes |
| roles_json | varchar(max) | yes |

#### `trading.at_trade`

- Rows (approx): 10,204; compression: PAGE
- Primary key: `(ts, instance, id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| id | bigint | no |
| run_id | bigint | yes |
| symbol_id | bigint | yes |
| side | varchar(256) | yes |
| volume | bigint | yes |
| signal_id | varchar(256) | yes |
| client_order_id | varchar(256) | yes |
| position_id | bigint | yes |
| entry_ms | bigint | yes |
| exit_ms | bigint | yes |
| entry_price | float | yes |
| exit_price | float | yes |
| reason | varchar(256) | yes |
| pnl_bps_mid | float | yes |
| pnl_bps_price | float | yes |
| pnl_net | float | yes |
| gross | float | yes |
| commission | float | yes |
| swap | float | yes |
| money_digits | bigint | yes |
| adverse_bps | float | yes |
| markout_bps | float | yes |
| exit_client_order_id | varchar(256) | yes |
| entry_send_ms | bigint | yes |
| exit_send_ms | bigint | yes |
| entry_recv_ms | bigint | yes |
| exit_recv_ms | bigint | yes |
| entry_broker_ms | bigint | yes |
| exit_broker_ms | bigint | yes |
| entry_slip_bps | float | yes |
| exit_slip_bps | float | yes |
| entry_spread_bps | float | yes |
| exit_spread_bps | float | yes |

#### `trading.at_transition`

- Rows (approx): 84,921; compression: PAGE
- Primary key: `(ts, instance, id)`, clustered, IGNORE_DUP_KEY = ON

| column | type | nullable |
| --- | --- | --- |
| ts | datetime2(6) | no |
| instance | varchar(32) | no |
| timeframe | varchar(32) | yes |
| run_mode | varchar(32) | yes |
| id | bigint | no |
| run_id | bigint | yes |
| ts_ms | bigint | yes |
| symbol_id | bigint | yes |
| from_state | varchar(256) | yes |
| to_state | varchar(256) | yes |
| client_order_id | varchar(256) | yes |
| detail | varchar(256) | yes |

## QuestDB (local, short retention)

Source: `tables()` and `table_columns()`.

### `at_bar`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| symbol_id | LONG | False | 0 |
| slot_end_ms | LONG | False | 0 |
| has_data | LONG | False | 0 |
| events | LONG | False | 0 |
| mid_open | DOUBLE | False | 0 |
| mid_high | DOUBLE | False | 0 |
| mid_low | DOUBLE | False | 0 |
| mid_close | DOUBLE | False | 0 |
| spread_mean | DOUBLE | False | 0 |
| spread_median | DOUBLE | False | 0 |
| rel_spread_mean | DOUBLE | False | 0 |
| realised_vol_pct | DOUBLE | False | 0 |
| vap_poc | DOUBLE | False | 0 |
| vap_va_low | DOUBLE | False | 0 |
| vap_va_high | DOUBLE | False | 0 |
| vap_volume_events | DOUBLE | False | 0 |
| approx_share | DOUBLE | False | 0 |

### `at_fill`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| id | LONG | False | 0 |
| run_id | LONG | False | 0 |
| ts_ms | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| client_order_id | VARCHAR | False | 0 |
| order_id | LONG | False | 0 |
| position_id | LONG | False | 0 |
| deal | VARCHAR | False | 0 |
| side | VARCHAR | False | 0 |
| price | DOUBLE | False | 0 |
| volume | LONG | False | 0 |
| commission | LONG | False | 0 |
| gross | LONG | False | 0 |
| swap | LONG | False | 0 |
| money_digits | LONG | False | 0 |
| recv_ms | LONG | False | 0 |
| broker_ts_ms | LONG | False | 0 |
| broker_create_ms | LONG | False | 0 |
| deal_id | LONG | False | 0 |
| deal_volume | LONG | False | 0 |
| bid | DOUBLE | False | 0 |
| ask | DOUBLE | False | 0 |
| quote_ms | LONG | False | 0 |
| quote_age_ms | LONG | False | 0 |
| spread | DOUBLE | False | 0 |

### `at_order`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| client_order_id | VARCHAR | False | 0 |
| run_id | LONG | False | 0 |
| ts_ms | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| side | VARCHAR | False | 0 |
| volume | LONG | False | 0 |
| kind | VARCHAR | False | 0 |
| order_type | VARCHAR | False | 0 |
| limit_price | LONG | False | 0 |
| expiry_ms | LONG | False | 0 |
| stop_rel | LONG | False | 0 |
| signal_id | VARCHAR | False | 0 |
| label | VARCHAR | False | 0 |
| order_id | LONG | False | 0 |
| position_id | LONG | False | 0 |
| status | VARCHAR | False | 0 |
| error_code | VARCHAR | False | 0 |
| slot_end_ms | LONG | False | 0 |
| decision_ms | LONG | False | 0 |
| send_ms | LONG | False | 0 |
| ack_recv_ms | LONG | False | 0 |
| ack_broker_ms | LONG | False | 0 |
| order_create_ms | LONG | False | 0 |
| order_update_ms | LONG | False | 0 |
| first_fill_recv_ms | LONG | False | 0 |
| first_fill_broker_ms | LONG | False | 0 |
| last_fill_recv_ms | LONG | False | 0 |
| last_fill_broker_ms | LONG | False | 0 |
| filled_volume | LONG | False | 0 |
| fill_count | LONG | False | 0 |
| vwap | DOUBLE | False | 0 |
| error_desc | VARCHAR | False | 0 |
| dec_bid | DOUBLE | False | 0 |
| dec_ask | DOUBLE | False | 0 |
| dec_quote_ms | LONG | False | 0 |
| dec_quote_age_ms | LONG | False | 0 |
| dec_spread | DOUBLE | False | 0 |
| send_bid | DOUBLE | False | 0 |
| send_ask | DOUBLE | False | 0 |
| send_quote_ms | LONG | False | 0 |
| send_quote_age_ms | LONG | False | 0 |
| send_spread | DOUBLE | False | 0 |

### `at_risk_event`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| id | LONG | False | 0 |
| run_id | LONG | False | 0 |
| ts_ms | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| kind | VARCHAR | False | 0 |
| detail | VARCHAR | False | 0 |
| error_code | VARCHAR | False | 0 |
| error_desc | VARCHAR | False | 0 |
| client_order_id | VARCHAR | False | 0 |
| order_id | LONG | False | 0 |

### `at_run`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| run_id | LONG | False | 0 |
| mode | VARCHAR | False | 0 |
| git_sha | VARCHAR | False | 0 |
| config_json | VARCHAR | False | 0 |
| account_id | LONG | False | 0 |
| is_live | LONG | False | 0 |
| broker | VARCHAR | False | 0 |
| started_ms | LONG | False | 0 |
| ended_ms | LONG | False | 0 |
| j_instance | VARCHAR | False | 0 |

### `at_schema_version`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| version | LONG | False | 0 |
| applied_ms | LONG | False | 0 |
| note | VARCHAR | False | 0 |

### `at_signal`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| signal_id | VARCHAR | False | 0 |
| run_id | LONG | False | 0 |
| ts_ms | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| slot_end_ms | LONG | False | 0 |
| z_poc | DOUBLE | False | 0 |
| z_range | DOUBLE | False | 0 |
| events_z | DOUBLE | False | 0 |
| spread | DOUBLE | False | 0 |
| approx_share | DOUBLE | False | 0 |
| decision | VARCHAR | False | 0 |
| reason | VARCHAR | False | 0 |
| taker_entry | DOUBLE | False | 0 |
| taker_exit | DOUBLE | False | 0 |
| taker_pnl_bps | DOUBLE | False | 0 |
| maker_outcome | VARCHAR | False | 0 |
| maker_fill_price | DOUBLE | False | 0 |
| cf_return_bps | DOUBLE | False | 0 |
| bid | DOUBLE | False | 0 |
| ask | DOUBLE | False | 0 |
| quote_ms | LONG | False | 0 |
| quote_age_ms | LONG | False | 0 |
| z_dir | DOUBLE | False | 0 |
| z_confirm | DOUBLE | False | 0 |
| roles_json | VARCHAR | False | 0 |

### `at_trade`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| id | LONG | False | 0 |
| run_id | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| side | VARCHAR | False | 0 |
| volume | LONG | False | 0 |
| signal_id | VARCHAR | False | 0 |
| client_order_id | VARCHAR | False | 0 |
| position_id | LONG | False | 0 |
| entry_ms | LONG | False | 0 |
| exit_ms | LONG | False | 0 |
| entry_price | DOUBLE | False | 0 |
| exit_price | DOUBLE | False | 0 |
| reason | VARCHAR | False | 0 |
| pnl_bps_mid | DOUBLE | False | 0 |
| pnl_bps_price | DOUBLE | False | 0 |
| pnl_net | DOUBLE | False | 0 |
| gross | DOUBLE | False | 0 |
| commission | DOUBLE | False | 0 |
| swap | DOUBLE | False | 0 |
| money_digits | LONG | False | 0 |
| adverse_bps | DOUBLE | False | 0 |
| markout_bps | DOUBLE | False | 0 |
| exit_client_order_id | VARCHAR | False | 0 |
| entry_send_ms | LONG | False | 0 |
| exit_send_ms | LONG | False | 0 |
| entry_recv_ms | LONG | False | 0 |
| exit_recv_ms | LONG | False | 0 |
| entry_broker_ms | LONG | False | 0 |
| exit_broker_ms | LONG | False | 0 |
| entry_slip_bps | DOUBLE | False | 0 |
| exit_slip_bps | DOUBLE | False | 0 |
| entry_spread_bps | DOUBLE | False | 0 |
| exit_spread_bps | DOUBLE | False | 0 |

### `at_transition`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| instance | SYMBOL | False | 256 |
| timeframe | SYMBOL | False | 256 |
| run_mode | SYMBOL | False | 256 |
| id | LONG | False | 0 |
| run_id | LONG | False | 0 |
| ts_ms | LONG | False | 0 |
| symbol_id | LONG | False | 0 |
| from_state | VARCHAR | False | 0 |
| to_state | VARCHAR | False | 0 |
| client_order_id | VARCHAR | False | 0 |
| detail | VARCHAR | False | 0 |

### `bn_agg_trade`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| agg_id | LONG | False | 0 |
| price | DOUBLE | False | 0 |
| qty | DOUBLE | False | 0 |
| first_trade_id | LONG | False | 0 |
| last_trade_id | LONG | False | 0 |
| is_buyer_maker | BOOLEAN | False | 0 |

### `bn_book_l20`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| final_update_id | LONG | False | 0 |
| bid_px_1 | DOUBLE | False | 0 |
| bid_px_2 | DOUBLE | False | 0 |
| bid_px_3 | DOUBLE | False | 0 |
| bid_px_4 | DOUBLE | False | 0 |
| bid_px_5 | DOUBLE | False | 0 |
| bid_px_6 | DOUBLE | False | 0 |
| bid_px_7 | DOUBLE | False | 0 |
| bid_px_8 | DOUBLE | False | 0 |
| bid_px_9 | DOUBLE | False | 0 |
| bid_px_10 | DOUBLE | False | 0 |
| bid_px_11 | DOUBLE | False | 0 |
| bid_px_12 | DOUBLE | False | 0 |
| bid_px_13 | DOUBLE | False | 0 |
| bid_px_14 | DOUBLE | False | 0 |
| bid_px_15 | DOUBLE | False | 0 |
| bid_px_16 | DOUBLE | False | 0 |
| bid_px_17 | DOUBLE | False | 0 |
| bid_px_18 | DOUBLE | False | 0 |
| bid_px_19 | DOUBLE | False | 0 |
| bid_px_20 | DOUBLE | False | 0 |
| bid_qty_1 | DOUBLE | False | 0 |
| bid_qty_2 | DOUBLE | False | 0 |
| bid_qty_3 | DOUBLE | False | 0 |
| bid_qty_4 | DOUBLE | False | 0 |
| bid_qty_5 | DOUBLE | False | 0 |
| bid_qty_6 | DOUBLE | False | 0 |
| bid_qty_7 | DOUBLE | False | 0 |
| bid_qty_8 | DOUBLE | False | 0 |
| bid_qty_9 | DOUBLE | False | 0 |
| bid_qty_10 | DOUBLE | False | 0 |
| bid_qty_11 | DOUBLE | False | 0 |
| bid_qty_12 | DOUBLE | False | 0 |
| bid_qty_13 | DOUBLE | False | 0 |
| bid_qty_14 | DOUBLE | False | 0 |
| bid_qty_15 | DOUBLE | False | 0 |
| bid_qty_16 | DOUBLE | False | 0 |
| bid_qty_17 | DOUBLE | False | 0 |
| bid_qty_18 | DOUBLE | False | 0 |
| bid_qty_19 | DOUBLE | False | 0 |
| bid_qty_20 | DOUBLE | False | 0 |
| ask_px_1 | DOUBLE | False | 0 |
| ask_px_2 | DOUBLE | False | 0 |
| ask_px_3 | DOUBLE | False | 0 |
| ask_px_4 | DOUBLE | False | 0 |
| ask_px_5 | DOUBLE | False | 0 |
| ask_px_6 | DOUBLE | False | 0 |
| ask_px_7 | DOUBLE | False | 0 |
| ask_px_8 | DOUBLE | False | 0 |
| ask_px_9 | DOUBLE | False | 0 |
| ask_px_10 | DOUBLE | False | 0 |
| ask_px_11 | DOUBLE | False | 0 |
| ask_px_12 | DOUBLE | False | 0 |
| ask_px_13 | DOUBLE | False | 0 |
| ask_px_14 | DOUBLE | False | 0 |
| ask_px_15 | DOUBLE | False | 0 |
| ask_px_16 | DOUBLE | False | 0 |
| ask_px_17 | DOUBLE | False | 0 |
| ask_px_18 | DOUBLE | False | 0 |
| ask_px_19 | DOUBLE | False | 0 |
| ask_px_20 | DOUBLE | False | 0 |
| ask_qty_1 | DOUBLE | False | 0 |
| ask_qty_2 | DOUBLE | False | 0 |
| ask_qty_3 | DOUBLE | False | 0 |
| ask_qty_4 | DOUBLE | False | 0 |
| ask_qty_5 | DOUBLE | False | 0 |
| ask_qty_6 | DOUBLE | False | 0 |
| ask_qty_7 | DOUBLE | False | 0 |
| ask_qty_8 | DOUBLE | False | 0 |
| ask_qty_9 | DOUBLE | False | 0 |
| ask_qty_10 | DOUBLE | False | 0 |
| ask_qty_11 | DOUBLE | False | 0 |
| ask_qty_12 | DOUBLE | False | 0 |
| ask_qty_13 | DOUBLE | False | 0 |
| ask_qty_14 | DOUBLE | False | 0 |
| ask_qty_15 | DOUBLE | False | 0 |
| ask_qty_16 | DOUBLE | False | 0 |
| ask_qty_17 | DOUBLE | False | 0 |
| ask_qty_18 | DOUBLE | False | 0 |
| ask_qty_19 | DOUBLE | False | 0 |
| ask_qty_20 | DOUBLE | False | 0 |

### `bn_book_l5`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| final_update_id | LONG | False | 0 |
| bid_px_1 | DOUBLE | False | 0 |
| bid_px_2 | DOUBLE | False | 0 |
| bid_px_3 | DOUBLE | False | 0 |
| bid_px_4 | DOUBLE | False | 0 |
| bid_px_5 | DOUBLE | False | 0 |
| bid_qty_1 | DOUBLE | False | 0 |
| bid_qty_2 | DOUBLE | False | 0 |
| bid_qty_3 | DOUBLE | False | 0 |
| bid_qty_4 | DOUBLE | False | 0 |
| bid_qty_5 | DOUBLE | False | 0 |
| ask_px_1 | DOUBLE | False | 0 |
| ask_px_2 | DOUBLE | False | 0 |
| ask_px_3 | DOUBLE | False | 0 |
| ask_px_4 | DOUBLE | False | 0 |
| ask_px_5 | DOUBLE | False | 0 |
| ask_qty_1 | DOUBLE | False | 0 |
| ask_qty_2 | DOUBLE | False | 0 |
| ask_qty_3 | DOUBLE | False | 0 |
| ask_qty_4 | DOUBLE | False | 0 |
| ask_qty_5 | DOUBLE | False | 0 |
| bid_qty_sum_5 | DOUBLE | False | 0 |
| ask_qty_sum_5 | DOUBLE | False | 0 |
| mid | DOUBLE | False | 0 |
| microprice | DOUBLE | False | 0 |

### `bn_book_ticker`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| update_id | LONG | False | 0 |
| bid_px | DOUBLE | False | 0 |
| bid_qty | DOUBLE | False | 0 |
| ask_px | DOUBLE | False | 0 |
| ask_qty | DOUBLE | False | 0 |

### `bn_collector_event`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| kind | SYMBOL | False | 256 |
| detail | STRING | False | 0 |

### `bn_depth_snapshot`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| snapshot_id | LONG | False | 0 |
| side | SYMBOL | False | 256 |
| level | INT | False | 0 |
| price | DOUBLE | False | 0 |
| qty | DOUBLE | False | 0 |

### `bn_force_order`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| side | SYMBOL | False | 256 |
| order_type | SYMBOL | False | 256 |
| tif | SYMBOL | False | 256 |
| qty | DOUBLE | False | 0 |
| price | DOUBLE | False | 0 |
| avg_price | DOUBLE | False | 0 |
| status | SYMBOL | False | 256 |
| last_filled_qty | DOUBLE | False | 0 |
| filled_qty | DOUBLE | False | 0 |

### `bn_mark_price`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |
| symbol | SYMBOL | False | 256 |
| mark_px | DOUBLE | False | 0 |
| index_px | DOUBLE | False | 0 |
| est_settle_px | DOUBLE | False | 0 |
| funding_rate | DOUBLE | False | 0 |
| next_funding_ts | TIMESTAMP | False | 0 |

### `bn_trading_session`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| market | SYMBOL | False | 256 |
| session_type | SYMBOL | False | 256 |
| start_ts | TIMESTAMP | False | 0 |
| end_ts | TIMESTAMP | False | 0 |
| event_ts | TIMESTAMP | False | 0 |
| recv_ts | TIMESTAMP | False | 0 |

### `ct_depth`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| ts_recv | TIMESTAMP | False | 0 |
| account | SYMBOL | False | 256 |
| symbol_id | SYMBOL | False | 256 |
| broker | SYMBOL | False | 256 |
| event_seq | LONG | False | 0 |
| total_bid | DOUBLE | False | 0 |
| total_ask | DOUBLE | False | 0 |
| best_bid | DOUBLE | False | 0 |
| best_ask | DOUBLE | False | 0 |
| imbalance | DOUBLE | False | 0 |
| imbalance_ratio | DOUBLE | False | 0 |
| vwap_bid | DOUBLE | False | 0 |
| vwap_ask | DOUBLE | False | 0 |
| vwap_spread | DOUBLE | False | 0 |
| rel_spread | DOUBLE | False | 0 |
| rel_vwap_spread | DOUBLE | False | 0 |
| valid | BOOLEAN | False | 0 |
| bids | VARCHAR | False | 0 |
| asks | VARCHAR | False | 0 |

### `ct_spot`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| ts_recv | TIMESTAMP | False | 0 |
| account | SYMBOL | False | 256 |
| symbol_id | SYMBOL | False | 256 |
| broker | SYMBOL | False | 256 |
| seq | LONG | False | 0 |
| bid | DOUBLE | False | 0 |
| ask | DOUBLE | False | 0 |

### `dp_gap`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| src | SYMBOL | False | 256 |
| run | SYMBOL | False | 256 |
| from_pseq | LONG | False | 0 |
| to_pseq | LONG | False | 0 |

### `dp_visibility`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| target | SYMBOL | False | 256 |
| recv_ts | TIMESTAMP | False | 0 |
| latency_us | LONG | False | 0 |

### `dp_writer_event`

- designated timestamp `ts`; partition by HOUR; ttlValue 47; ttlUnit HOUR

| column | type | indexed | symbol capacity |
| --- | --- | --- | --- |
| ts | TIMESTAMP | False | 0 |
| kind | SYMBOL | False | 256 |
| detail | STRING | False | 0 |

## SQLite `axioma.db`

Record store of the web app and the flat export (`webapp/data/axioma.db`).

### `metrics_15m`

- Rows: 15,842; primary key: `(ctid_trader_account, symbol_id, slot_end)`

| column | type | not null |
| --- | --- | --- |
| slot_start | TEXT | no |
| slot_end | TEXT | yes |
| broker | TEXT | no |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| has_data | INTEGER | no |
| events | INTEGER | no |
| book_buckets | INTEGER | no |
| mid_open | REAL | no |
| mid_high | REAL | no |
| mid_low | REAL | no |
| mid_close | REAL | no |
| log_return | REAL | no |
| change_pct | REAL | no |
| spread_mean | REAL | no |
| spread_median | REAL | no |
| spread_min | REAL | no |
| spread_max | REAL | no |
| rel_spread_mean | REAL | no |
| realised_vol_pct | REAL | no |
| acf_lag1 | REAL | no |
| acf_lag2 | REAL | no |
| acf_lag3 | REAL | no |
| acf_band | REAL | no |
| flow_buy_events | INTEGER | no |
| flow_sell_events | INTEGER | no |
| flow_imbalance | REAL | no |
| book_imbalance | REAL | no |
| burst_threshold | REAL | no |
| burst_count | INTEGER | no |
| burst_impact_60s_bps | REAL | no |
| tick_distinct_timestamps | INTEGER | no |
| tick_shared_timestamp_share | REAL | no |
| tick_median_gap_ms | REAL | no |
| vap_60m_poc | REAL | no |
| vap_60m_va_low | REAL | no |
| vap_60m_va_high | REAL | no |
| vap_60m_volume_events | REAL | no |
| vap_60m_hvn_count | INTEGER | no |
| vap_60m_hvn_top_price | REAL | no |
| vap_60m_coverage | REAL | no |
| vap_120m_poc | REAL | no |
| vap_120m_va_low | REAL | no |
| vap_120m_va_high | REAL | no |
| vap_120m_volume_events | REAL | no |
| vap_120m_hvn_count | INTEGER | no |
| vap_120m_hvn_top_price | REAL | no |
| vap_120m_coverage | REAL | no |
| vap_180m_poc | REAL | no |
| vap_180m_va_low | REAL | no |
| vap_180m_va_high | REAL | no |
| vap_180m_volume_events | REAL | no |
| vap_180m_hvn_count | INTEGER | no |
| vap_180m_hvn_top_price | REAL | no |
| vap_180m_coverage | REAL | no |
| vap_240m_poc | REAL | no |
| vap_240m_va_low | REAL | no |
| vap_240m_va_high | REAL | no |
| vap_240m_volume_events | REAL | no |
| vap_240m_hvn_count | INTEGER | no |
| vap_240m_hvn_top_price | REAL | no |
| vap_240m_coverage | REAL | no |
| computed_at | TEXT | no |
- Index `idx_metrics_15m_slot`: `(slot_end)`
- Index `sqlite_autoindex_metrics_15m_1` (unique): `(ctid_trader_account, symbol_id, slot_end)`

### `metrics_1h`

- Rows: 4,070; primary key: `(ctid_trader_account, symbol_id, slot_end)`

| column | type | not null |
| --- | --- | --- |
| slot_start | TEXT | no |
| slot_end | TEXT | yes |
| broker | TEXT | no |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| has_data | INTEGER | no |
| events | INTEGER | no |
| book_buckets | INTEGER | no |
| mid_open | REAL | no |
| mid_high | REAL | no |
| mid_low | REAL | no |
| mid_close | REAL | no |
| log_return | REAL | no |
| change_pct | REAL | no |
| spread_mean | REAL | no |
| spread_median | REAL | no |
| spread_min | REAL | no |
| spread_max | REAL | no |
| rel_spread_mean | REAL | no |
| realised_vol_pct | REAL | no |
| acf_lag1 | REAL | no |
| acf_lag2 | REAL | no |
| acf_lag3 | REAL | no |
| acf_band | REAL | no |
| flow_buy_events | INTEGER | no |
| flow_sell_events | INTEGER | no |
| flow_imbalance | REAL | no |
| book_imbalance | REAL | no |
| burst_threshold | REAL | no |
| burst_count | INTEGER | no |
| burst_impact_60s_bps | REAL | no |
| tick_distinct_timestamps | INTEGER | no |
| tick_shared_timestamp_share | REAL | no |
| tick_median_gap_ms | REAL | no |
| vap_60m_poc | REAL | no |
| vap_60m_va_low | REAL | no |
| vap_60m_va_high | REAL | no |
| vap_60m_volume_events | REAL | no |
| vap_60m_hvn_count | INTEGER | no |
| vap_60m_hvn_top_price | REAL | no |
| vap_60m_coverage | REAL | no |
| vap_120m_poc | REAL | no |
| vap_120m_va_low | REAL | no |
| vap_120m_va_high | REAL | no |
| vap_120m_volume_events | REAL | no |
| vap_120m_hvn_count | INTEGER | no |
| vap_120m_hvn_top_price | REAL | no |
| vap_120m_coverage | REAL | no |
| vap_180m_poc | REAL | no |
| vap_180m_va_low | REAL | no |
| vap_180m_va_high | REAL | no |
| vap_180m_volume_events | REAL | no |
| vap_180m_hvn_count | INTEGER | no |
| vap_180m_hvn_top_price | REAL | no |
| vap_180m_coverage | REAL | no |
| vap_240m_poc | REAL | no |
| vap_240m_va_low | REAL | no |
| vap_240m_va_high | REAL | no |
| vap_240m_volume_events | REAL | no |
| vap_240m_hvn_count | INTEGER | no |
| vap_240m_hvn_top_price | REAL | no |
| vap_240m_coverage | REAL | no |
| computed_at | TEXT | no |
- Index `idx_metrics_1h_slot`: `(slot_end)`
- Index `sqlite_autoindex_metrics_1h_1` (unique): `(ctid_trader_account, symbol_id, slot_end)`

### `metrics_1m`

- Rows: 177,858; primary key: `(ctid_trader_account, symbol_id, slot_end)`

| column | type | not null |
| --- | --- | --- |
| slot_start | TEXT | no |
| slot_end | TEXT | yes |
| broker | TEXT | no |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| has_data | INTEGER | no |
| events | INTEGER | no |
| book_buckets | INTEGER | no |
| mid_open | REAL | no |
| mid_high | REAL | no |
| mid_low | REAL | no |
| mid_close | REAL | no |
| log_return | REAL | no |
| change_pct | REAL | no |
| spread_mean | REAL | no |
| spread_median | REAL | no |
| spread_min | REAL | no |
| spread_max | REAL | no |
| rel_spread_mean | REAL | no |
| realised_vol_pct | REAL | no |
| acf_lag1 | REAL | no |
| acf_lag2 | REAL | no |
| acf_lag3 | REAL | no |
| acf_band | REAL | no |
| flow_buy_events | INTEGER | no |
| flow_sell_events | INTEGER | no |
| flow_imbalance | REAL | no |
| book_imbalance | REAL | no |
| burst_threshold | REAL | no |
| burst_count | INTEGER | no |
| burst_impact_60s_bps | REAL | no |
| tick_distinct_timestamps | INTEGER | no |
| tick_shared_timestamp_share | REAL | no |
| tick_median_gap_ms | REAL | no |
| vap_15m_poc | REAL | no |
| vap_15m_va_low | REAL | no |
| vap_15m_va_high | REAL | no |
| vap_15m_volume_events | REAL | no |
| vap_15m_hvn_count | INTEGER | no |
| vap_15m_hvn_top_price | REAL | no |
| vap_15m_coverage | REAL | no |
| vap_30m_poc | REAL | no |
| vap_30m_va_low | REAL | no |
| vap_30m_va_high | REAL | no |
| vap_30m_volume_events | REAL | no |
| vap_30m_hvn_count | INTEGER | no |
| vap_30m_hvn_top_price | REAL | no |
| vap_30m_coverage | REAL | no |
| vap_60m_poc | REAL | no |
| vap_60m_va_low | REAL | no |
| vap_60m_va_high | REAL | no |
| vap_60m_volume_events | REAL | no |
| vap_60m_hvn_count | INTEGER | no |
| vap_60m_hvn_top_price | REAL | no |
| vap_60m_coverage | REAL | no |
| computed_at | TEXT | no |
- Index `idx_metrics_1m_slot`: `(slot_end)`
- Index `sqlite_autoindex_metrics_1m_1` (unique): `(ctid_trader_account, symbol_id, slot_end)`

### `metrics_30m`

- Rows: 7,998; primary key: `(ctid_trader_account, symbol_id, slot_end)`

| column | type | not null |
| --- | --- | --- |
| slot_start | TEXT | no |
| slot_end | TEXT | yes |
| broker | TEXT | no |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| has_data | INTEGER | no |
| events | INTEGER | no |
| book_buckets | INTEGER | no |
| mid_open | REAL | no |
| mid_high | REAL | no |
| mid_low | REAL | no |
| mid_close | REAL | no |
| log_return | REAL | no |
| change_pct | REAL | no |
| spread_mean | REAL | no |
| spread_median | REAL | no |
| spread_min | REAL | no |
| spread_max | REAL | no |
| rel_spread_mean | REAL | no |
| realised_vol_pct | REAL | no |
| acf_lag1 | REAL | no |
| acf_lag2 | REAL | no |
| acf_lag3 | REAL | no |
| acf_band | REAL | no |
| flow_buy_events | INTEGER | no |
| flow_sell_events | INTEGER | no |
| flow_imbalance | REAL | no |
| book_imbalance | REAL | no |
| burst_threshold | REAL | no |
| burst_count | INTEGER | no |
| burst_impact_60s_bps | REAL | no |
| tick_distinct_timestamps | INTEGER | no |
| tick_shared_timestamp_share | REAL | no |
| tick_median_gap_ms | REAL | no |
| vap_60m_poc | REAL | no |
| vap_60m_va_low | REAL | no |
| vap_60m_va_high | REAL | no |
| vap_60m_volume_events | REAL | no |
| vap_60m_hvn_count | INTEGER | no |
| vap_60m_hvn_top_price | REAL | no |
| vap_60m_coverage | REAL | no |
| vap_120m_poc | REAL | no |
| vap_120m_va_low | REAL | no |
| vap_120m_va_high | REAL | no |
| vap_120m_volume_events | REAL | no |
| vap_120m_hvn_count | INTEGER | no |
| vap_120m_hvn_top_price | REAL | no |
| vap_120m_coverage | REAL | no |
| vap_180m_poc | REAL | no |
| vap_180m_va_low | REAL | no |
| vap_180m_va_high | REAL | no |
| vap_180m_volume_events | REAL | no |
| vap_180m_hvn_count | INTEGER | no |
| vap_180m_hvn_top_price | REAL | no |
| vap_180m_coverage | REAL | no |
| vap_240m_poc | REAL | no |
| vap_240m_va_low | REAL | no |
| vap_240m_va_high | REAL | no |
| vap_240m_volume_events | REAL | no |
| vap_240m_hvn_count | INTEGER | no |
| vap_240m_hvn_top_price | REAL | no |
| vap_240m_coverage | REAL | no |
| computed_at | TEXT | no |
- Index `idx_metrics_30m_slot`: `(slot_end)`
- Index `sqlite_autoindex_metrics_30m_1` (unique): `(ctid_trader_account, symbol_id, slot_end)`

### `metrics_5m`

- Rows: 37,847; primary key: `(ctid_trader_account, symbol_id, slot_end)`

| column | type | not null |
| --- | --- | --- |
| slot_start | TEXT | no |
| slot_end | TEXT | yes |
| broker | TEXT | no |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| has_data | INTEGER | no |
| events | INTEGER | no |
| book_buckets | INTEGER | no |
| mid_open | REAL | no |
| mid_high | REAL | no |
| mid_low | REAL | no |
| mid_close | REAL | no |
| log_return | REAL | no |
| change_pct | REAL | no |
| spread_mean | REAL | no |
| spread_median | REAL | no |
| spread_min | REAL | no |
| spread_max | REAL | no |
| rel_spread_mean | REAL | no |
| realised_vol_pct | REAL | no |
| acf_lag1 | REAL | no |
| acf_lag2 | REAL | no |
| acf_lag3 | REAL | no |
| acf_band | REAL | no |
| flow_buy_events | INTEGER | no |
| flow_sell_events | INTEGER | no |
| flow_imbalance | REAL | no |
| book_imbalance | REAL | no |
| burst_threshold | REAL | no |
| burst_count | INTEGER | no |
| burst_impact_60s_bps | REAL | no |
| tick_distinct_timestamps | INTEGER | no |
| tick_shared_timestamp_share | REAL | no |
| tick_median_gap_ms | REAL | no |
| vap_60m_poc | REAL | no |
| vap_60m_va_low | REAL | no |
| vap_60m_va_high | REAL | no |
| vap_60m_volume_events | REAL | no |
| vap_60m_hvn_count | INTEGER | no |
| vap_60m_hvn_top_price | REAL | no |
| vap_60m_coverage | REAL | no |
| vap_120m_poc | REAL | no |
| vap_120m_va_low | REAL | no |
| vap_120m_va_high | REAL | no |
| vap_120m_volume_events | REAL | no |
| vap_120m_hvn_count | INTEGER | no |
| vap_120m_hvn_top_price | REAL | no |
| vap_120m_coverage | REAL | no |
| vap_180m_poc | REAL | no |
| vap_180m_va_low | REAL | no |
| vap_180m_va_high | REAL | no |
| vap_180m_volume_events | REAL | no |
| vap_180m_hvn_count | INTEGER | no |
| vap_180m_hvn_top_price | REAL | no |
| vap_180m_coverage | REAL | no |
| vap_240m_poc | REAL | no |
| vap_240m_va_low | REAL | no |
| vap_240m_va_high | REAL | no |
| vap_240m_volume_events | REAL | no |
| vap_240m_hvn_count | INTEGER | no |
| vap_240m_hvn_top_price | REAL | no |
| vap_240m_coverage | REAL | no |
| computed_at | TEXT | no |
- Index `idx_metrics_5m_slot`: `(slot_end)`
- Index `sqlite_autoindex_metrics_5m_1` (unique): `(ctid_trader_account, symbol_id, slot_end)`

### `schema_version`

- Rows: 1; primary key: none

| column | type | not null |
| --- | --- | --- |
| version | INTEGER | yes |

### `symbol_manual`

- Rows: 7; primary key: `(broker, ctid_trader_account, symbol_id)`

| column | type | not null |
| --- | --- | --- |
| broker | TEXT | yes |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | yes |
| standardized_name | TEXT | yes |
| asset_class | TEXT | yes |
| updated_at | TEXT | yes |
- Index `sqlite_autoindex_symbol_manual_1` (unique): `(broker, ctid_trader_account, symbol_id)`

### `symbol_mapping`

- Rows: 0; primary key: `(broker, ctid_trader_account, symbol_id)`

| column | type | not null |
| --- | --- | --- |
| broker | TEXT | yes |
| ctid_trader_account | TEXT | yes |
| symbol_id | INTEGER | yes |
| symbol_name | TEXT | no |
| standardized_name | TEXT | no |
| asset_class | TEXT | no |
| captured_at | TEXT | yes |
- Index `sqlite_autoindex_symbol_mapping_1` (unique): `(broker, ctid_trader_account, symbol_id)`

### `vap_level`

- Rows: 240; primary key: none

| column | type | not null |
| --- | --- | --- |
| run_id | INTEGER | yes |
| price | REAL | yes |
| volume | REAL | yes |
| ticks | INTEGER | yes |
- Index `idx_vap_level_run`: `(run_id)`

### `vap_run`

- Rows: 108; primary key: `(id)`

| column | type | not null |
| --- | --- | --- |
| id | INTEGER | no |
| symbol_id | TEXT | yes |
| window_minutes | INTEGER | yes |
| as_of | TEXT | yes |
| computed_at | TEXT | yes |
| poc | REAL | no |
| va_low | REAL | no |
| va_high | REAL | no |
| total_volume | REAL | yes |
| high_volume_nodes | TEXT | yes |
- Index `idx_vap_run_lookup`: `(symbol_id, window_minutes, as_of)`
- Index `sqlite_autoindex_vap_run_1` (unique): `(symbol_id, window_minutes, as_of)`

