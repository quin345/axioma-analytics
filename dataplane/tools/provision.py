"""`python -m dataplane provision`: idempotent stream + consumer provisioning."""
from ..streams import provision
from .common import connect


async def run(url):
    nc, js = await connect(url, "dataplane-provision")
    try:
        results = await provision(js)
    finally:
        await nc.close()
    for kind, name, action, d in results:
        extra = "" if not d else "  " + ", ".join(f"{k}: {a} -> {b}" for k, (a, b) in d.items())
        print(f"{kind:<9} {name:<28} {action}{extra}")
    return 0
