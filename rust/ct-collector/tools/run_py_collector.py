"""Run the unchanged PYTHON collector (ctrader_collector/collector/main.py) against a local fake cTrader
server: only the endpoint is redirected (EndPoints host/port from FAKE_CTRADER=host:port, and the Twisted
"ssl:" client endpoint becomes "tcp:"). Used by tools/e2e_bus.py. Never point it at a real broker.
"""
import os
import sys

sys.dont_write_bytecode = True
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ctrader_collector", "collector"))

from ctrader_open_api import client as C  # noqa: E402
from ctrader_open_api.endpoints import EndPoints  # noqa: E402

host, port = os.environ["FAKE_CTRADER"].rsplit(":", 1)
EndPoints.PROTOBUF_DEMO_HOST = EndPoints.PROTOBUF_LIVE_HOST = host
EndPoints.PROTOBUF_PORT = int(port)
_orig = C.clientFromString
C.clientFromString = lambda reactor, desc: _orig(reactor, desc.replace("ssl:", "tcp:", 1))

import main  # noqa: E402

sys.exit(main.main())
