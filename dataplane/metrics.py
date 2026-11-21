"""Tiny in-process metrics: monotonically increasing counters and last-value gauges."""
import threading


class Metrics:
    def __init__(self, prefix=""):
        self.prefix = prefix
        self._c = {}
        self._g = {}
        self._lock = threading.Lock()

    def inc(self, name, n=1):
        with self._lock:
            self._c[name] = self._c.get(name, 0) + n

    def set(self, name, value):
        with self._lock:
            self._g[name] = value

    def get(self, name, default=0):
        with self._lock:
            return self._c.get(name, self._g.get(name, default))

    def snapshot(self):
        with self._lock:
            out = {**self._c, **self._g}
        return {self.prefix + k: v for k, v in sorted(out.items())}
