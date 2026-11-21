"""PullClient against a fake nats connection."""
import asyncio
from types import SimpleNamespace

import orjson
import pytest

from ..pull import PullClient


class FakeNC:
    def __init__(self):
        self.is_connected = True
        self.stats = {"reconnects": 0}
        self.requests = []
        self.cb = None

    def new_inbox(self):
        return "_INBOX.x"

    async def subscribe(self, subject, cb=None):
        self.cb = cb
        return SimpleNamespace(unsubscribe=lambda: asyncio.sleep(0))

    async def publish(self, subject, payload=b"", reply=""):
        self.requests.append((subject, orjson.loads(payload), reply))

    async def deliver(self, n, status=None):
        for i in range(n):
            await self.cb(SimpleNamespace(headers=None, data=b"x", reply=f"$JS.ACK.S.d.1.{i}.{i}.0.0"))
        if status:
            await self.cb(SimpleNamespace(headers={"Status": status}, data=b"", reply=""))


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 5))


def test_fetch_returns_what_is_queued_and_pipelines_the_next_request():
    async def go():
        nc = FakeNC()
        pc = await PullClient(nc, "MD", "qdb", expires=5).start()
        t = asyncio.create_task(pc.fetch(100, 1.0))
        await asyncio.sleep(0.01)
        assert nc.requests[0][0] == "$JS.API.CONSUMER.MSG.NEXT.MD.qdb"
        assert nc.requests[0][1]["batch"] == 100 and nc.requests[0][1]["expires"] == 5_000_000_000
        await nc.deliver(7)                                     # fewer than the batch: no waiting
        got = await t
        assert len(got) == 7
        assert pc.outstanding == 93 and len(nc.requests) == 1    # the request is still standing
    run(go())


def test_new_request_after_a_status_message_ends_the_old_one():
    async def go():
        nc = FakeNC()
        pc = await PullClient(nc, "MD", "qdb").start()
        t = asyncio.create_task(pc.fetch(10, 1.0))
        await asyncio.sleep(0.01)
        await nc.deliver(3, status="408")
        await t
        assert pc.outstanding == 10 and len(nc.requests) == 2   # re-requested straight away
        assert pc.statuses == {"408": 1}
    run(go())


def test_timeout_when_nothing_arrives():
    async def go():
        pc = await PullClient(FakeNC(), "MD", "qdb").start()
        with pytest.raises(asyncio.TimeoutError):
            await pc.fetch(10, 0.05)
    run(go())


def test_request_is_resent_after_reconnect():
    async def go():
        nc = FakeNC()
        pc = await PullClient(nc, "MD", "qdb", expires=60).start()
        with pytest.raises(asyncio.TimeoutError):
            await pc.fetch(10, 0.05)
        assert len(nc.requests) == 1
        nc.stats["reconnects"] = 1                              # server restarted: its pull requests are gone
        with pytest.raises(asyncio.TimeoutError):
            await pc.fetch(10, 0.05)
        assert len(nc.requests) == 2
    run(go())
