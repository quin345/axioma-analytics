"""Shared helpers for the CLI tools."""
import json
import os
import urllib.request

import nats

DEFAULT_URL = "nats://127.0.0.1:4222"
MONITOR_URL = "http://127.0.0.1:8222"
NATS_DIR = "/var/lib/nats"


async def connect(url=DEFAULT_URL, name="dataplane-tool"):
    nc = await nats.connect(url, name=name, connect_timeout=3, max_reconnect_attempts=-1,
                            reconnect_time_wait=0.5)
    return nc, nc.jetstream()


def monitor(path, base=MONITOR_URL, timeout=3):
    with urllib.request.urlopen(f"{base}{path}", timeout=timeout) as r:
        return json.load(r)


def dir_bytes(path):
    """Disk used by a directory tree (allocated blocks), 0 if unreadable."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_blocks * 512
            except OSError:
                pass
    return total


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
