"""Checkpoint of completed (broker, side, day) units, one JSON line each (append-only)."""
import json
import os


class Checkpoint:
    def __init__(self, path):
        self.path = path
        self.done = {}
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if line:
                        r = json.loads(line)
                        self.done[(r["broker"], r["side"], r["day"])] = r.get("rows", 0)

    def is_done(self, broker, side, day):
        return (broker, side, day) in self.done

    def mark(self, broker, side, day, rows):
        self.done[(broker, side, day)] = rows
        with open(self.path, "a") as f:
            f.write(json.dumps({"broker": broker, "side": side, "day": day, "rows": rows}) + "\n")
            f.flush()
            os.fsync(f.fileno())
