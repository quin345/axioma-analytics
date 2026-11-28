"""QuestDB ILP line formatting. Byte-identical to binance_collector.sink.format_row
(tests/test_rows.py asserts this), so rows from the bus equal the rows written today."""
import math
from collections import namedtuple

# A Row is (table, symbols, columns, at_us); at_us is the designated timestamp in microseconds.
Row = namedtuple("Row", "table symbols columns at_us")

# Integer columns written as ILP timestamps ("<micros>t") rather than longs.
TS_COLUMNS = frozenset({"event_ts", "recv_ts", "next_funding_ts", "ts_recv", "start_ts", "end_ts"})

_KEY_ESC = str.maketrans({" ": "\\ ", ",": "\\,", "=": "\\=", "\n": "\\n", "\r": "\\r", "\\": "\\\\"})
_STR_ESC = str.maketrans({'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r"})


def _field(name, v):
    if v is None:
        return None
    k = name.translate(_KEY_ESC)
    if isinstance(v, bool):
        return f"{k}={'t' if v else 'f'}"
    if isinstance(v, int):
        return f"{k}={v}t" if name in TS_COLUMNS else f"{k}={v}i"
    if isinstance(v, float):
        return f"{k}={v!r}" if math.isfinite(v) else None
    return f'{k}="{str(v).translate(_STR_ESC)}"'


def format_row(row):
    """Row -> one ILP line (precision=u, so the trailing timestamp is microseconds)."""
    head = row.table.translate(_KEY_ESC)
    for k, v in row.symbols.items():
        if v is not None:
            head += f",{k.translate(_KEY_ESC)}={str(v).translate(_KEY_ESC)}"
    fields = [f for f in (_field(k, v) for k, v in row.columns.items()) if f is not None]
    return f"{head} {','.join(fields)} {row.at_us}"


def format_rows(rows):
    return "".join(format_row(r) + "\n" for r in rows)
