"""Test doubles: a QuestDB that answers the planner's queries from a dict, a Fabric recorder."""
from __future__ import annotations

import io
import re


class FakeQuest:
    def __init__(self, columns=None, counts=None, csv=None):
        self._columns = columns or []
        self.counts = counts or {}           # {'day': [(iso, n)], 'hour': [...], 'month': [...]}
        self.csv = csv
        self.queries = []

    def columns(self, table):
        return self._columns

    def scalar(self, sql):
        return 1000

    def rows(self, sql):
        self.queries.append(sql)
        m = re.search(r"date_trunc\('(\w+)', ts\)", sql)
        if m:
            lo = re.search(r"ts >= '([^']+)'", sql).group(1)
            hi = re.search(r"ts < '([^']+)'", sql).group(1)
            return [(p, n) for p, n in self.counts[m.group(1)] if lo <= p < hi]
        if sql.startswith("select distinct"):
            return [("a",), ("bb",)]
        raise AssertionError(sql)

    def export_batches(self, sql, schema):
        import pyarrow.csv as pacsv
        conv = pacsv.ConvertOptions(column_types={f.name: f.type for f in schema}, null_values=[""],
                                    strings_can_be_null=True, true_values=["true"], false_values=["false"])
        yield from pacsv.open_csv(io.BytesIO(self.csv.encode()), convert_options=conv)


class FakeCursor:
    def __init__(self, fab):
        self.fab = fab

    def bulkcopy_arrow(self, table, tb, **kw):
        if self.fab.fail_bulk:
            self.fab.fail_bulk -= 1
            raise RuntimeError("Communication link failure")
        self.fab.events.append(("bulk", table, tb.num_rows, kw.get("column_mappings")))
        self.fab.rows += tb.num_rows

    def close(self):
        pass


class FakeFab:
    """Records statements. `rows` models the target table's row count for the slice."""

    def __init__(self, fail_bulk=0, extra_rows=0):
        self.events, self.rows, self.fail_bulk, self.extra_rows = [], 0, fail_bulk, extra_rows
        self.reconnects = 0
        self.log_rows = []

    def connect(self):
        self.reconnects += 1

    def cursor(self):
        return FakeCursor(self)

    def execute(self, sql, params=None):
        if sql.startswith("DELETE FROM [") or sql.startswith("DELETE FROM"):
            self.rows = 0
        self.events.append(("sql", sql.split()[0] + " " + sql.split()[1]))
        self.log_rows.append((sql, params))

    def query(self, sql, params=None):
        if sql.lstrip().startswith("INSERT INTO meta.load_log"):
            self.events.append(("log_start",))
            return [(7,)]
        raise AssertionError(sql)

    def scalar(self, sql, params=None):
        assert sql.startswith("SELECT COUNT_BIG(*)")
        return self.rows + self.extra_rows
