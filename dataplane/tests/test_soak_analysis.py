import numpy as np

from ..tools.soak import DTYPE, analyze


def rec(rows):
    return np.array(rows, dtype=DTYPE)


def test_clean_run():
    a = analyze(rec([(i, 1, 100 + i, 2000 * i, 0) for i in range(1, 101)]), 100)
    assert a["missing"] == 0 and a["dup_redelivered"] == 0 and a["dup_stored_twice"] == 0
    assert a["latency_ms"]["n"] == 100 and a["latency_ms"]["p50"] == 101.0


def test_loss_redelivery_and_double_store_are_told_apart():
    rows = [(i, 1, 100 + i, 1000, 0) for i in range(1, 11) if i != 4]           # pseq 4 lost
    rows += [(5, 2, 105, 9_999_000, 0)]                                          # redelivered, same stored msg
    rows += [(6, 1, 999, 1000, 0)]                                               # pseq 6 stored twice
    a = analyze(rec(rows), 10)
    assert (a["missing"], a["dup_redelivered"], a["dup_stored_twice"]) == (1, 1, 1)
    assert a["latency_ms"]["max"] == 1.0         # redelivery latency is not counted


def test_empty():
    assert analyze(rec([]), 10)["missing"] == 10


def test_several_producers_have_independent_sequences():
    rows = [(p, 1, 1000 * s + p, 1000, s) for s in range(3) for p in range(1, 6) if (s, p) != (1, 3)]
    a = analyze(rec(rows), 5, 3)
    assert a["published"] == 15 and a["unique"] == 14 and a["missing"] == 1
