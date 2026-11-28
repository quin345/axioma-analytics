import datetime as dt
import hashlib
import io
import zipfile
from decimal import Decimal

import pytest

from tools.bn_metrics_backfill import cli, core

HEADER = ("create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
          "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio")
CSV = (HEADER + "\n"
       "2025-12-11 08:05:00,XAUUSDT,41.3740000000000000,175012.0200000000000000,1.75000000,1.47153800,2.13181818,1.19048000\n"
       "2025-12-11 08:10:00,XAUUSDT,54.2500000000000000,,1.55421687,1.10328500,1.72483221,1.13171500\n")
BT = core.METRICS


def make_zip(path, text=CSV):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("XAUUSDT-metrics-2025-12-11.csv", text)
    return path


def test_parse_csv():
    rows = core.parse_csv(BT, CSV)
    assert len(rows) == 2
    r = rows[0]
    assert r["create_time"] == dt.datetime(2025, 12, 11, 8, 5)
    assert r["symbol"] == "XAUUSDT"
    assert r["sum_open_interest"] == Decimal("41.3740000000000000")
    assert r["sum_taker_long_short_vol_ratio"] == Decimal("1.19048000")
    assert rows[1]["sum_open_interest_value"] is None


def test_parse_csv_rejects_bad_header_and_row():
    with pytest.raises(ValueError):
        core.parse_csv(BT, CSV.replace("symbol,sum_open", "sym,sum_open", 1))
    with pytest.raises(ValueError):
        core.parse_csv(BT, HEADER + "\n2025-12-11 08:05:00,XAUUSDT,1\n")


def test_checksum_ok_and_mismatch(tmp_path):
    zp = make_zip(tmp_path / "a.zip")
    good = hashlib.sha256(zp.read_bytes()).hexdigest()
    core.verify_zip(zp, f"{good}  a.zip\n")
    with pytest.raises(core.ChecksumMismatch):
        core.verify_zip(zp, "0" * 64 + "  a.zip\n")
    with pytest.raises(ValueError):
        core.verify_zip(zp, "garbage")


def test_download_refuses_mismatch_and_drops_file(tmp_path):
    src = make_zip(tmp_path / "src.zip").read_bytes()
    day = dt.date(2025, 12, 11)

    def fetcher_for(checksum):
        def f(url):
            return checksum.encode() if url.endswith(".CHECKSUM") else src
        return f
    scratch = tmp_path / "scratch"
    with pytest.raises(core.ChecksumMismatch):
        core.download_verified(BT, "XAUUSDT", day, scratch, fetcher=fetcher_for("f" * 64))
    assert not list(scratch.rglob("*.zip"))
    zp = core.download_verified(BT, "XAUUSDT", day, scratch, fetcher=fetcher_for(hashlib.sha256(src).hexdigest()))
    assert zp.exists() and len(core.parse_csv(BT, core.read_zip_csv(zp))) == 2


def test_list_days_paginates():
    ns = 'xmlns="http://s3.amazonaws.com/doc/2006-03-01/"'
    k = "data/futures/um/daily/metrics/XAUUSDT/XAUUSDT-metrics-%s.zip"
    pages = [
        f"<ListBucketResult {ns}><IsTruncated>true</IsTruncated><Contents><Key>{k % '2025-12-11'}</Key></Contents>"
        f"<Contents><Key>{k % '2025-12-11'}.CHECKSUM</Key></Contents></ListBucketResult>",
        f"<ListBucketResult {ns}><IsTruncated>false</IsTruncated><Contents><Key>{k % '2025-12-12'}</Key></Contents>"
        "</ListBucketResult>",
    ]
    urls = []

    def fetcher(url):
        urls.append(url)
        return pages[len(urls) - 1].encode()
    assert core.list_days(BT, "XAUUSDT", fetcher) == [dt.date(2025, 12, 11), dt.date(2025, 12, 12)]
    assert "marker=" in urls[1] and "CHECKSUM" in urls[1]


def test_dry_run_plan(tmp_path):
    days = [dt.date(2025, 12, d) for d in (10, 11, 12, 13)]
    lister = lambda bt, s: days if s == "XAUUSDT" else []          # noqa: E731
    zips = {}

    def downloader(bt, s, d, scratch):
        if d == dt.date(2025, 12, 12):
            raise core.ChecksumMismatch("bad")
        return zips.setdefault(d, make_zip(tmp_path / f"{d}.zip"))
    logs = []
    p = core.plan_symbol(BT, "XAUUSDT", dt.date(2025, 12, 11), dt.date(2025, 12, 13), scratch=tmp_path,
                         lister=lister, downloader=downloader, log=logs.append)
    assert (p.available_from, p.first, p.last) == (days[0], days[1], days[3])
    assert (p.files, p.ok, p.rows) == (3, 2, 4)
    assert [d for d, _ in p.bad] == [dt.date(2025, 12, 12)]
    assert core.plan_symbol(BT, "POLUSDT", days[0], days[-1], scratch=tmp_path, lister=lister).missing_listing


def test_dry_run_cli_writes_nothing(tmp_path, monkeypatch):
    zp = make_zip(tmp_path / "z.zip")
    monkeypatch.setattr(core, "list_days", lambda bt, s: [dt.date(2025, 12, 11)] if s == "XAUUSDT" else [])
    monkeypatch.setattr(core, "download_verified", lambda bt, s, d, sc: zp)
    import tools.fabric_sink.config as fc
    monkeypatch.setattr(fc, "load_config", lambda *a: pytest.fail("dry run must not touch Fabric"))
    out = []
    rc = cli.main(["--symbols", "XAUUSDT,POLUSDT", "--from", "2025-12-01", "--to", "2025-12-31", "--dry-run",
                   "--scratch", str(tmp_path)], out=out.append)
    assert rc == 0
    text = "\n".join(out)
    assert "XAUUSDT: available from 2025-12-11; in range 2025-12-11..2025-12-11; files 1; rows 2; checksum ok 1/1" in text
    assert "POLUSDT: no metrics files" in text and "nothing written" in text


def test_ddl_is_idempotent_pk_ignore_dup_key():
    sql = core.ddl(BT)
    assert sql.startswith("IF OBJECT_ID(N'market.bn_metrics_5m', N'U') IS NULL")
    assert ("CONSTRAINT [pk_bn_metrics_5m] PRIMARY KEY CLUSTERED ([symbol], [create_time]) "
            "WITH (IGNORE_DUP_KEY = ON)") in sql
    assert "DATA_COMPRESSION = PAGE" in sql and "COLUMNSTORE" not in sql.upper()
    assert "[create_time] datetime2(6) NOT NULL" in sql and "[loaded_at] datetime2(6) NOT NULL" in sql
    assert "[sum_open_interest] decimal(38,16) NULL" in sql
    assert "[sum_taker_long_short_vol_ratio] decimal(38,8) NULL" in sql
    assert core.columns(BT) == ["symbol", "create_time", "sum_open_interest", "sum_open_interest_value",
                                "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                                "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "loaded_at"]


class FakeFab:
    def __init__(self):
        self.pk, self.copies = set(), []

    def scalar(self, sql, params=None):
        return len(self.pk)

    def cursor(self):
        fab = self

        class Cur:
            def bulkcopy_arrow(self, table, tb, **kw):
                assert table == "market.bn_metrics_5m" and kw["column_mappings"] == core.columns(BT)
                fab.copies.append(tb)
                for r in tb.to_pylist():                      # model of PK + IGNORE_DUP_KEY
                    fab.pk.add((r["symbol"], r["create_time"]))

            def close(self):
                pass
        return Cur()


def test_load_is_idempotent_and_refuses_bad_checksum(tmp_path):
    zp = make_zip(tmp_path / "z.zip")
    fab = FakeFab()
    d1, d2 = dt.date(2025, 12, 11), dt.date(2025, 12, 12)

    def downloader(bt, s, d, scratch):
        if d == d2:
            raise core.ChecksumMismatch("bad")
        return zp
    r = core.load_symbol(BT, "XAUUSDT", [d1, d2], fab, scratch=tmp_path, downloader=downloader, log=lambda m: None)
    assert (r["sent"], r["inserted"], r["duplicate"]) == (2, 2, 0) and len(r["bad"]) == 1
    assert len(fab.copies) == 1                                    # the refused day was never sent
    tb = fab.copies[0]
    assert str(tb.schema.field("sum_open_interest").type) == "decimal128(38, 16)"
    r2 = core.load_symbol(BT, "XAUUSDT", [d1], fab, scratch=tmp_path, downloader=downloader, log=lambda m: None)
    assert (r2["inserted"], r2["duplicate"]) == (0, 2)
