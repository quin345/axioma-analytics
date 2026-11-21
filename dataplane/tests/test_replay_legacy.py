"""replay_legacy: ephemeral consumer config, counting, batching, --until, dry-run, failure. Offline fakes."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ..tools import replay_legacy as rp
from .test_fabric_shipper import FakeWriter, legacy_env


def msg(type_, final_id, symbol="BTCUSDT", ts_recv=None):
    e = legacy_env(type_)
    e.payload["symbol"] = symbol
    e.payload["final_update_id"] = final_id
    e.key = f"{symbol}:{final_id}"
    if ts_recv:
        e.ts_recv = ts_recv
    return SimpleNamespace(data=e.to_bytes())


def test_consumer_config_is_ephemeral_and_filtered():
    c = rp.consumer_config(datetime(2026, 11, 21, 8, tzinfo=timezone.utc))
    assert not c.durable_name and not c.name
    assert c.ack_policy.value == "none" and c.deliver_policy.value == "by_start_time"
    assert c.opt_start_time.startswith("2026-11-21T08:00:00") and c.mem_storage is True
    assert c.filter_subjects == ["md.binance.book_l2.>", "md.binance.depth_update.>"]
    assert c.inactive_threshold


def test_replay_counts_per_table_symbol_hour_and_ships():
    w = FakeWriter()
    batches = [[msg("binance.depth_update", 1), msg("binance.book_l2", 1, "ETHUSDT")],
               [msg("binance.depth_update", 2), msg("binance.depth_update", 2)]]      # duplicate message
    counts, m = asyncio.run(rp.replay(batches, w, flush_msgs=2))
    hour = rp.hour_of(legacy_env("binance.book_l2").ts_exch)
    assert counts[("bn_depth_update", "BTCUSDT", hour)] == 9 and counts[("bn_book_l2", "ETHUSDT", hour)] == 1
    assert w.count("bn_depth_update") == 6 and w.count("bn_book_l2") == 1      # PK dropped the duplicate
    assert m.get("flushes") == 2 and m.get("msgs") == 4 and m.get("rows_sent") == 10
    assert w.offsets == []                                                     # ship_offset untouched
    text = rp.report(counts, m, False)
    assert "bn_depth_update BTCUSDT" in text and "bn_depth_update: 9 rows" in text


def test_dry_run_counts_without_writing():
    w = FakeWriter()
    counts, m = asyncio.run(rp.replay([[msg("binance.depth_update", 1)]], w, dry_run=True))
    assert sum(counts.values()) == 3 and w.copies == [] and m.get("rows_sent") == 0
    assert "DRY RUN" in rp.report(counts, m, True)


def test_until_stops_at_first_later_message():
    w = FakeWriter()
    base = legacy_env("binance.book_l2").ts_recv
    until = datetime.fromtimestamp((base + 1000) / 1e6, timezone.utc)
    batches = [[msg("binance.book_l2", 1, ts_recv=base), msg("binance.book_l2", 2, ts_recv=base + 5_000_000),
                msg("binance.book_l2", 3, ts_recv=base)], [msg("binance.book_l2", 4, ts_recv=base)]]
    counts, m = asyncio.run(rp.replay(batches, w, until=until))
    assert m.get("msgs") == 1 and w.count("bn_book_l2") == 1


def test_bad_and_foreign_messages_are_counted_not_fatal():
    w = FakeWriter()
    foreign = SimpleNamespace(data=legacy_env("binance.book_l2").to_bytes().replace(b"binance.book_l2", b"binance.agg_trade"))
    counts, m = asyncio.run(rp.replay([[SimpleNamespace(data=b"{nope"), foreign, msg("binance.book_l2", 1)]], w))
    assert m.get("bad_msgs") == 1 and m.get("other_type") == 1 and m.get("msgs") == 1


def test_write_failure_raises():
    w = FakeWriter()
    w.fail = [RuntimeError("boom")]
    with pytest.raises(RuntimeError, match="fabric copy failed"):
        asyncio.run(rp.replay([[msg("binance.book_l2", 1)]], w))
