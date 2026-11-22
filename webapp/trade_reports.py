"""Daily executed-trades reports of the autotraders, read-only (served at /analytics/ and /api/analytics).

`autotrade trades-report` (ctrader_autotrade/autotrade/daily.py) writes `<reports>/<instance>/YYYY-MM-DD.json`,
`index.json` and `latest.json`; this module only lists and reads them. Not to be confused with analytics.py
(the market-data statistics).

Safety: the instance must be the name of a directory that exists directly under the reports dir AND match
INSTANCE_RE; the day must match DAY_RE and be a real calendar date. A path is only ever built from those two
validated values, then resolved and required to stay inside the reports dir (symlinks included). Nothing here
writes, and file sizes are capped.
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from datetime import date

INSTANCE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_BYTES = 4 * 1024 * 1024
# The bots' configs (ctrader_autotrade/config*.toml): the fallback for the symbols of an index.json written
# before the report carried them. Read-only.
BOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ctrader_autotrade")
DEFAULT_INSTANCE = "ax5m"        # a config without [instance].name is the default instance


class NotFound(Exception):
    """No such instance / day (or an invalid name): the route answers 404."""


def valid_day(day):
    if not isinstance(day, str) or not DAY_RE.fullmatch(day):
        return False
    try:
        date.fromisoformat(day)
    except ValueError:
        return False
    return True


def list_instances(base):
    """Sorted names of the instance directories present under `base` (none when it is missing)."""
    try:
        names = os.listdir(base)
    except OSError:
        return []
    return sorted(n for n in names if INSTANCE_RE.fullmatch(n) and os.path.isdir(os.path.join(base, n)))


def _inside(base, path):
    base_real, real = os.path.realpath(base), os.path.realpath(path)
    return real == base_real or real.startswith(base_real + os.sep)


def _read_json(base, instance, filename):
    """JSON of <base>/<instance>/<filename>; `instance` must be a present directory, `filename` one of ours."""
    if not isinstance(instance, str) or not INSTANCE_RE.fullmatch(instance) or instance not in list_instances(base):
        raise NotFound("instance")
    path = os.path.join(base, instance, filename)
    if not _inside(base, path) or not os.path.isfile(path):
        raise NotFound("report")
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise NotFound("report")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        raise NotFound("report") from None


def instance_index(base, instance):
    return _read_json(base, instance, "index.json")


def day_report(base, instance, day):
    if not valid_day(day):
        raise NotFound("day")
    return _read_json(base, instance, f"{day}.json")


def config_symbols(instance, bot_dir=None):
    """Symbols of the bot config of `instance` (config*.toml in the bot dir), or None; never raises."""
    bot_dir = BOT_DIR if bot_dir is None else bot_dir
    try:
        names = sorted(n for n in os.listdir(bot_dir) if n.startswith("config") and n.endswith(".toml"))
    except OSError:
        return None
    for n in names:
        try:
            path = os.path.join(bot_dir, n)
            if os.path.getsize(path) > MAX_BYTES:
                continue
            with open(path, "rb") as fh:
                cfg = tomllib.load(fh)
            inst = cfg.get("instance")
            name = inst.get("name", DEFAULT_INSTANCE) if isinstance(inst, dict) else DEFAULT_INSTANCE
            syms = cfg.get("symbols")
            if name == instance and isinstance(syms, list) and all(isinstance(x, str) for x in syms):
                return list(syms)
        except (OSError, ValueError, AttributeError):
            continue
    return None


def overview(base, bot_dir=None):
    """{"instances": [{name, index | None, symbols, symbols_source, error?}]}: every instance directory with its
    index.json. `symbols` come from the index when it has them ("report"), else from the bot config ("config")."""
    out = []
    for name in list_instances(base):
        try:
            item = {"name": name, "index": instance_index(base, name)}
        except NotFound:
            item = {"name": name, "index": None, "error": "no index.json yet"}
        idx = item["index"]
        syms = idx.get("symbols") if isinstance(idx, dict) else None
        if isinstance(syms, list):
            item["symbols"], item["symbols_source"] = syms, "report"
        else:
            cs = config_symbols(name, bot_dir)
            item["symbols"], item["symbols_source"] = (cs, "config") if cs is not None else (None, None)
        out.append(item)
    return {"instances": out}
