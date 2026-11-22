"""In-memory QuestDB and Fabric for the P9 tools: just the statements p9 / qdb_retention / qdb_recreate /
check_p9 issue, with QuestDB's partition semantics (DROP PARTITION WHERE compares the partition start)."""
import re
from datetime import datetime, timedelta

from .. import p9


def ts(text):
    return p9.parse_qts(text)


class Table:
    def __init__(self, name, partition="DAY", ttl=0, dedup=True, rows=(), cols=("ts", "symbol", "id")):
        self.name, self.partition, self.ttl, self.dedup, self.cols = name, partition, ttl, dedup, list(cols)
        self.rows = []
        for r in rows:
            self.add(r)

    def add(self, row):
        if self.dedup and row in self.rows:
            return
        self.rows.append(row)

    def show_create(self):
        body = ",\n\t".join(f"{c} {'TIMESTAMP' if c == 'ts' else 'SYMBOL' if c == 'symbol' else 'LONG'}"
                            for c in self.cols)
        ttl = f" TTL {self.ttl} HOURS" if self.ttl else ""
        keys = "\nDEDUP UPSERT KEYS(ts,symbol,id)" if self.dedup else ""
        return f"CREATE TABLE '{self.name}' ( \n\t{body}\n) timestamp(ts) PARTITION BY {self.partition}{ttl}{keys};"


class FakeQdb:
    def __init__(self, tables, dry_run=False, fail_on=None):
        self.t = dict((x.name, x) for x in tables)
        self.dry_run, self.executed, self.reads, self.fail_on = dry_run, [], [], fail_on

    # -- reads -----------------------------------------------------------------------------------------------
    def q(self, sql):
        self.reads.append(sql)
        s = " ".join(sql.split())
        m = re.search(r"FROM tables\(\) WHERE table_name = '(\w+)'", s)
        if m:
            x = self.t.get(m.group(1))
            if not x:
                return []
            if s.startswith("SELECT table_name, partitionBy"):
                return [[x.name, x.partition, x.ttl, "HOUR", True, x.dedup, "ts"]]
            return [[x.name]]
        if s == "SELECT table_name FROM tables()":
            return [[n] for n in self.t]
        m = re.search(r"FROM table_partitions\('(\w+)'\)", s)
        if m:
            x = self.t[m.group(1)]
            parts = dict()
            for r in x.rows:
                parts.setdefault(p9.floor_unit(r[0], x.partition), []).append(r[0])
            return [[x.partition, p9.iso(k), p9.iso(min(v)), p9.iso(max(v)), len(v)] for k, v in sorted(parts.items())]
        m = re.search(r"FROM wal_tables\(\) WHERE name = '(\w+)'", s)
        if m:
            return [[False, 5, 5, ""]] if m.group(1) in self.t else []
        m = re.match(r"SELECT ts, count\(\) FROM (\w+) WHERE ts >= '([^']+)' AND ts < '([^']+)' SAMPLE BY (\w+)", s)
        if m:
            x, a, b, by = self.t[m.group(1)], ts(m.group(2)), ts(m.group(3)), m.group(4)
            unit = dict(zip(("1h", "1d", "1m"), ("HOUR", "DAY", "MINUTE")))[by]
            out = dict()
            for r in x.rows:
                if a <= r[0] < b:
                    k = r[0].replace(second=0, microsecond=0) if unit == "MINUTE" else p9.floor_unit(r[0], unit)
                    out[k] = out.get(k, 0) + 1
            return [[p9.iso(k), n] for k, n in sorted(out.items())]
        m = re.match(r"SELECT count\(\), min\(ts\), max\(ts\) FROM (\w+)$", s)
        if m:
            r = [row[0] for row in self.t[m.group(1)].rows]
            return [[len(r), r and p9.iso(min(r)), r and p9.iso(max(r))]]
        m = re.match(r"SELECT min\(ts\) FROM (\w+) WHERE symbol = '(\w+)'", s)
        if m:
            r = [row[0] for row in self.t[m.group(1)].rows if row[1] == m.group(2)]
            return [[p9.iso(min(r)) if r else None]]
        m = re.match(r"SHOW CREATE TABLE (\w+)", s)
        if m:
            return [[self.t[m.group(1)].show_create()]]
        m = re.match(r"SHOW COLUMNS FROM (\w+)", s)
        if m:
            return [[c, "X"] for c in self.t[m.group(1)].cols]
        raise AssertionError("unexpected read: " + s)

    # -- writes ----------------------------------------------------------------------------------------------
    def ddl(self, sql):
        if self.dry_run:
            raise p9.DryRun(sql)
        self.executed.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("injected failure")
        s = " ".join(sql.split())
        m = re.match(r"ALTER TABLE (\w+) SET TTL (\d+) HOURS$", s)
        if m:
            self.t[m.group(1)].ttl = int(m.group(2))
            return
        m = re.match(r"ALTER TABLE (\w+) DROP PARTITION WHERE ts < '([^']+)'", s)
        if m:
            x, cut = self.t[m.group(1)], ts(m.group(2))
            x.rows = [r for r in x.rows if p9.floor_unit(r[0], x.partition) >= cut]
            return
        m = re.match(r"DROP TABLE (\w+)", s)
        if m:
            del self.t[m.group(1)]
            return
        m = re.match(r"CREATE TABLE '(\w+)' \(.*\) timestamp\(ts\) PARTITION BY (\w+)(?: TTL (\d+) HOURS)? WAL(.*)$", s)
        if m:
            name, part, ttl, rest = m.groups()
            assert name not in self.t
            src = next(iter(self.t.values()))
            cols = [c.split()[0] for c in re.search(r"\((.*)\) timestamp", s).group(1).split(",")]
            self.t[name] = Table(name, part, int(ttl or 0), "DEDUP" in rest, cols=cols)
            return
        m = re.match(r"INSERT INTO (\w+) \(.*\) SELECT .* FROM (\w+) WHERE ts >= '([^']+)' AND ts < '([^']+)'", s)
        if m:
            dst, src, a, b = self.t[m.group(1)], self.t[m.group(2)], ts(m.group(3)), ts(m.group(4))
            for r in src.rows:
                if a <= r[0] < b:
                    dst.add(r)
            return
        m = re.match(r"RENAME TABLE '(\w+)' TO '(\w+)'", s)
        if m:
            a, b = m.groups()
            assert b not in self.t
            x = self.t.pop(a)
            x.name = b
            self.t[b] = x
            return
        raise AssertionError("unexpected ddl: " + s)


class FakeFabric:
    def __init__(self, tables, fail=False):
        self.tables, self.fail, self.queries = tables, fail, []

    def query(self, sql):
        self.queries.append(sql)
        if self.fail:
            raise RuntimeError("fabric down")
        m = re.search(r"DATEADD\((\w+),.*FROM (\w+\.\w+) WHERE ts >= CAST\('([^']+)'.*ts < CAST\('([^']+)'", sql)
        unit, table, a, b = m.group(1), m.group(2), ts(m.group(3)), ts(m.group(4))
        out = dict()
        for t in self.tables.get(table, []):
            if a <= t < b:
                k = p9.floor_unit(t, unit.upper())
                out[k] = out.get(k, 0) + 1
        return sorted(out.items())


class Lazy:
    def __init__(self, fab):
        self.fab, self.error = fab, None if fab is not None else "no connection"

    def get(self):
        return self.fab


def hourly_rows(start, hours, per_hour=3, symbol="X"):
    out = []
    for h in range(hours):
        for i in range(per_hour):
            out.append((start + timedelta(hours=h, minutes=10 * i), symbol, h * 100 + i))
    return out


NOW = datetime(2026, 11, 25, 12, 30)
