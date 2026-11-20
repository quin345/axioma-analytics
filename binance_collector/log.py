"""Structured (one JSON object per line) logging to stdout, for journald."""
import json
import sys
import time


def log(level, msg, **kv):
    rec = {"t": round(time.time(), 3), "level": level, "msg": msg}
    rec.update(kv)
    sys.stdout.write(json.dumps(rec, default=str) + "\n")
    sys.stdout.flush()


def info(msg, **kv):
    log("info", msg, **kv)


def warn(msg, **kv):
    log("warn", msg, **kv)


def error(msg, **kv):
    log("error", msg, **kv)
