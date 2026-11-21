"""`python -m dataplane status`: streams, consumers, pending, bytes."""
import json
import time
from datetime import datetime, timezone

from ..consumer import ack_floor_age
from .common import NATS_DIR, connect, dir_bytes, human


def _age(ts):
    if ts is None:
        return None
    if isinstance(ts, datetime):
        ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        return round((datetime.now(timezone.utc) - ts).total_seconds())
    return round(time.time() - ts)


async def collect(js):
    out = []
    for si in await js.streams_info():
        st = si.state
        cfg = si.config
        s = {"stream": cfg.name, "subjects": cfg.subjects, "msgs": st.messages, "bytes": st.bytes,
             "max_bytes": cfg.max_bytes, "first_seq": st.first_seq, "last_seq": st.last_seq,
             "oldest_age_s": _age(st.first_ts) if st.messages and getattr(st, "first_ts", None) else None, "consumers": []}
        for ci in await js.consumers_info(cfg.name):
            s["consumers"].append({
                "name": ci.name, "pending": ci.num_pending, "ack_pending": ci.num_ack_pending,
                "redelivered": ci.num_redelivered, "waiting": ci.num_waiting,
                "ack_floor_age_s": ack_floor_age(ci), "delivered_seq": ci.delivered.stream_seq,
                "ack_floor_seq": ci.ack_floor.stream_seq})
        out.append(s)
    return out


async def run(url, as_json=False):
    nc, js = await connect(url, "dataplane-status")
    try:
        data = await collect(js)
        disk = dir_bytes(NATS_DIR)
    finally:
        await nc.close()
    if as_json:
        print(json.dumps({"streams": data, "disk_bytes": disk}, indent=2, default=str))
        return 0
    print(f"{'stream':<12}{'msgs':>12}{'bytes':>12}{'cap':>10}{'oldest(s)':>11}  subjects")
    for s in data:
        cap = f"{100 * s['bytes'] / s['max_bytes']:.1f}%" if s["max_bytes"] and s["max_bytes"] > 0 else "-"
        print(f"{s['stream']:<12}{s['msgs']:>12,}{human(s['bytes']):>12}{cap:>10}"
              f"{str(s['oldest_age_s']):>11}  {','.join(s['subjects'])}")
        for c in s["consumers"]:
            print(f"    {c['name']:<16} pending={c['pending']:,} ack_pending={c['ack_pending']:,} "
                  f"redelivered={c['redelivered']:,} ack_floor_age={c['ack_floor_age_s']}s")
    print(f"disk {NATS_DIR}: {human(disk)}")
    return 0
