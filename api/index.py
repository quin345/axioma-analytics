"""Vercel entry point: the Flask app in webapp/app.py as one Python serverless function.

vercel.json serves the landing page (landing/dist) from Vercel's CDN and rewrites every other path
(/login, /terminal/..., /api/..., /research/..., /analytics/...) to this function, so the pilot login
wall in webapp/app.py still gates the terminal and the API exactly as it does on the VM.

What differs from the VM (gunicorn + nginx, see gunicorn.conf.py and deploy/axioma.service):

- No .env file: every setting comes from the Vercel project's environment variables (README,
  "Deploying to Vercel").
- The only writable path is /tmp, and it does not outlive the instance. The SQLite record store
  (catalogue names, volume-at-price records) therefore lives at /tmp/axioma.db by default and is
  rebuilt on each cold start; the hand-maintained names in webapp/symbols_manual.csv are loaded
  into it so instruments keep their names.
- No QuestDB next to the app: WEBAPP_RAW_SOURCE defaults to "platform", which reads QuestDB when
  QUESTDB_URL reaches one and Fabric SQL (market.*) otherwise. Kusto is never queried.

Defaults below only fill in what the Vercel project does not set.
"""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEBAPP_DIR = os.path.join(REPO_ROOT, "webapp")

os.environ.setdefault("WEBAPP_RAW_SOURCE", "platform")
os.environ.setdefault("DB_PATH", "/tmp/axioma.db")
os.environ.setdefault("TERMINAL_DIST", os.path.join(REPO_ROOT, "terminal", "dist"))
os.environ.setdefault("LANDING_DIST", os.path.join(REPO_ROOT, "landing", "dist"))
# research/site and ctrader_autotrade/reports are not in the repository (they were built on the VM),
# so /research/ shows its "no report published" page and /analytics/ an empty list.

# webapp/app.py imports its siblings (analytics, db, ...) as top-level modules, and depth_source /
# binance_source import tools.fabric_sink from the repo root.
for path in (WEBAPP_DIR, REPO_ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from app import app  # noqa: E402  (webapp/app.py, after the sys.path setup)


def _seed_symbol_names():
    """Load webapp/symbols_manual.csv into a fresh /tmp record store (once per cold start)."""
    import db
    import load_symbols

    try:
        conn = db.connect(os.environ["DB_PATH"])
        try:
            if not db.load_symbol_manual(conn):
                db.upsert_symbol_manual(conn, load_symbols.read_rows(load_symbols.DEFAULT_CSV))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - names are a nicety; never keep the site from starting
        app.logger.warning("could not seed symbol names from symbols_manual.csv", exc_info=True)


_seed_symbol_names()
