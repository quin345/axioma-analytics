from ..gaps import GapTracker


def feed(t, seq, src="s", run="r"):
    return [t.observe(src, run, p)[0] for p in seq]


def test_contiguous_has_no_gap():
    t = GapTracker()
    assert feed(t, [1, 2, 3, 4]) == ["first", "ok", "ok", "ok"]
    assert t.missing() == [] and t.missing_count() == 0 and t.received("s", "r") == 4


def test_gap_is_reported_with_range_and_counted():
    t = GapTracker()
    t.observe("s", "r", 1)
    assert t.observe("s", "r", 5) == ("gap", 2, 4)
    assert t.missing() == [("s", "r", 2, 4)] and t.missing_count() == 3


def test_late_arrival_fills_the_gap_and_splits_ranges():
    t = GapTracker()
    feed(t, [1, 6])
    assert t.observe("s", "r", 3)[0] == "late"
    assert sorted((lo, hi) for _, _, lo, hi in t.missing()) == [(2, 2), (4, 5)]
    assert feed(t, [2, 4, 5]) == ["late"] * 3
    assert t.missing() == []


def test_duplicate_and_redelivery():
    t = GapTracker()
    feed(t, [1, 2, 3])
    assert t.observe("s", "r", 2)[0] == "dup" and t.observe("s", "r", 3)[0] == "dup"
    assert t.missing_count() == 0


def test_runs_and_sources_are_independent():
    t = GapTracker()
    t.observe("a", "r1", 10)
    assert t.observe("a", "r2", 1)[0] == "first"       # producer restart: new run, no false gap
    assert t.observe("b", "r1", 1)[0] == "first"
    assert t.observe("a", "r1", 11)[0] == "ok"
    assert set(t.runs()) == {("a", "r1"), ("a", "r2"), ("b", "r1")}


def test_starting_mid_run_is_not_a_gap():
    t = GapTracker()
    assert t.observe("s", "r", 1000)[0] == "first"
    assert t.observe("s", "r", 1001)[0] == "ok"


def test_range_cap_counts_evicted_as_lost():
    t = GapTracker(max_ranges=2)
    feed(t, [1, 3, 5, 7])           # three gaps, cap 2
    assert len(t.missing()) == 2 and t.evicted == 1 and t.missing_count() == 3
