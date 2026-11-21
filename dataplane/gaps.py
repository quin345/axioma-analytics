"""Gap detection by (src, run, pseq).

A producer numbers its messages 0,1,2,... within one run. The consumer sees them in stream
order, which is publish order except after retries, so a jump is first recorded as a gap and
only counted as lost if it never fills in. Re-deliveries (at-least-once) show up as dups.
"""
from bisect import bisect_right


class GapTracker:
    def __init__(self, max_ranges=10_000):
        self._s = {}            # (src, run) -> [next_expected, [[lo, hi], ...] missing, received]
        self.max_ranges = max_ranges
        self.evicted = 0        # missing ranges forgotten because of max_ranges (counted as lost)

    def observe(self, src, run, pseq):
        """-> (status, lo, hi). status: first | ok | gap | late | dup. For gap, lo..hi (inclusive)
        is the newly missing range; for the others lo = hi = pseq."""
        st = self._s.get((src, run))
        if st is None:
            self._s[(src, run)] = [pseq + 1, [], 1]
            return ("first", pseq, pseq)
        nxt, missing, _ = st
        if pseq == nxt:
            st[0] = nxt + 1
            st[2] += 1
            return ("ok", pseq, pseq)
        if pseq > nxt:
            missing.append([nxt, pseq - 1])
            if len(missing) > self.max_ranges:
                del missing[0]
                self.evicted += 1
            st[0] = pseq + 1
            st[2] += 1
            return ("gap", nxt, pseq - 1)
        i = bisect_right(missing, [pseq, float("inf")]) - 1
        if i >= 0 and missing[i][0] <= pseq <= missing[i][1]:
            lo, hi = missing.pop(i)
            if lo < pseq:
                missing.insert(i, [lo, pseq - 1])
                i += 1
            if pseq < hi:
                missing.insert(i, [pseq + 1, hi])
            st[2] += 1
            return ("late", pseq, pseq)
        return ("dup", pseq, pseq)

    def missing(self, src=None, run=None):
        """Messages still missing: list of (src, run, lo, hi)."""
        return [(s, r, lo, hi) for (s, r), st in self._s.items()
                if (src is None or s == src) and (run is None or r == run)
                for lo, hi in st[1]]

    def missing_count(self):
        return sum(hi - lo + 1 for st in self._s.values() for lo, hi in st[1]) + self.evicted

    def received(self, src, run):
        st = self._s.get((src, run))
        return st[2] if st else 0

    def runs(self):
        return list(self._s)
