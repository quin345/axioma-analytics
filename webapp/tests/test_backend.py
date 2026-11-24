"""Run from the webapp folder:  python -m tests.test_backend"""
import contextlib
import dataclasses
import math
import os
import pathlib
import sys
import tempfile
import types
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Stub the Azure SDK so the module imports without a real login.
azure = types.ModuleType("azure")
identity = types.ModuleType("azure.identity")
kusto = types.ModuleType("azure.kusto")
kusto_data = types.ModuleType("azure.kusto.data")
identity.DefaultAzureCredential = lambda: None
kusto_data.KustoClient = lambda kcsb: None
kusto_data.KustoConnectionStringBuilder = types.SimpleNamespace(with_azure_token_credential=lambda *a: None)
sys.modules.update({"azure": azure, "azure.identity": identity, "azure.kusto": kusto, "azure.kusto.data": kusto_data})

os.environ.update({
    "KUSTO_CLUSTER_URI": "https://example.kusto.fabric.microsoft.com",
    "KUSTO_DATABASE": "db",
    "KUSTO_TABLE": "order_book_aggregate",
    "PRICE_SCALE": "100",
    "TERMINAL_DIST": "/tmp/no-such-dist",
    "LANDING_DIST": "/tmp/no-such-landing",
    # The Binance venue would read the live QuestDB / Fabric: off here; its tests patch in a fake source.
    "WEBAPP_BINANCE": "0",
    # A real file, not :memory: - each db.connect() opens its own connection, so
    # an in-memory path would give every call an empty database. Unique per
    # process so a re-run never sees a previous run's rows: the "no record yet,
    # so derive from Kusto" test below would otherwise read a stale local stop.
    "DB_PATH": os.path.join(
        tempfile.gettempdir(), f"axioma-test-vap-{os.getpid()}.db"
    ),
})

import analytics  # noqa: E402
import app as app_module  # noqa: E402
import db as db_module  # noqa: E402
import sql_mirror  # noqa: E402


def bucket(i):
    return f"2026-11-06T10:00:{i * 10:02d}Z"


def series_row(i, bid, ask, events):
    return {"bucket": bucket(i), "best_bid": bid, "best_ask": ask, "events": events,
            "rel_spread": None, "rel_vwap_spread": None}


# Mids 100, 101, 102, 101 with spread 0.5 each.
ROWS = [
    series_row(0, 99.75, 100.25, 10),
    series_row(1, 100.75, 101.25, 20),
    series_row(2, 101.75, 102.25, 30),
    series_row(3, 100.75, 101.25, 40),
]


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


def test_kpis():
    k = analytics.kpis(ROWS, 10)
    assert k["ticks"] == 100
    assert close(k["last_mid"], 101.0)
    assert close(k["change_abs"], 1.0)
    assert close(k["change_pct"], 1.0)           # 100 -> 101
    assert close(k["high"], 102.0) and close(k["low"], 100.0)
    assert close(k["avg_spread"], 0.5)
    rets = [math.log(101 / 100), math.log(102 / 101), math.log(101 / 102)]
    m = sum(rets) / 3
    sd = math.sqrt(sum((x - m) ** 2 for x in rets) / 2)
    assert close(k["realised_vol_pct"], sd * math.sqrt(365 * 24 * 360) * 100)


def test_kpis_empty_book_side():
    rows = [series_row(0, None, None, 5)]
    k = analytics.kpis(rows, 10)
    assert k["ticks"] == 5 and k["last_mid"] is None and k["realised_vol_pct"] is None


def test_spread():
    s = analytics.spread(ROWS)
    assert len(s["series"]) == 4
    assert close(s["mean"], 0.5) and close(s["median"], 0.5)
    assert close(s["series"][0]["rel_spread"], 0.5 / 100)


def test_rolling_volatility_alignment():
    v = analytics.rolling_volatility(ROWS, 10, 2)
    assert len(v) == 2                       # 3 returns, window 2 -> 2 values
    assert v[0]["bucket"] == bucket(2)       # window ends at mids[2]
    assert v[1]["bucket"] == bucket(3)


def test_autocorrelation_alternating():
    # Alternating up/down mids give strongly negative lag-1 autocorrelation.
    mids = [100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100]
    rows = [series_row(i, m - 0.25, m + 0.25, 1) for i, m in enumerate(mids)]
    acf = analytics.autocorrelation(rows, 2)
    assert acf["lags"][0]["lag"] == 1 and acf["lags"][0]["acf"] < -0.8
    assert acf["band"] > 0


def test_tick_gaps():
    rows = [
        {"epoch_ms": 1000, "events": 3},   # 3 events share one ms: 2 are repeats
        {"epoch_ms": 1003, "events": 1},   # gap 3 ms
        {"epoch_ms": 1020, "events": 1},   # gap 17 ms
    ]
    g = analytics.tick_gaps(rows)
    assert g["events"] == 5 and g["distinct_timestamps"] == 3
    assert close(g["shared_timestamp_share"], 2 / 5)
    assert close(g["median_gap_ms"], 10)
    counts = {(b["from_ms"], b["to_ms"]): b["count"] for b in g["bins"]}
    assert counts[(2, 5)] == 1 and counts[(10, 20)] == 1


class FakeReader:
    """Returns fixtures based on which query was asked for."""
    def __init__(self):
        self.calls = []

    def run(self, query):
        self.calls.append(query)
        if "hourofday" in query:
            return [{"hour": 10, "events": 5}, {"hour": 11, "events": 7}]
        if "epoch_ms" in query:
            return [{"epoch_ms": 1000, "events": 3}, {"epoch_ms": 1003, "events": 1}]
        if "VOLUME_AT_PRICE" in query:
            return [dict(r) for r in VAP_RAW]
        # Fresh copies each time: the route scales rows in place, as a real client gives new rows.
        return [dict(r) for r in ROWS_RAW]


# Kusto returns raw prices (x PRICE_SCALE); the route divides them back down.
ROWS_RAW = [
    {**r, "best_bid": r["best_bid"] * 100, "best_ask": r["best_ask"] * 100} for r in ROWS
]


def test_routes():
    fake = FakeReader()
    with mock.patch.object(app_module, "reader", fake):
        client = app_module.app.test_client()
        r = client.get("/api/kpis?symbol=136&minutes=240")
        assert r.status_code == 200 and r.json["ticks"] == 100
        # The window is anchored on the instrument's newest tick, not now().
        assert "_end - 240m" in fake.calls[-1]
        assert client.get("/api/spread?symbol=136").json["median"] == 0.5
        assert len(client.get("/api/volatility?symbol=136&window=2").json) == 2
        assert client.get("/api/acf?symbol=136&max_lag=2").json["lags"][0]["lag"] == 1
        act = client.get("/api/activity?symbol=136&days=2").json
        assert act == [{"hour": 10, "events": 5}, {"hour": 11, "events": 7}]
        tg = client.get("/api/tick-gaps?symbol=136").json
        assert tg["events"] == 4 and tg["distinct_timestamps"] == 2

        # Input validation still applies to new routes.
        assert client.get("/api/kpis?symbol=abc").status_code == 400
        assert client.get("/api/volatility?symbol=136&window=1").status_code == 400
        assert client.get("/api/acf?symbol=136&max_lag=500").status_code == 400
        assert client.get("/api/activity?symbol=136&days=0").status_code == 400
        assert client.get("/api/volume-at-price?symbol=136&window=30").status_code == 400


# --- Volume-at-price ---------------------------------------------------------

def vap_row(i, mid, events):
    return {"bucket": bucket(i), "best_bid": mid - 0.25, "best_ask": mid + 0.25,
            "events": events, "volume": None}


# A frame whose rows sit on two price levels, so slicing a window changes the
# ladder and the POC: binning is over each window's own range, never one shared grid.
VAP_ROWS = (
    [vap_row(i, 100.0, 50) for i in range(12)]        # dense at 100
    + [vap_row(i + 12, 102.0, 2) for i in range(12)]  # sparse at 102
)

# Raw prices x PRICE_SCALE (100), as Kusto would return them.
VAP_RAW = [
    {**r, "best_bid": r["best_bid"] * 100, "best_ask": r["best_ask"] * 100}
    for r in VAP_ROWS
]


def test_volume_at_price_poc_and_value_area():
    p = analytics.volume_at_price(VAP_ROWS, 1.0)
    assert len(p["bins"]) == analytics.VAP_BINS
    # Rows sit at 100 and 102; the POC bin is the one holding 100 (the cluster
    # with 600 of the 624 units), labelled by its midpoint.
    assert close(p["poc"], 100.0, 0.05)
    assert p["total_volume"] == 12 * 50 + 12 * 2
    prices = [b["price"] for b in p["bins"]]
    assert prices == sorted(prices)          # ascending, as value_area requires
    lo, hi = p["value_area"]
    assert lo <= p["poc"] <= hi
    # The 100 cluster alone is well past the 70% share, so the value area stays
    # tight around the POC rather than spanning the whole 100..102 range.
    assert close(lo, p["poc"], 0.05) and close(hi, p["poc"], 0.05)


def test_volume_at_price_flat_window_collapses():
    rows = [vap_row(i, 100.0, 3) for i in range(5)]
    p = analytics.volume_at_price(rows, 1.0)
    assert len(p["bins"]) == 1
    assert close(p["poc"], 100.0) and p["total_volume"] == 15


def test_volume_at_price_no_book_is_empty():
    p = analytics.volume_at_price(
        [{"bucket": bucket(0), "best_bid": None, "best_ask": None, "events": 5}], 1.0)
    assert p["bins"] == [] and p["poc"] is None


def test_profiles_by_window_are_distinct():
    # Spread the frame over hours so a 60-minute slice genuinely drops the older
    # rows: the newest hour holds only the 102 cluster, the full frame also holds
    # the busier 100 cluster, so the two POCs cannot coincide.
    def row(minute, mid, events):
        h, m = divmod(minute, 60)
        stamp = f"2026-11-06T{10 + h:02d}:{m:02d}:00+00:00"
        return {"bucket": stamp, "best_bid": mid - 0.25, "best_ask": mid + 0.25,
                "events": events, "volume": None}

    rows = (
        [row(i, 100.0, 50) for i in range(0, 180, 15)]      # 0-180 min: dense at 100
        + [row(i, 102.0, 5) for i in range(190, 300, 15)]   # newest: sparse at 102
    )
    profiles = analytics.profiles_by_window(rows, 1.0, (60, 240))
    assert set(profiles) == {60, 240}
    # The 60-min slice sees only the 102 cluster, so its POC lands there; the
    # 240-min slice also holds the busier 100 cluster and lands there instead.
    assert close(profiles[60]["poc"], 102.0, 0.05)
    assert close(profiles[240]["poc"], 100.0, 0.05)
    assert profiles[60]["total_volume"] != profiles[240]["total_volume"]


# --- Local record-keeping database -------------------------------------------

def test_db_roundtrip_and_upsert():
    conn = db_module.connect(":memory:")
    try:
        profile = analytics.volume_at_price(VAP_ROWS, 1.0)
        db_module.save_profile(conn, "136", 60, "2026-11-06T10:00:00+00:00", profile)
        # A second run inside the same stop must upsert, not append.
        db_module.save_profile(conn, "136", 60, "2026-11-06T10:00:00+00:00", profile)

        assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == 1
        stored = db_module.load_profile(conn, "136", 60)
        assert close(stored["poc"], profile["poc"])
        assert len(stored["bins"]) == len(profile["bins"])
        assert stored["value_area"] == profile["value_area"]
    finally:
        conn.close()


def test_db_load_returns_newest_stop():
    conn = db_module.connect(":memory:")
    try:
        profile = analytics.volume_at_price(VAP_ROWS, 1.0)
        db_module.save_profile(conn, "136", 60, "2026-11-06T09:55:00+00:00", profile)
        db_module.save_profile(conn, "136", 60, "2026-11-06T10:00:00+00:00", profile)
        assert db_module.load_profile(conn, "136", 60)["as_of"] == "2026-11-06T10:00:00+00:00"
    finally:
        conn.close()


def test_db_prune_runs_default_keeps_everything():
    """`prune_runs` with no bounds must not touch the durable record."""
    conn = db_module.connect(":memory:")
    try:
        profile = analytics.volume_at_price(VAP_ROWS, 1.0)
        for i in range(5):
            db_module.save_profile(conn, "136", 60, f"2026-11-06T10:0{i}:00+00:00", profile)
        assert db_module.prune_runs(conn, keep=None, before=None) == 0
        assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == 5
    finally:
        conn.close()


def test_db_prune_levels_keeps_runs_and_summary():
    """The whole point of the split: trimming bins must NOT delete the stop.

    An old stop loses its ladder (`bins == []`) but keeps its `vap_run` summary
    (poc / value area / total_volume), which is what downstream analytics reads.
    """
    conn = db_module.connect(":memory:")
    try:
        profile = analytics.volume_at_price(VAP_ROWS, 1.0)
        # Four stops, an hour apart, well in the past.
        stamps = [f"2020-01-01T0{i}:00:00+00:00" for i in range(4)]
        for as_of in stamps:
            db_module.save_profile(conn, "136", 60, as_of, profile)

        runs_before = conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0]
        levels_before = conn.execute("SELECT COUNT(*) FROM vap_level").fetchone()[0]
        assert levels_before == runs_before * len(profile["bins"])

        # Keep one hour of bins: every stop is older than that, so all bins go,
        # but not a single run may disappear.
        removed = db_module.prune_levels(conn, keep_hours=1)
        assert removed == levels_before
        assert conn.execute("SELECT COUNT(*) FROM vap_level").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == runs_before

        # The stop still loads, with its scalar summary intact and no ladder.
        stored = db_module.load_profile(conn, "136", 60, as_of=stamps[-1])
        assert stored is not None
        assert stored["bins"] == []
        assert close(stored["poc"], profile["poc"])
        assert stored["value_area"] == profile["value_area"]
    finally:
        conn.close()


def test_db_prune_levels_keeps_recent_runs_bins():
    """`keep_runs` keeps the newest stops' bins per (symbol, window) regardless of age."""
    conn = db_module.connect(":memory:")
    try:
        profile = analytics.volume_at_price(VAP_ROWS, 1.0)
        stamps = [f"2026-11-06T10:0{i}:00+00:00" for i in range(5)]
        for as_of in stamps:
            db_module.save_profile(conn, "136", 60, as_of, profile)

        db_module.prune_levels(conn, keep_runs=2)
        # Only the two newest stops still have bins.
        run_ids = [
            r["id"] for r in conn.execute(
                "SELECT id FROM vap_run ORDER BY as_of DESC"
            ).fetchall()
        ]
        with_bins = {
            r["run_id"] for r in conn.execute(
                "SELECT DISTINCT run_id FROM vap_level"
            ).fetchall()
        }
        assert with_bins == set(run_ids[:2])
        # Every stop row survives - only its detail was trimmed.
        assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == 5
    finally:
        conn.close()


def test_db_empty_profile_does_not_clobber_good_stop():
    conn = db_module.connect(":memory:")
    try:
        good = analytics.volume_at_price(VAP_ROWS, 1.0)
        empty = analytics.volume_at_price([], 1.0)
        stop = "2026-11-06T10:00:00+00:00"
        db_module.save_profile(conn, "136", 60, stop, good)
        # A later run inside the same stop that derived nothing (feed empty)
        # must leave the good ladder in place.
        db_module.save_profile(conn, "136", 60, stop, empty)

        stored = db_module.load_profile(conn, "136", 60)
        assert len(stored["bins"]) == len(good["bins"])
        assert close(stored["poc"], good["poc"])

        # A brand-new stop that derived nothing is not recorded at all, so it
        # cannot shadow the good stop that is already on file.
        db_module.save_profile(conn, "136", 60, "2026-11-06T10:05:00+00:00", empty)
        newest = db_module.load_profile(conn, "136", 60)
        assert close(newest["poc"], good["poc"])
        assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == 1
    finally:
        conn.close()


def test_vap_routes_local_then_refresh():
    fake = FakeReader()
    with mock.patch.object(app_module, "reader", fake):
        client = app_module.app.test_client()
        # No record yet: the first read derives from Kusto and records it.
        first = client.get("/api/volume-at-price?symbol=136&window=60")
        assert first.status_code == 200
        assert first.json["source"] == "kusto" and first.json["poc"] is not None

        # Now it is on record: the next read is local, with no further Kusto call.
        before = len(fake.calls)
        second = client.get("/api/volume-at-price?symbol=136&window=60")
        assert second.json["source"] == "local"
        assert len(fake.calls) == before

        # Every lookback is recorded, each with its own POC.
        windows = client.get("/api/volume-at-price/windows?symbol=136").json
        assert set(windows) == {"60", "120", "180", "240"}

        posted = client.post("/api/volume-at-price/refresh?symbol=136")
        assert posted.status_code == 200
        assert set(posted.json["windows"]) == {"60", "120", "180", "240"}


# --- Maintenance / holding page ----------------------------------------------

def test_holding_page_when_maintenance_on():
    """MAINTENANCE_MODE serves the holding page at /terminal/ with a 503, so
    proxies and uptime checks do not cache an under-construction site as
    healthy."""
    maintenance_cfg = dataclasses.replace(app_module.cfg, maintenance=True)
    with mock.patch.object(app_module, "cfg", maintenance_cfg):
        client = app_module.app.test_client()
        r = client.get("/terminal/")
        assert r.status_code == 503
        assert b"Service not available" in r.data
        assert b"still working on it" in r.data


def test_dashboard_served_when_maintenance_off():
    """With the flag off, /terminal/ is the built dashboard again."""
    live_cfg = dataclasses.replace(app_module.cfg, maintenance=False)
    with mock.patch.object(app_module, "cfg", live_cfg):
        client = app_module.app.test_client()
        r = client.get("/terminal/")
        # The stub TERMINAL_DIST does not exist, so this is a 404 from the
        # static send - the point is that it is no longer the 503 holding page.
        assert r.status_code != 503
        assert b"Service not available" not in r.data


def _built_sites():
    """Minimal landing and terminal builds, so the routes have files to send."""
    tmp_path = pathlib.Path(tempfile.mkdtemp(prefix="axioma-sites-"))
    landing = tmp_path / "landing"
    terminal = tmp_path / "terminal"
    (landing / "assets").mkdir(parents=True)
    (terminal / "assets").mkdir(parents=True)
    (landing / "index.html").write_text("<title>landing</title>")
    (landing / "favicon.svg").write_text("<svg/>")
    (terminal / "index.html").write_text("<title>terminal</title>")
    (terminal / "assets" / "app.js").write_text("console.log(1)")
    return dataclasses.replace(app_module.cfg, maintenance=False,
                               landing_dist=str(landing), terminal_dist=str(terminal))


def test_landing_page_owns_the_root():
    """/ is the product landing page, even under MAINTENANCE_MODE - only the
    terminal swaps to the holding page."""
    for maintenance in (False, True):
        cfg = dataclasses.replace(_built_sites(), maintenance=maintenance)
        with mock.patch.object(app_module, "cfg", cfg):
            r = app_module.app.test_client().get("/")
            assert r.status_code == 200
            assert b"landing" in r.data


def test_terminal_served_under_its_prefix():
    with mock.patch.object(app_module, "cfg", _built_sites()):
        client = app_module.app.test_client()
        assert client.get("/terminal").headers["Location"].endswith("/terminal/")
        page = client.get("/terminal/")
        assert page.status_code == 200 and b"terminal" in page.data
        asset = client.get("/terminal/assets/app.js")
        assert asset.status_code == 200
        assert client.get("/terminal/../.env").status_code == 404


def test_landing_favicon_served():
    with mock.patch.object(app_module, "cfg", _built_sites()):
        r = app_module.app.test_client().get("/favicon.svg")
        assert r.status_code == 200
        assert r.mimetype == "image/svg+xml"


def test_terminal_dist_falls_back_to_frontend_dist():
    """Deployments whose .env still says FRONTEND_DIST keep working."""
    import config

    env = dict(KUSTO_TABLE="agg_dom", KUSTO_CLUSTER_URI="u", KUSTO_DATABASE="d",
               PRICE_SCALE="100000", FRONTEND_DIST="/old/dist")
    with mock.patch.dict(os.environ, env, clear=True):
        loaded = config.load_config()
        assert loaded.terminal_dist == "/old/dist"
        assert loaded.landing_dist.endswith(os.path.join("landing", "dist"))


@contextlib.contextmanager
def _gated(cookie_secure=False):
    """The app with the pilot login switched on. The secret key and cookie flag
    are read when the app starts, so they are patched alongside the config."""
    cfg = dataclasses.replace(_built_sites(), auth_username="pilot-test",
                              auth_password="pilot-test", secret_key="test-secret",
                              cookie_secure=cookie_secure)
    flask_app = app_module.app
    with mock.patch.object(app_module, "cfg", cfg), \
            mock.patch.dict(flask_app.config, SECRET_KEY="test-secret",
                            SESSION_COOKIE_SECURE=cookie_secure):
        yield flask_app.test_client()


def _login(client, username="pilot-test", password="pilot-test"):
    return client.post("/api/login", json={"username": username, "password": password})


def test_login_wall_blocks_terminal_and_api():
    """Without a session the terminal redirects to the login page and the API
    answers 401 - the wall is enforced server-side."""
    with _gated() as client:
        page = client.get("/terminal/")
        assert page.status_code == 302
        assert page.headers["Location"].endswith("/login?next=%2Fterminal%2F")
        assert client.get("/terminal/assets/app.js").status_code == 302
        assert client.get("/terminal").status_code == 302
        api = client.get("/api/symbols")
        assert api.status_code == 401
        assert api.json == {"error": "login required"}
        assert client.get("/api/session").json == {"authenticated": False}


def test_login_wall_denies_by_default():
    """Every route except the landing page and its bundle, the login page, the
    sign-in endpoints and the icons needs a session - the terminal, the report,
    the holding page and even unknown paths redirect to /login, remembering
    where the visitor was headed."""
    with _gated() as client:
        expected = {
            "/assets": "/login?next=%2Fassets",
            "/assetsX": "/login?next=%2FassetsX",
            "/terminal/assets/x.js": "/login?next=%2Fterminal%2Fassets%2Fx.js",
            "/terminal/": "/login?next=%2Fterminal%2F",
            "/research/": "/login?next=%2Fresearch%2F",
            "/research/?a=1": "/login?next=%2Fresearch%2F%3Fa%3D1",
            "/unavailable": "/login?next=%2Funavailable",
            "/nope": "/login?next=%2Fnope",
        }
        for path, location in expected.items():
            r = client.get(path)
            assert r.status_code == 302, path
            assert r.headers["Location"].endswith(location), (path, r.headers["Location"])
        assert client.get("/api/symbols").status_code == 401
        assert client.get("/api/nope").status_code == 401
        assert client.get("/login").status_code == 200
        assert client.get("/api/session").status_code == 200
        assert client.get("/favicon.svg").status_code == 200


def test_landing_page_and_bundle_are_public():
    """Signed out, exactly "/" and the landing bundle are open; nothing outside
    landing_dist/assets becomes reachable through /assets."""
    with _gated() as client:
        landing = pathlib.Path(app_module.cfg.landing_dist)
        (landing / "assets" / "index-abc.js").write_text("console.log('landing')")
        r = client.get("/")
        assert r.status_code == 200 and b"landing" in r.data
        assert client.head("/").status_code == 200
        # Flask binds the static folder when the app is created, so point it at
        # the fixture's assets directory for this test.
        original = app_module.app.static_folder
        app_module.app.static_folder = str(landing / "assets")
        try:
            r = client.get("/assets/index-abc.js")
            assert r.status_code == 200 and b"landing" in r.data
            assert client.head("/assets/index-abc.js").status_code == 200
            assert client.get("/assets/missing.js").status_code == 404
            r = client.get("/assets/../index.html")
            assert r.status_code != 200
            # the landing index.html sits one level above the static folder
            for path in ("/assets/../index.html", "/assets/%2e%2e/index.html",
                         "/assets/..%2findex.html", "/assets/%2e%2e%2findex.html",
                         "/assets/../../terminal/index.html", "/assets/../app.py",
                         "/assets/%2e%2e/app.py", "/assets//etc/passwd"):
                r = client.get(path)
                assert r.status_code in (301, 302, 308, 400, 404), (path, r.status_code)
                assert b"landing</title>" not in r.data and b"import hmac" not in r.data, path
            # only GET/HEAD open anything
            assert client.post("/").status_code in (302, 401, 405)
            assert client.post("/").status_code != 200
            assert client.post("/assets/index-abc.js").status_code != 200
            assert client.put("/").status_code != 200
        finally:
            app_module.app.static_folder = original
        # still gated
        assert client.get("/terminal/").status_code == 302
        assert client.get("/research/").status_code == 302
        assert client.get("/api/symbols").status_code == 401
        assert client.get("/terminal/assets/app.js").status_code == 302


def test_signed_in_reaches_landing_and_login_follows_next():
    with _gated() as client:
        assert _login(client).status_code == 200
        r = client.get("/")
        assert r.status_code == 200 and b"landing" in r.data
        r = client.get("/login?next=/research/")
        assert r.status_code == 302 and r.headers["Location"].endswith("/research/")
        r = client.get("/login")
        assert r.status_code == 302 and r.headers["Location"].endswith("/")


def test_login_next_is_never_an_open_redirect():
    with _gated() as client:
        assert _login(client).status_code == 200
        for target in ("//evil.com", "https://evil.com", "/\\evil.com", "evil.com", "/a\\b", "/a\x0db"):
            r = client.get("/login", query_string={"next": target})
            assert r.status_code == 302
            assert r.headers["Location"] in ("/", "http://localhost/"), (target, r.headers["Location"])
        r = client.get("/login?next=%2F%2Fevil.com")
        assert r.headers["Location"] in ("/", "http://localhost/")


def test_wall_off_everything_public_and_login_redirects_home():
    with mock.patch.object(app_module, "cfg", _built_sites()):
        client = app_module.app.test_client()
        assert client.get("/").status_code == 200
        assert client.get("/unavailable").status_code == 200
        r = client.get("/login")
        assert r.status_code == 302 and r.headers["Location"] in ("/", "http://localhost/")


def test_login_page_is_self_contained():
    with open(os.path.join(app_module.STATIC_DIR, "login.html"), encoding="utf-8") as handle:
        html = handle.read()
    assert 'src="http' not in html and 'href="http' not in html
    assert "/api/login" in html and 'name="robots" content="noindex"' in html


def test_login_rejects_wrong_credentials():
    with _gated() as client:
        for user, password in (("pilot-test", "nope"), ("nope", "pilot-test"), ("", "")):
            r = _login(client, user, password)
            assert r.status_code == 401
            assert r.json["error"] == "Incorrect username or password"
        assert client.get("/terminal/").status_code == 302
        assert client.post("/api/login", data="not json").status_code == 401


def test_login_opens_terminal_and_logout_closes_it():
    with _gated() as client:
        r = _login(client)
        assert r.status_code == 200 and r.json == {"authenticated": True}
        cookie = r.headers["Set-Cookie"]
        assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
        assert client.get("/api/session").json == {"authenticated": True}
        page = client.get("/terminal/")
        assert page.status_code == 200 and b"terminal" in page.data
        assert client.get("/terminal/assets/app.js").status_code == 200
        assert client.post("/api/logout").json == {"authenticated": False}
        assert client.get("/terminal/").status_code == 302


def test_session_cookie_is_secure_by_default():
    with _gated(cookie_secure=True) as client:
        assert "Secure" in _login(client).headers["Set-Cookie"]


def test_logout_without_login_wall():
    """With no credentials configured (local dev) the terminal is open and the
    sign-in endpoints still answer, without needing a secret key."""
    with mock.patch.object(app_module, "cfg", _built_sites()):
        client = app_module.app.test_client()
        assert client.get("/terminal/").status_code == 200
        assert client.get("/api/session").json == {"authenticated": True}
        assert client.post("/api/logout").status_code == 200


def test_login_config_must_be_complete():
    """Half a login config refuses to start rather than leaving the terminal open."""
    import config

    base = dict(KUSTO_TABLE="agg_dom", KUSTO_CLUSTER_URI="u", KUSTO_DATABASE="d",
                PRICE_SCALE="100000", TERMINAL_DIST="/tmp")
    for extra, message in (
        (dict(TERMINAL_USERNAME="pilot-test"), "both"),
        (dict(TERMINAL_USERNAME="pilot-test", TERMINAL_PASSWORD="pilot-test"), "SECRET_KEY"),
    ):
        with mock.patch.dict(os.environ, dict(base, **extra), clear=True):
            try:
                config.load_config()
            except RuntimeError as error:
                assert message in str(error)
            else:
                raise AssertionError(f"expected a RuntimeError for {extra}")
    full = dict(base, TERMINAL_USERNAME="pilot-test", TERMINAL_PASSWORD="pilot-test", SECRET_KEY="s")
    with mock.patch.dict(os.environ, full, clear=True):
        loaded = config.load_config()
        assert loaded.auth_username == "pilot-test" and loaded.cookie_secure is True


def test_unavailable_page_is_always_reachable():
    """The page is served at its own path regardless of the flag, so it can be
    previewed while the dashboard is live (behind the login when the wall is on)."""
    live_cfg = dataclasses.replace(app_module.cfg, maintenance=False)
    with mock.patch.object(app_module, "cfg", live_cfg):
        r = app_module.app.test_client().get("/unavailable")
        assert r.status_code == 200
        assert b"Service not available" in r.data


def test_holding_page_is_self_contained():
    """It must render while the dashboard is being worked on, so it carries no
    dependency on the built bundle."""
    page = os.path.join(app_module.STATIC_DIR, "maintenance.html")
    with open(page, encoding="utf-8") as handle:
        html = handle.read()
    assert "<style>" in html
    assert "/assets/" not in html          # no built JS/CSS
    assert "AXIOMA" in html


# --- System status (/api/status; webapp/status.py) -------------------------
#
# Everything is faked through status.Sources: no systemd, no Kusto, no files.

import fnmatch  # noqa: E402
import json as _json  # noqa: E402
import sqlite3  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

import status as status_mod  # noqa: E402

ST_NOW = 1795003200.0          # Wed 2026-11-18 12:00:00 UTC (gold trading)
ST_SECRET = "s3cr3t-SENTINEL-9f8e7d6c5b4a"
ST_APP_DB = "/srv/fake/axioma.db"
ST_BOT = "/srv/fake/ctrader_autotrade"
ST_CRON = """# Flat bar export
SHELL=/bin/bash
APP=/root/axioma-analytics
*/5 * * * * root cd $APP/webapp && set -a && . $APP/.env && set +a && flock -n /run/lock/axioma-flat-5m.lock runuser -u axioma -- $APP/venv/bin/python export_flat.py --recent 3 >> /var/log/axioma/flat-5m.log 2>&1
* * * * * root cd $APP/webapp && set -a && . $APP/.env && set +a && flock -n /run/lock/axioma-flat-1m.lock runuser -u axioma -- $APP/venv/bin/python export_flat.py --timeframe 1m --recent 5 >> /var/log/axioma/flat-1m.log 2>&1
"""


def _st_block(unit, active="active", sub="running", since=ST_NOW - 7200, restarts=0, load="loaded",
              enabled="enabled", result="success", code=0, wd="", execstart=""):
    return {"Id": unit, "LoadState": load, "ActiveState": active, "SubState": sub,
            "UnitFileState": enabled, "ActiveEnterTimestamp": f"@{int(since)}" if since else "",
            "MainPID": "123" if active == "active" else "0", "NRestarts": str(restarts),
            "Result": result, "ExecMainStatus": str(code), "ExecMainCode": "0",
            "WorkingDirectory": wd, "ExecStart": execstart}


def _st_show_text(blocks):
    return "\n\n".join("\n".join(f"{k}={v}" for k, v in b.items()) for b in blocks) + "\n"



class _StPlatform:
    """A healthy fake bus + QuestDB + Fabric; tests mutate the fields they care about."""

    def __init__(self, world):
        self.world = world
        self.health = {"status": "ok"}
        self.bus_error = None
        self.qdb_error = None
        self.fabric_error = None
        self.visibility_ms = [20, 35, 40, 60, 120]
        self.gaps = 0
        self.lag_skips, self.lag_skipped = 0, None      # dp_gap rows of the bn-writer's lag cap (src lagskip:*)
        self.ticker_age = {"XAUUSDT": 1.0, "BTCUSDT": 0.5}
        self.partitions = {"bn_book_ticker": 20 * 3600, "bn_agg_trade": 20 * 3600, "ct_depth": 300,
                           "dp_gap": None, "bn_book_ticker_v2": 99 * 3600, "at_trade": 99 * 3600}
        self.offset = {"updated_age_s": 30, "data_age_s": 45, "rows": 1000, "last_ts": "2026-11-18 11:59:15"}
        self.streams = {
            "MD_BINANCE": dict(max_bytes=150 * 2 ** 30, bytes=20 * 2 ** 30, messages=3_000_000, age=36000, max_age=72 * 3600,
                               consumers={"qdb_writer": (0, 5, 0.5), "fabric_shipper": (0, 20000, 30)}),
            "OPS": dict(max_bytes=2 ** 30, bytes=2 ** 20, messages=400, age=36000, max_age=7 * 86400,
                        consumers={"qdb_writer": (0, 0, 10), "fabric_shipper": (0, 0, 10)}),
            "MD_CTRADER": dict(max_bytes=10 * 2 ** 30, bytes=0, messages=0, age=None, max_age=3 * 86400,
                               consumers={"es_forwarder": (0, 0, None)}),
        }

    def _iso(self, age_s):
        return datetime.fromtimestamp(self.world.clock - age_s, tz=timezone.utc).isoformat().replace("+00:00", "Z")

    def jsz(self):
        details = []
        for name, st in self.streams.items():
            used = st["messages"] > 0
            details.append({
                "name": name,
                "config": {"name": name, "max_bytes": st["max_bytes"], "max_age": st["max_age"] * 10 ** 9},
                "state": {"messages": st["messages"], "bytes": st["bytes"], "last_seq": st["messages"],
                          "first_ts": self._iso(st["age"]) if used else "0001-01-01T00:00:00Z"},
                "consumer_detail": [
                    {"name": n, "num_pending": pend, "num_ack_pending": inflight, "num_redelivered": 0,
                     "ack_floor": {"last_active": self._iso(age)} if age is not None else {}}
                    for n, (pend, inflight, age) in st["consumers"].items()
                ] + [{"name": "gbXo33XD", "num_pending": 10 ** 6, "num_ack_pending": 0, "ack_floor": {}}],
            })
        return {"streams": len(details), "consumers": 5, "messages": 1, "bytes": 1,
                "account_details": [{"name": "$G", "stream_detail": details}]}

    def http_json(self, url):
        assert url.startswith("http://127.0.0.1:8222/"), url
        if self.bus_error:
            raise self.bus_error
        return self.health if url.endswith("/healthz") else self.jsz()

    def qdb(self, sql):
        assert sql.lstrip().upper().startswith("SELECT"), sql
        if self.qdb_error:
            raise self.qdb_error
        if "FROM dp_visibility" in sql:
            return [[v * 1000] for v in sorted(self.visibility_ms)]
        if "FROM dp_gap" in sql:
            if "src LIKE 'lagskip:%'" in sql:
                return [[self.lag_skips, self.lag_skipped]]
            assert "src NOT LIKE 'lagskip:%'" in sql, sql
            return [[self.gaps]]
        if "FROM bn_book_ticker " in sql:
            return [[sym, self._iso(age)] for sym, age in self.ticker_age.items() if age is not None]
        if "FROM tables()" in sql:
            return [[t] for t in self.partitions] + [["ct_backfill_log"]]
        if "table_partitions(" in sql:
            table = sql.split("table_partitions('")[1].split("'")[0]
            age = self.partitions[table]
            return [[None if age is None else self._iso(age)]]
        raise AssertionError(sql)

    def fabric(self, sql):
        assert sql.lstrip().upper().startswith("SELECT") and "meta.ship_offset" in sql, sql
        if self.fabric_error:
            raise self.fabric_error
        o = self.offset
        if o is None:
            return []
        return [("MD_BINANCE", "fabric_shipper", 99, o["last_ts"], o["rows"], o["updated_age_s"], o["data_age_s"]),
                ("OPS", "fabric_shipper", 5, None, 5, 7200, None)]


class _StWorld:
    """A healthy fake host; tests mutate the fields they care about."""

    def __init__(self):
        exec_start = (f"{{ path={ST_BOT}/.venv/bin/autotrade ; argv[]={ST_BOT}/.venv/bin/autotrade run "
                      f"--mode demo --exec taker --token {ST_SECRET} ; ignore_errors=no ; pid=9 }}")
        self.units = {
            "ctrader-collector@icmarketssc-48664595-XAUUSD.service": _st_block(
                "ctrader-collector@icmarketssc-48664595-XAUUSD.service", execstart=f"argv[]=python {ST_SECRET} ; "),
            "ctrader-collector@icmarketssc-48664595-BTCUSD.service": _st_block(
                "ctrader-collector@icmarketssc-48664595-BTCUSD.service"),
            "ctrader-autotrade.service": _st_block("ctrader-autotrade.service", wd=ST_BOT, execstart=exec_start),
            "axioma.service": _st_block("axioma.service"),
            "nginx.service": _st_block("nginx.service"),
            "cron.service": _st_block("cron.service"),
            "dataplane-qdb-writer.service": _st_block("dataplane-qdb-writer.service"),
            "dataplane-fabric-shipper.service": _st_block("dataplane-fabric-shipper.service"),
        }
        for sym in ("XAUUSDT", "BTCUSDT"):
            self.units[f"binance-collector@{sym}.service"] = _st_block(f"binance-collector@{sym}.service")
        self.list_units = [u for u in self.units if u.startswith(("ctrader-", "binance-"))]
        self.list_unit_files = ["ctrader-autotrade.service enabled enabled",
                                "ctrader-collector@.service indirect enabled"]
        self.wants = [u for u in self.units if u.startswith("ctrader-collector@")]
        self.env_dir = PermissionError("denied")
        self.files = {"/etc/crontab": "SHELL=/bin/sh\n17 * * * * root cd / && run-parts --report /etc/cron.hourly\n",
                      "/etc/cron.d/axioma-flat": ST_CRON,
                      "/var/log/axioma/flat-5m.log": "OK  48664595:41 slots=3\nwrote metrics_5m rows=9 (/root/x.db)\n",
                      "/var/log/axioma/flat-1m.log": "ERR 48664595:41: boom\nwrote metrics_1m rows=15 (/root/x.db)\n",
                      f"{ST_BOT}/config.toml": 'state_dir = "state"\nlog_dir = "logs"\n'}
        self.mtimes = {"/var/log/axioma/flat-5m.log": ST_NOW - 100, "/var/log/axioma/flat-1m.log": ST_NOW - 20,
                       f"{ST_BOT}/logs/autotrade.jsonl": ST_NOW - 3}
        self.exists = set()
        self.table_age = {"metrics_5m": 100.0, "metrics_1m": 20.0}
        self.kusto_rows = [
            {"broker": "icmarketssc", "ctidTraderAccountId": "48664595", "symbolId": "41", "rows_15m": 2300,
             "last_event": "2026-11-18T11:59:59.5+00:00", "last_ingested": "2026-11-18T12:00:00.1+00:00"},
            {"broker": "icmarkets", "ctidTraderAccountId": "48664595", "symbolId": "10026", "rows_15m": 2200,
             "last_event": "2026-11-18T11:59:58+00:00", "last_ingested": "2026-11-18T11:59:58.5+00:00"},
        ]
        self.kusto_error = None
        self.kusto_seconds = 0.4
        self.bot = {"runs": [(4, "DEMO", 0, (ST_NOW - 7000) * 1000, None)],
                    "last": [((ST_NOW - 200) * 1000, (ST_NOW - 200) * 1000, "hold")],
                    "slots": [((ST_NOW - 200 - 300 * i) * 1000,) for i in range(6)],
                    "gate": [], "positions": [("OPEN",), ("IDLE",)]}
        self.bot_error = None
        self.calls, self.read_paths, self.clock = [], [], ST_NOW
        self.names = {("icmarketssc", "48664595", "41"): "XAUUSD",
                      ("icmarketssc", "48664595", "10026"): "BTCUSD"}
        self.platform = _StPlatform(self)

    def run(self, argv):
        assert isinstance(argv, list) and argv[0] == status_mod.SYSTEMCTL, argv
        self.calls.append(list(argv))
        if argv[1] == "list-units":
            return "".join(f"{u} loaded {self.units[u]['ActiveState']} x desc\n" for u in self.list_units
                           if fnmatch.fnmatch(u, argv[-1]))
        if argv[1] == "list-unit-files":
            return "\n".join(self.list_unit_files) + "\n"
        if argv[1] == "show":
            names = argv[argv.index("--") + 1:]
            return _st_show_text([self.units.get(n) or _st_block(n, active="inactive", sub="dead",
                                                                   load="not-found", enabled="", since=None)
                                  for n in names])
        raise AssertionError(argv)

    def read_text(self, path, max_bytes=None):
        self.read_paths.append(path)
        assert "ctrader-collector/" not in path, "env files must never be opened"
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def listdir(self, path):
        if path == "/etc/ctrader-collector":
            if isinstance(self.env_dir, Exception):
                raise self.env_dir
            return list(self.env_dir)
        if path == "/etc/cron.d":
            return ["axioma-flat", ".placeholder"]
        if path.endswith(".wants"):
            return list(self.wants)
        if path == "/var/spool/cron/crontabs":
            raise PermissionError(path)
        raise FileNotFoundError(path)

    def mtime(self, path):
        if path not in self.mtimes:
            raise FileNotFoundError(path)
        return self.mtimes[path]

    def kusto(self, query):
        assert "ago(24h)" in query and "ago(15m)" in query
        self.clock += self.kusto_seconds
        if self.kusto_error:
            raise self.kusto_error
        return [dict(r) for r in self.kusto_rows]

    def sqlite(self, path, sql, params=()):
        if path == ST_APP_DB:
            if "sqlite_master" in sql:
                return [(17,)]
            table = sql.split("FROM ")[1].strip()
            age = self.table_age.get(table)
            if age == "missing":
                raise sqlite3.OperationalError("no such table")
            return [(None if age is None else status_mod.iso(self.clock - age),)]
        assert path == f"{ST_BOT}/state/autotrade.db", path
        if self.bot_error:
            raise self.bot_error
        for key, marker in (("runs", "FROM runs"), ("slots", "DISTINCT slot_end_ms"), ("last", "FROM signals"),
                            ("gate", "FROM risk_events"), ("positions", "FROM transitions")):
            if marker in sql:
                return self.bot[key]
        raise AssertionError(sql)

    def sources(self):
        return status_mod.Sources(
            run=self.run, read_text=self.read_text, listdir=self.listdir, mtime=self.mtime,
            exists=lambda p: p in self.exists, now=lambda: self.clock, kusto=self.kusto,
            sqlite=self.sqlite, symbol_names=lambda: dict(self.names), kql_table="agg_dom",
            kql_database="dom_ctrader", app_db=ST_APP_DB,
            broker=app_module.canonical_broker, http_json=self.platform.http_json,
            qdb=self.platform.qdb, fabric=self.platform.fabric)



def _st_collect(world):
    return status_mod.collect(world.sources())


def _st_by_name(entries):
    return {e["name"]: e for e in entries}


def test_status_healthy_world_is_ok_and_shaped():
    payload = _st_collect(_StWorld())
    assert payload["overall"] == "ok", _json.dumps(payload, indent=1)
    assert payload["checked_at"].startswith("2026-11-18T12:00:00")
    s = payload["sections"]
    assert set(s) == {"units", "collectors", "autotraders", "kql", "cron", "app", "bus", "qdb_writer",
                      "binance_collectors", "fabric_shipper", "qdb_retention", "fabric"}
    platform = [e for k in ("bus", "qdb_writer", "binance_collectors", "fabric_shipper", "qdb_retention", "fabric")
                for e in s[k]]
    for entry in s["units"] + s["collectors"] + s["autotraders"] + s["app"] + s["cron"]["jobs"] + [s["kql"], s["cron"]] + platform:
        assert {"name", "status", "detail"} <= set(entry) and entry["status"] in ("ok", "warn", "down", "unknown", "n/a")
    col = _st_by_name(s["collectors"])["icmarketssc-48664595-BTCUSD"]
    assert col["symbolId"] == "10026" and col["rows_15m"] == 2200 and col["last_event_age_s"] == 2.0
    assert col["ingestion_lag_s"] == 0.5 and col["uptime_s"] == 7200
    assert s["kql"]["latency_s"] == 0.4 and len(s["kql"]["streams"]) == 2
    bot = s["autotraders"][0]
    assert bot["mode"] == "demo" and bot["open_positions"] == 1 and bot["kill_file"] is False
    assert bot["slot_s"] == 300 and bot["last_decision_age_s"] == 200.0
    jobs = _st_by_name(s["cron"]["jobs"])
    assert jobs["metrics_5m"]["command"] == "export_flat.py --recent 3"
    assert jobs["metrics_1m"]["command"] == "export_flat.py --timeframe 1m --recent 5"
    assert jobs["metrics_1m"]["runs_as"] == "axioma" and jobs["metrics_1m"]["user"] == "root"
    assert jobs["metrics_1m"]["last_run_errors"] == 1 and jobs["metrics_5m"]["last_wrote_rows"] == 9
    assert "/etc/ctrader-collector: not readable" in payload["notes"]


def test_status_one_show_call_with_whitelisted_names_only():
    world = _StWorld()
    world.list_units += ["ctrader-x;rm -rf.service", "sshd.service", "ctrader-collector@.service"]
    world.wants += ["ctrader-$(id).service", "ctrader-autotrade-1m.service"]
    payload = _st_collect(world)
    shows = [c for c in world.calls if c[1] == "show"]
    assert len(shows) == 1, world.calls
    names = shows[0][shows[0].index("--") + 1:]
    assert all(status_mod.valid_unit(n) for n in names)
    assert "sshd.service" not in names and "ctrader-collector@.service" not in names
    assert "ctrader-autotrade-1m.service" in names
    assert len(world.calls) == 4          # list-units x2 (ctrader, binance), list-unit-files, show
    assert payload["overall"] in ("ok", "warn", "down")
    for bad in ("x;rm", "../x.service", "sshd.service", "ctrader-a b.service", "ctrader-collector@.service",
                "ctrader-autotrade", "nginx.service\n"):
        assert not status_mod.valid_unit(bad), bad
    for good in ("ctrader-autotrade-1m.service", "ctrader-collector@acgmarkets-49208255-XAUUSD.service",
                 "axioma.service", "cron.service", "nginx.service"):
        assert status_mod.valid_unit(good), good


def test_status_run_command_refuses_anything_but_systemctl():
    for argv in ("systemctl show", ["/bin/sh", "-c", "id"], [], ["systemctl", "show"]):
        try:
            status_mod.run_command(argv)
        except status_mod.CommandError:
            pass
        else:
            raise AssertionError(argv)


def test_status_parse_show_blocks_and_classify_units():
    text = _st_show_text([
        _st_block("a.service"),
        _st_block("b.service", active="inactive", sub="dead", since=None, enabled="enabled"),
        _st_block("c.service", active="failed", sub="failed", result="exit-code", code=1),
        _st_block("d.service", active="inactive", sub="dead", load="not-found", enabled="", since=None),
        _st_block("e.service", restarts=3, since=ST_NOW - 300),
        _st_block("f.service", since=ST_NOW - 30),
        _st_block("g.service", active="activating", sub="auto-restart", restarts=5),
        _st_block("h.service", restarts=3, since=ST_NOW - 3600),
    ])
    units = status_mod.parse_show(text)
    assert sorted(units) == [f"{c}.service" for c in "abcdefgh"]
    got = {n: status_mod.classify_unit(p, ST_NOW) for n, p in units.items()}
    assert got["a.service"][0] == "ok" and "2h 0m" in got["a.service"][1]
    assert got["b.service"][0] == "down" and "inactive" in got["b.service"][1]
    assert got["c.service"][0] == "down" and "failed" in got["c.service"][1]
    assert got["d.service"] == ("down", "not installed")
    assert got["e.service"][0] == "warn" and "flapping" in got["e.service"][1]
    assert got["f.service"][0] == "warn" and "started" in got["f.service"][1]
    assert got["g.service"][0] == "warn"
    assert got["h.service"][0] == "ok"            # old restarts, stable for an hour
    # boundaries: settle 60 s, flap window 600 s
    assert status_mod.classify_unit(_st_block("x", since=ST_NOW - 59), ST_NOW)[0] == "warn"
    assert status_mod.classify_unit(_st_block("x", since=ST_NOW - 60), ST_NOW)[0] == "ok"
    assert status_mod.classify_unit(_st_block("x", since=ST_NOW - 599, restarts=1), ST_NOW)[0] == "warn"
    assert status_mod.classify_unit(_st_block("x", since=ST_NOW - 600, restarts=1), ST_NOW)[0] == "ok"
    item = status_mod.unit_item("a.service", units["a.service"], ST_NOW)
    assert item["since"] == "2026-11-18T10:00:00+00:00" and item["NRestarts"] == 0 and item["MainPID"] == 123
    assert "ExecStart" not in item and "WorkingDirectory" not in item


def test_status_discovers_autotrade_units_by_pattern():
    world = _StWorld()
    payload = _st_collect(world)
    assert [a["name"] for a in payload["sections"]["autotraders"]] == ["ctrader-autotrade.service"]
    # A second bot appears as soon as it is installed: disabled and stopped is n/a ...
    world = _StWorld()
    world.list_unit_files.append("ctrader-autotrade-1m.service disabled enabled")
    world.units["ctrader-autotrade-1m.service"] = _st_block(
        "ctrader-autotrade-1m.service", active="inactive", sub="dead", enabled="disabled", since=None)
    bots = _st_by_name(_st_collect(world)["sections"]["autotraders"])
    assert set(bots) == {"ctrader-autotrade.service", "ctrader-autotrade-1m.service"}
    assert bots["ctrader-autotrade-1m.service"]["status"] == "n/a"
    assert bots["ctrader-autotrade-1m.service"]["state"] == "not readable"
    # ... enabled but not running is down.
    world.units["ctrader-autotrade-1m.service"]["UnitFileState"] = "enabled"
    payload = _st_collect(world)
    assert _st_by_name(payload["sections"]["autotraders"])["ctrader-autotrade-1m.service"]["status"] == "down"
    assert payload["overall"] == "down"
    # Its own config (--config) points at its own state/log dirs and timeframe.
    world.units["ctrader-autotrade-1m.service"] = _st_block(
        "ctrader-autotrade-1m.service", wd=ST_BOT,
        execstart=f"{{ argv[]={ST_BOT}/.venv/bin/autotrade --config config.1m.toml run --mode demo ; x }}")
    world.files[f"{ST_BOT}/config.1m.toml"] = ('state_dir = "state_1m"\nlog_dir = "logs_1m"\n'
                                               '[instance]\nname = "ax1m"\ntimeframe = "1m"\n')
    world.exists = {f"{ST_BOT}/state_1m/PAUSE"}
    seen = []
    plain = world.sqlite
    world.sqlite = lambda path, sql, params=(): seen.append(path) or plain(f"{ST_BOT}/state/autotrade.db", sql)
    bot = _st_by_name(_st_collect(world)["sections"]["autotraders"])["ctrader-autotrade-1m.service"]
    assert f"{ST_BOT}/state_1m/autotrade.db" in seen
    assert bot["instance"] == "ax1m" and bot["timeframe"] == "1m" and bot["slot_s"] == 60
    assert bot["config"] == "config.1m.toml" and bot["pause_file"] is True and bot["status"] == "warn"


def test_status_collectors_enabled_not_running_and_env_only():
    world = _StWorld()
    # enabled (in the wants dir) but not loaded/running
    gone = "ctrader-collector@acgmarkets-49208255-XAUUSD.service"
    world.wants.append(gone)
    world.units[gone] = _st_block(gone, active="inactive", sub="dead", since=None)
    # an env file with no enabled unit
    world.env_dir = ["icmarketssc-48664595-XAUUSD.env", "icmarketssc-48664595-BTCUSD.env",
                     "acgmarkets-49208255-XAUUSD.env", "brokerx-123-EURUSD.env"]
    world.units["ctrader-collector@brokerx-123-EURUSD.service"] = _st_block(
        "ctrader-collector@brokerx-123-EURUSD.service", active="inactive", sub="dead", enabled="disabled",
        since=None)
    payload = _st_collect(world)
    cols = _st_by_name(payload["sections"]["collectors"])
    assert cols["acgmarkets-49208255-XAUUSD"]["status"] == "down"
    assert cols["brokerx-123-EURUSD"]["status"] == "warn"
    assert "not enabled" in cols["brokerx-123-EURUSD"]["detail"]
    assert cols["icmarketssc-48664595-XAUUSD"]["configured"] is True
    assert not any("ctrader-collector" in n for n in payload["notes"])
    assert payload["overall"] == "down"
    # an active collector whose stream is absent from KQL is down
    world = _StWorld()
    world.kusto_rows = world.kusto_rows[1:]
    col = _st_by_name(_st_collect(world)["sections"]["collectors"])["icmarketssc-48664595-XAUUSD"]
    assert col["status"] == "down" and "no rows" in col["detail"]


def test_status_stream_freshness_boundaries():
    c = status_mod.classify_stream
    assert c(59.9, True)[0] == "ok"
    assert c(60, True)[0] == "warn" and "idle" in c(60, True)[1]
    assert c(1800, True)[0] == "warn"
    assert c(1800.1, True)[0] == "down"
    assert c(1800.1, True, quiet=True)[0] == "warn"
    assert c(None, True)[0] == "down" and c(None, None)[0] == "down"
    assert c(None, True, quiet=True)[0] == "warn"
    q = status_mod.expected_quiet
    assert q("XAUUSD", 1795211760)            # Fri 21:56 UTC daily break / weekend start
    assert q("XAUUSD", 1795262400)            # Saturday
    assert q("XAUUSD", 1795388700)            # Sun 23:05, still inside the grace
    assert not q("XAUUSD", 1795389300)        # Sun 23:15, open again
    assert q("XAUUSD.pro", 1795041000)        # Wed 22:30 daily break
    assert not q("XAUUSD", 1795035240)        # Wed 20:54
    assert not q("XAUUSD", ST_NOW) and not q("BTCUSD", 1795262400) and not q(None, ST_NOW)
    # a gold stream quiet for an hour in the daily break is warn, not down
    world = _StWorld()
    world.clock = 1795041000.0
    world.kusto_rows[0]["last_event"] = status_mod.iso(1795041000 - 3600)
    world.kusto_rows[1]["last_event"] = status_mod.iso(1795041000 - 5)
    for u in world.units.values():
        u["ActiveEnterTimestamp"] = "@1795000000"
    world.table_age = {"metrics_5m": 10.0, "metrics_1m": 10.0}
    world.bot["last"] = [((1795041000 - 100) * 1000, 0, "none")]
    world.mtimes = {k: 1795041000 - 5 for k in world.mtimes}
    payload = _st_collect(world)
    gold = _st_by_name(payload["sections"]["collectors"])["icmarketssc-48664595-XAUUSD"]
    assert gold["status"] == "warn" and "market closed" in gold["detail"], gold
    assert payload["overall"] == "warn"


def test_status_kql_latency_and_error():
    world = _StWorld()
    world.kusto_seconds = 4.99
    assert _st_collect(world)["sections"]["kql"]["status"] == "ok"
    world.kusto_seconds = 5.0
    kql = _st_collect(world)["sections"]["kql"]
    assert kql["status"] == "warn" and "slow" in kql["detail"]
    world.kusto_error = PermissionError(f"token {ST_SECRET} at https://x.kusto/secret")
    payload = _st_collect(world)
    kql = payload["sections"]["kql"]
    assert kql["status"] == "down" and kql["error"] == "PermissionError" and kql["streams"] == []
    assert ST_SECRET not in _json.dumps(payload) and "https://x" not in _json.dumps(payload)
    cols = payload["sections"]["collectors"]
    assert all(c["data_status"] == "unknown" for c in cols)
    assert payload["overall"] == "down"


def test_status_kql_timeout_is_down():
    original = status_mod.KQL_TIMEOUT_S
    status_mod.KQL_TIMEOUT_S = 0.05
    try:
        world = _StWorld()
        sources = world.sources()
        sources.kusto = lambda q: time.sleep(1)
        kql = status_mod.collect(sources)["sections"]["kql"]
        assert kql["status"] == "down" and kql["error"] == "TimeoutError"
    finally:
        status_mod.KQL_TIMEOUT_S = original



def test_status_cron_parsing_and_sanitising():
    entries = status_mod.parse_cron(ST_CRON, "/etc/cron.d/axioma-flat")
    assert [e["schedule"] for e in entries] == ["*/5 * * * *", "* * * * *"]
    assert all(e["user"] == "root" for e in entries)
    hostile = [
        "cd /root/app && set -a && . /root/app/.env && set +a && PASSWORD=hunter2hunter2 timeout 30 "
        "nice -n 5 /root/app/venv/bin/python3 -u /root/app/webapp/export_flat.py --password hunter2hunter2 "
        f"--token={ST_SECRET} --db /root/app/data/axioma.db > /tmp/x.log 2>&1",
        "source /home/me/.env; sudo -u axioma env API_KEY=abc123abc123 bash /root/run.sh --opt 1 | tee -a /root/l",
        "flock -w 5 /run/lock/x runuser -u axioma -- /usr/bin/python3 export_flat.py --dotenv /root/app/.env",
    ]
    for raw in entries + [{"command": h} for h in hostile]:
        command, runs_as = status_mod.sanitize_command(raw["command"])
        for bad in (".env", "set -a", "/root", "hunter2", "PASSWORD", ST_SECRET, "abc123abc123", "flock",
                    "runuser", ">>", "2>&1", "/home/"):
            assert bad not in command, (bad, command)
        assert command
    assert status_mod.sanitize_command(entries[0]["command"]) == ("export_flat.py --recent 3", "axioma")
    assert status_mod.sanitize_command(hostile[0])[0].startswith("export_flat.py --password <redacted>")
    assert status_mod.sanitize_command(hostile[1])[1] == "axioma"
    assert status_mod.job_for(entries[1]["command"]).table == "metrics_1m"
    assert status_mod.job_for(entries[0]["command"]).table == "metrics_5m"
    assert status_mod.parse_cron("0 * * * * root /usr/bin/certbot renew\n", "x") == []
    user = status_mod.parse_cron("@reboot /usr/bin/ctrader-thing --x\n", "spool", system=False)
    assert user[0]["schedule"] == "@reboot" and user[0]["user"] is None


def test_status_cron_freshness_boundaries():
    five, one = status_mod.CRON_JOBS
    f = status_mod.classify_freshness
    assert [f(a, five)[0] for a in (600, 601, 1200, 1201)] == ["ok", "warn", "warn", "down"]
    assert [f(a, one)[0] for a in (180, 181, 600, 601)] == ["ok", "warn", "warn", "down"]
    assert f(None, five)[0] == "down"
    # listed in cron.d but the table is stale -> down
    world = _StWorld()
    world.table_age["metrics_1m"] = 900.0
    jobs = _st_by_name(_st_collect(world)["sections"]["cron"]["jobs"])
    assert jobs["metrics_1m"]["status"] == "down" and jobs["metrics_5m"]["status"] == "ok"
    # job missing from cron -> n/a (does not count against overall)
    world = _StWorld()
    world.files["/etc/cron.d/axioma-flat"] = "\n".join(ST_CRON.splitlines()[:-1])
    payload = _st_collect(world)
    jobs = _st_by_name(payload["sections"]["cron"]["jobs"])
    assert jobs["metrics_1m"]["status"] == "n/a" and "not scheduled" in jobs["metrics_1m"]["detail"]
    assert payload["overall"] == "ok"
    # cron.service not running -> jobs down
    world = _StWorld()
    world.units["cron.service"] = _st_block("cron.service", active="inactive", sub="dead", since=None)
    cron = _st_collect(world)["sections"]["cron"]
    assert cron["status"] == "down" and all(j["status"] == "down" for j in cron["jobs"])


def test_status_autotrader_switches_and_journal():
    world = _StWorld()
    world.exists = {f"{ST_BOT}/state/KILL"}
    bot = _st_collect(world)["sections"]["autotraders"][0]
    assert bot["status"] == "down" and "KILL" in bot["detail"] and bot["kill_file"] is True
    world = _StWorld()
    world.exists = {f"{ST_BOT}/state/PAUSE"}
    world.bot["gate"] = [((ST_NOW - 60) * 1000, "data_gate", 41, f"ok -> kql_stale watermark {ST_SECRET}")]
    bot = _st_collect(world)["sections"]["autotraders"][0]
    assert bot["status"] == "warn" and "PAUSE" in bot["detail"] and "kql_stale" in bot["detail"]
    assert bot["last_data_event"]["summary"] == "ok -> kql_stale"
    world = _StWorld()
    world.bot["last"] = [((ST_NOW - 3 * 300 - 61) * 1000, 0, "none")]
    world.bot["gate"] = [((ST_NOW - 50) * 1000, "kql_error", None, f"slot 12:00: 3 attempts: {ST_SECRET}")]
    bot = _st_collect(world)["sections"]["autotraders"][0]
    assert bot["status"] == "warn" and "no decision" in bot["detail"]
    assert bot["last_data_event"]["summary"] == "slot 12:00: 3 attempts"
    world = _StWorld()                         # questdb_binance instance (ax5m-bn): qdb_error is shown the same way
    world.bot["gate"] = [((ST_NOW - 50) * 1000, "qdb_error", None, f"slot 12:00: 4 attempts: {ST_SECRET}")]
    bot = _st_collect(world)["sections"]["autotraders"][0]
    assert bot["last_data_event"]["summary"] == "slot 12:00: 4 attempts" and "qdb_error" in bot["detail"]
    world = _StWorld()
    world.bot_error = sqlite3.OperationalError("unable to open database file")
    bot = _st_collect(world)["sections"]["autotraders"][0]
    assert bot["open_positions"] == "not readable" and bot["journal"] == "not readable"
    assert bot["status"] == "ok"


def test_status_failing_section_is_unknown_and_endpoint_still_200():
    world = _StWorld()
    with mock.patch.object(status_mod, "collectors_section", side_effect=RuntimeError(ST_SECRET)):
        payload = _st_collect(world)
    assert payload["sections"]["collectors"] == [
        {"name": "collectors", "status": "unknown", "detail": "check failed: RuntimeError"}]
    assert payload["overall"] == "warn" and ST_SECRET not in _json.dumps(payload)
    # systemctl itself failing: unit sections unknown, KQL still checked
    world = _StWorld()
    world.run = mock.Mock(side_effect=status_mod.CommandError("systemctl exited 1"))
    payload = status_mod.collect(world.sources())
    s = payload["sections"]
    assert s["units"][0]["status"] == "unknown" and s["cron"]["status"] == "unknown"
    assert s["kql"]["status"] == "ok" and payload["overall"] == "warn"
    # the endpoint never 500s, even when the collection blows up
    with _gated() as client, \
            mock.patch.object(app_module, "_status_cache", status_mod.StatusCache()), \
            mock.patch.object(status_mod, "collect", side_effect=RuntimeError(ST_SECRET)):
        assert _login(client).status_code == 200
        r = client.get("/api/status")
        assert r.status_code == 200 and r.json["overall"] == "warn"
        assert ST_SECRET.encode() not in r.data


def test_status_cache_runs_the_collection_once():
    clock = [100.0]
    cache = status_mod.StatusCache(ttl=10, clock=lambda: clock[0])
    calls = []
    build = lambda: calls.append(1) or {"n": len(calls)}  # noqa: E731
    assert cache.get(build) == {"n": 1}
    clock[0] = 109.9
    assert cache.get(build) == {"n": 1} and len(calls) == 1
    clock[0] = 110.0
    assert cache.get(build) == {"n": 2} and len(calls) == 2
    world = _StWorld()
    with _gated() as client, \
            mock.patch.object(app_module, "_status_cache", status_mod.StatusCache()), \
            mock.patch.object(app_module, "_collect_status",
                              side_effect=lambda: status_mod.collect(world.sources())) as collect:
        assert _login(client).status_code == 200
        assert client.get("/api/status").status_code == 200
        assert client.get("/api/status").status_code == 200
        assert collect.call_count == 1


def test_status_payload_never_contains_secrets():
    world = _StWorld()
    world.env_dir = ["icmarketssc-48664595-XAUUSD.env"]
    world.files["/etc/cron.d/axioma-flat"] = ST_CRON + (
        f"*/2 * * * * root TOKEN={ST_SECRET} /root/axioma-analytics/venv/bin/python /root/x/ctrader_tool.py "
        f"--password {ST_SECRET} --key={ST_SECRET}\n")
    world.bot["gate"] = [((ST_NOW - 10) * 1000, "kql_error", None, f"slot x: 2 attempts: {ST_SECRET}")]
    text = _json.dumps(_st_collect(world))
    assert ST_SECRET not in text
    assert ".venv" not in text and "--exec" not in text and "argv" not in text
    assert ".env" not in text.replace("icmarketssc-48664595-XAUUSD", "")
    assert not any("ctrader-collector/" in p for p in world.read_paths)
    # scrub() removes known secret values anywhere, as a last line of defence
    scrubbed = status_mod.scrub({"a": [f"x{ST_SECRET}y"], "b": {"c": ST_SECRET}}, [ST_SECRET, "", "abc"])
    assert ST_SECRET not in _json.dumps(scrubbed) and scrubbed["b"]["c"] == "[redacted]"


def test_status_routes_are_behind_the_login_wall():
    world = _StWorld()
    with _gated() as client, \
            mock.patch.object(app_module, "_status_cache", status_mod.StatusCache()), \
            mock.patch.object(app_module, "_collect_status",
                              side_effect=lambda: status_mod.collect(world.sources())) as collect:
        r = client.get("/api/status")
        assert r.status_code == 401 and r.json == {"error": "login required"}
        assert collect.call_count == 0
        assert "/status" not in app_module.PUBLIC_PATHS and "/api/status" not in app_module.PUBLIC_PATHS
        assert _login(client).status_code == 200
        # the page moved to the admin app: the web app no longer serves /status
        assert client.get("/status").status_code == 404
        api = client.get("/api/status")
        assert api.status_code == 200 and api.json["overall"] == "ok"
        assert api.headers["Cache-Control"] == "no-store"
        assert client.post("/api/status").status_code == 405


def test_status_api_proxy_secret_and_loopback():
    """The admin app reads /api/status without a session, but only from 127.0.0.1,
    without X-Forwarded-For and with the right X-Status-Proxy secret."""
    world = _StWorld()
    with tempfile.TemporaryDirectory() as tmp:
        key = os.path.join(tmp, "status_proxy.key")
        with open(key, "w") as handle:
            handle.write("proxy-secret-xyz\n")
        with _gated() as client, \
                mock.patch.object(app_module, "STATUS_PROXY_KEY_FILE", key), \
                mock.patch.object(app_module, "_status_cache", status_mod.StatusCache()), \
                mock.patch.object(app_module, "_collect_status",
                                  side_effect=lambda: status_mod.collect(world.sources())):
            good = {"X-Status-Proxy": "proxy-secret-xyz"}
            loop = {"REMOTE_ADDR": "127.0.0.1"}
            assert client.get("/api/status", headers=good, environ_overrides=loop).status_code == 200
            assert client.get("/api/status", environ_overrides=loop).status_code == 401
            bad = {"X-Status-Proxy": "nope"}
            assert client.get("/api/status", headers=bad, environ_overrides=loop).status_code == 401
            far = {"REMOTE_ADDR": "203.0.113.9"}
            assert client.get("/api/status", headers=good, environ_overrides=far).status_code == 401
            fwd = dict(good, **{"X-Forwarded-For": "203.0.113.9"})
            assert client.get("/api/status", headers=fwd, environ_overrides=loop).status_code == 401
            # the secret opens only /api/status
            assert client.get("/api/symbols", headers=good, environ_overrides=loop).status_code == 401
        # unreadable key file: the header is never accepted
        with _gated() as client, \
                mock.patch.object(app_module, "STATUS_PROXY_KEY_FILE", os.path.join(tmp, "missing.key")):
            r = client.get("/api/status", headers={"X-Status-Proxy": ""},
                           environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
            assert r.status_code == 401



def _pl(world):
    """The platform sections of a collection by section then item name."""
    s = status_mod.collect(world.sources())["sections"]
    return {k: _st_by_name(s[k]) for k in ("bus", "qdb_writer", "binance_collectors", "fabric_shipper",
                                           "qdb_retention", "fabric")}


def test_status_platform_healthy_world_items_and_reasons():
    pl = _pl(_StWorld())
    bus = pl["bus"]
    assert bus["nats"]["status"] == "ok"
    assert bus["stream MD_BINANCE"]["status"] == "ok" and round(bus["stream MD_BINANCE"]["oldest_age_s"]) == 36000
    assert "20.0 GB of 150.0 GB (13%)" in bus["stream MD_BINANCE"]["detail"] and "oldest 9h 59m" in bus["stream MD_BINANCE"]["detail"]
    assert bus["consumer MD_BINANCE/fabric_shipper"]["status"] == "ok"      # 20000 in flight but floor moved 30 s ago
    assert bus["consumer OPS/qdb_writer"]["detail"] == "caught up"
    assert bus["stream MD_CTRADER"]["status"] == "n/a" and bus["stream MD_CTRADER"]["detail"] == "no messages yet"
    assert "consumer MD_CTRADER/es_forwarder" not in bus                    # retired 2026-11-23, never reported
    assert not any("gbXo33XD" in name for name in bus)                      # ephemeral consumers are ignored
    w = pl["qdb_writer"]
    assert w["dataplane-qdb-writer.service"]["status"] == "ok"
    assert w["visibility"]["status"] == "ok" and w["visibility"]["probes"] == 5 and w["visibility"]["p99_ms"] < 500
    assert w["gaps"]["status"] == "ok" and w["gaps"]["gaps"] == 0
    cols = pl["binance_collectors"]
    assert set(cols) == {"XAUUSDT", "BTCUSDT"} and cols["XAUUSDT"]["status"] == "ok"
    assert round(cols["XAUUSDT"]["last_row_age_s"]) == 1
    assert pl["fabric_shipper"]["ship offset (MD_BINANCE)"]["status"] == "ok"
    ret = pl["qdb_retention"]
    assert set(ret) == {"bn_book_ticker", "bn_agg_trade", "ct_depth", "dp_gap"}      # no _v2, at_* or ct_backfill_log
    assert ret["bn_book_ticker"]["status"] == "ok" and ret["dp_gap"]["status"] == "n/a"
    assert ret["bn_book_ticker"]["oldest_age_s"] == 20 * 3600
    fab = pl["fabric"]["last shipped event (MD_BINANCE)"]
    assert fab["status"] == "ok" and fab["data_age_s"] == 45 and "last load 30s ago" in fab["detail"]


def test_status_bus_bytes_and_consumer_thresholds():
    world = _StWorld()
    gb = 2 ** 30
    world.platform.streams["MD_BINANCE"]["bytes"] = 76 * gb          # > 50% of 150 GB
    assert _pl(world)["bus"]["stream MD_BINANCE"]["status"] == "warn"
    world.platform.streams["MD_BINANCE"]["bytes"] = 125 * gb         # > 80%
    item_ = _pl(world)["bus"]["stream MD_BINANCE"]
    assert item_["status"] == "down" and "discarded" in item_["detail"]
    cons = world.platform.streams["MD_BINANCE"]["consumers"]
    cons["qdb_writer"] = (500, 0, 61)                                # writer limit: warn 60 s, down 300 s
    assert _pl(world)["bus"]["consumer MD_BINANCE/qdb_writer"]["status"] == "warn"
    cons["qdb_writer"] = (500, 0, 301)
    assert _pl(world)["bus"]["consumer MD_BINANCE/qdb_writer"]["status"] == "down"
    cons["qdb_writer"] = (0, 0, 9999)                                # nothing pending: age is irrelevant
    assert _pl(world)["bus"]["consumer MD_BINANCE/qdb_writer"]["status"] == "ok"
    cons["fabric_shipper"] = (10, 0, 901)                            # shipper limit: warn 15 min, down 2 h
    assert _pl(world)["bus"]["consumer MD_BINANCE/fabric_shipper"]["status"] == "warn"
    cons["fabric_shipper"] = (10, 0, 7201)
    assert _pl(world)["bus"]["consumer MD_BINANCE/fabric_shipper"]["status"] == "down"
    # a consumer that never acked is judged by how long the stream's oldest message has waited
    cons["fabric_shipper"] = (10, 0, None)
    world.platform.streams["MD_BINANCE"]["age"] = 30
    assert _pl(world)["bus"]["consumer MD_BINANCE/fabric_shipper"]["status"] == "ok"
    world.platform.streams["MD_BINANCE"]["age"] = 8000
    assert _pl(world)["bus"]["consumer MD_BINANCE/fabric_shipper"]["status"] == "down"


def test_status_bus_down_and_unwired():
    world = _StWorld()
    world.platform.bus_error = OSError("refused")
    payload = status_mod.collect(world.sources())
    bus = payload["sections"]["bus"]
    assert len(bus) == 1 and bus[0]["status"] == "down" and "bus unreachable (OSError)" in bus[0]["detail"]
    assert payload["overall"] == "down"
    world = _StWorld()
    world.platform.health = {"status": "unavailable"}
    assert _pl(world)["bus"]["nats"]["status"] == "down"
    sources = _StWorld().sources()
    sources = dataclasses.replace(sources, http_json=None, qdb=None, fabric=None)
    s = status_mod.collect(sources)["sections"]
    assert [i["status"] for i in s["bus"]] == ["n/a"]
    assert s["fabric"][0]["status"] == "n/a" and s["qdb_retention"][0]["status"] == "n/a"
    assert s["binance_collectors"][0]["status"] == "ok" or s["binance_collectors"][0]["status"] == "n/a"


def test_status_qdb_writer_visibility_gaps_and_unreachable():
    world = _StWorld()
    world.platform.visibility_ms = [10] * 90 + [800] * 10               # p99 800 ms
    v = _pl(world)["qdb_writer"]["visibility"]
    assert v["status"] == "warn" and "p99 800 ms (limit 500 ms)" in v["detail"]
    world.platform.visibility_ms = [10] * 90 + [9000] * 10
    assert _pl(world)["qdb_writer"]["visibility"]["status"] == "down"
    world.platform.visibility_ms = []
    v = _pl(world)["qdb_writer"]["visibility"]
    assert v["status"] == "warn" and "no probes" in v["detail"]
    world.platform.gaps = 3
    g = _pl(world)["qdb_writer"]["gaps"]
    assert g["status"] == "down" and "3 confirmed gap(s)" in g["detail"]
    world.units["dataplane-qdb-writer.service"] = _st_block("dataplane-qdb-writer.service", active="failed", sub="failed",
                                                             result="exit-code", code=1)
    assert _pl(world)["qdb_writer"]["dataplane-qdb-writer.service"]["status"] == "down"
    # QuestDB unreachable: every QuestDB-backed item is down, and it is asked once (not once per item)
    world = _StWorld()
    world.platform.qdb_error = OSError("refused")
    asked = []
    real = world.platform.qdb
    world.platform.qdb = lambda sql: (asked.append(sql), real(sql))[1]
    pl = _pl(world)
    assert pl["qdb_writer"]["visibility"]["status"] == "down" and pl["qdb_writer"]["gaps"]["status"] == "down"
    assert all(i["data_status"] == "down" for i in pl["binance_collectors"].values())
    assert pl["qdb_retention"]["questdb retention"]["status"] == "down"
    assert len(asked) == 1, asked


def test_status_bn_writer_optional_until_installed_then_a_unit_and_a_consumer():
    world = _StWorld()
    payload = status_mod.collect(world.sources())
    assert payload["overall"] == "ok"
    w = _st_by_name(payload["sections"]["qdb_writer"])
    bn = w["dataplane-bn-writer.service"]
    assert bn["status"] == "n/a" and "not installed" in bn["detail"]
    assert w["lag skips"]["status"] == "ok" and w["lag skips"]["skips"] == 0
    shows = [c for c in world.calls if c[1] == "show"]
    assert any("dataplane-bn-writer.service" in c for c in shows)
    # installed and running: a normal unit item; its durable MD_BINANCE/bn_writer is judged like qdb_writer
    world.units["dataplane-bn-writer.service"] = _st_block("dataplane-bn-writer.service")
    world.platform.streams["MD_BINANCE"]["consumers"]["bn_writer"] = (0, 3, 0.2)
    pl = _pl(world)
    assert pl["qdb_writer"]["dataplane-bn-writer.service"]["status"] == "ok"
    assert pl["bus"]["consumer MD_BINANCE/bn_writer"]["status"] == "ok"
    world.platform.streams["MD_BINANCE"]["consumers"]["bn_writer"] = (900_000, 0, 301)
    assert pl and _pl(world)["bus"]["consumer MD_BINANCE/bn_writer"]["status"] == "down"
    world.units["dataplane-bn-writer.service"] = _st_block("dataplane-bn-writer.service", active="failed", sub="failed",
                                                            result="exit-code", code=1)
    assert _pl(world)["qdb_writer"]["dataplane-bn-writer.service"]["status"] == "down"


def test_status_ct_writer_optional_until_installed_then_a_unit_and_a_consumer():
    assert "ct_writer" in status_mod.BUS_CONSUMERS and "dataplane-ct-writer.service" in status_mod.PLATFORM_UNITS
    world = _StWorld()
    payload = status_mod.collect(world.sources())
    assert payload["overall"] == "ok"
    ct = _st_by_name(payload["sections"]["qdb_writer"])["dataplane-ct-writer.service"]
    assert ct["status"] == "n/a" and "not installed" in ct["detail"]
    assert any("dataplane-ct-writer.service" in c for c in world.calls if c[1] == "show")
    # installed and running: a normal unit item; its durable MD_CTRADER/ct_writer is judged like bn_writer
    world.units["dataplane-ct-writer.service"] = _st_block("dataplane-ct-writer.service")
    world.platform.streams["MD_CTRADER"].update(bytes=2 ** 20, messages=1000, age=3600)     # a stream with data
    world.platform.streams["MD_CTRADER"]["consumers"]["ct_writer"] = (0, 3, 0.2)
    pl = _pl(world)
    assert pl["qdb_writer"]["dataplane-ct-writer.service"]["status"] == "ok"
    assert pl["bus"]["consumer MD_CTRADER/ct_writer"]["status"] == "ok"
    world.platform.streams["MD_CTRADER"]["consumers"]["ct_writer"] = (900_000, 0, 301)
    assert _pl(world)["bus"]["consumer MD_CTRADER/ct_writer"]["status"] == "down"


def test_status_lag_skips_warn_and_are_not_counted_as_gaps():
    world = _StWorld()
    world.platform.lag_skips, world.platform.lag_skipped = 2, 1_234_567
    w = _pl(world)["qdb_writer"]
    assert w["gaps"]["status"] == "ok"                       # the gaps query leaves src lagskip:* out
    ls = w["lag skips"]
    assert ls["status"] == "warn" and ls["skips"] == 2 and ls["skipped_msgs"] == 1_234_567
    assert "2 lag-cap skip(s) in 24 h, 1,234,567 messages not written" in ls["detail"]
    payload = status_mod.collect(world.sources())
    assert payload["overall"] == "warn"


def test_status_binance_collector_freshness_and_units():
    world = _StWorld()
    cols = lambda: _pl(world)["binance_collectors"]  # noqa: E731
    world.platform.ticker_age["XAUUSDT"] = 29
    assert cols()["XAUUSDT"]["status"] == "ok"
    world.platform.ticker_age["XAUUSDT"] = 31
    assert cols()["XAUUSDT"]["status"] == "warn"
    world.platform.ticker_age["XAUUSDT"] = 121
    assert cols()["XAUUSDT"]["status"] == "down"
    world.platform.ticker_age["XAUUSDT"] = None            # no row in 30 min
    c = cols()["XAUUSDT"]
    assert c["status"] == "down" and "no bn_book_ticker row in the last 30 min" in c["detail"]
    world.platform.ticker_age["XAUUSDT"] = 1
    world.units["binance-collector@BTCUSDT.service"] = _st_block(
        "binance-collector@BTCUSDT.service", active="failed", sub="failed", result="exit-code", code=1)
    assert cols()["BTCUSDT"]["status"] == "down"
    world.units["binance-collector@BTCUSDT.service"] = _st_block(
        "binance-collector@BTCUSDT.service", active="inactive", sub="dead", enabled="disabled")
    assert cols()["BTCUSDT"]["status"] == "n/a"


def test_status_fabric_checks_degrade_without_credentials():
    world = _StWorld()
    world.platform.fabric_error = status_mod.FabricUnavailable("no credentials in the service environment")
    payload = status_mod.collect(world.sources())
    s = payload["sections"]
    off = _st_by_name(s["fabric_shipper"])["ship offset (MD_BINANCE)"]
    assert off["status"] == "n/a" and off["detail"] == "n/a (no credentials in the service environment)"
    assert s["fabric"][0]["status"] == "n/a"
    assert payload["overall"] == "ok"
    # a real failure is `unknown` with the class name only
    world.platform.fabric_error = RuntimeError(ST_SECRET)
    payload = status_mod.collect(world.sources())
    assert _st_by_name(payload["sections"]["fabric_shipper"])["ship offset (MD_BINANCE)"]["detail"] == \
        "Fabric query failed (RuntimeError)"
    assert ST_SECRET not in _json.dumps(payload)
    world.platform.fabric_error = TimeoutError("no answer in 12 s")
    assert _pl(world)["fabric"]["last shipped event (MD_BINANCE)"]["status"] == "unknown"


def test_status_fabric_shipper_and_lag_boundaries():
    world = _StWorld()
    off = lambda: _pl(world)["fabric_shipper"]["ship offset (MD_BINANCE)"]  # noqa: E731
    world.platform.offset["updated_age_s"] = 299
    assert off()["status"] == "ok"
    world.platform.offset["updated_age_s"] = 301
    assert off()["status"] == "warn" and "limit 5m" in off()["detail"]
    world.platform.offset["updated_age_s"] = 7300
    assert off()["status"] == "down"
    world.platform.offset = None
    assert off()["status"] == "warn" and _pl(world)["fabric"]["last shipped event (MD_BINANCE)"]["status"] == "warn"
    world.platform.offset = {"updated_age_s": 10, "data_age_s": 901, "rows": 1, "last_ts": "x"}
    assert _pl(world)["fabric"]["last shipped event (MD_BINANCE)"]["status"] == "warn"
    world.platform.offset["data_age_s"] = 7300
    assert _pl(world)["fabric"]["last shipped event (MD_BINANCE)"]["status"] == "down"


def test_status_retention_reports_age_and_enforcement_flag():
    world = _StWorld()
    world.platform.partitions["bn_agg_trade"] = 51 * 3600
    assert status_mod.RETENTION_ENFORCED                 # P9 done 2026-11-21
    assert _pl(world)["qdb_retention"]["bn_agg_trade"]["status"] == "warn"
    with mock.patch.object(status_mod, "RETENTION_ENFORCED", False):
        ret = _pl(world)["qdb_retention"]["bn_agg_trade"]
        assert ret["status"] == "n/a" and "2d 3h" in ret["detail"] and "not enforced" in ret["detail"]


def test_status_platform_sources_are_loopback_only_and_cached():
    for bad in ("http://example.com/x", "https://127.0.0.1:8222/", "file:///etc/passwd", "http://127.0.0.1.evil.com/"):
        try:
            status_mod.http_json(bad)
        except status_mod.CommandError:
            pass
        else:
            raise AssertionError(bad)
    calls, clock = [], [0.0]

    def flaky(arg):
        calls.append(arg)
        if arg == "boom":
            raise OSError("x")
        return arg.upper()

    cached = status_mod.TtlCache(flaky, 60.0, clock=lambda: clock[0])
    assert cached("a") == "A" and cached("a") == "A" and calls == ["a"]
    for _ in range(2):
        try:
            cached("boom")
        except OSError:
            pass
    assert calls == ["a", "boom"]                   # a failure is cached too
    clock[0] = 61.0
    assert cached("a") == "A" and calls == ["a", "boom", "a"]
    # no credentials in the environment -> FabricUnavailable (n/a), never a connection attempt
    sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from tools.fabric_sink import config as fabric_config
    with mock.patch.object(fabric_config, "load_config", side_effect=fabric_config.ConfigError("missing")):
        try:
            status_mod.fabric_query("SELECT 1")
        except status_mod.FabricUnavailable as exc:
            assert "no credentials" in str(exc)
        else:
            raise AssertionError("expected FabricUnavailable")


def test_status_rollup_rules():
    assert status_mod.rollup(["ok", "n/a"]) == "ok"
    assert status_mod.rollup(["ok", "unknown"]) == "warn"
    assert status_mod.rollup(["warn", "down", "unknown"]) == "down"
    assert status_mod.rollup([]) == "ok"



# --- The Fabric SQL mirror ----------------------------------------------------
#
# These stay offline: the ODBC connection is faked, so the suite runs on a box
# with no SQL target and no login. What is worth pinning down is the *statement*
# the mirror builds - in particular that the merge is keyed on the natural
# triple rather than the reusable local `id`, and that a login failure surfaces
# the administrator's grant rather than a bare ODBC error.

def _sql_cfg(server="sql.example.com", database="meta"):
    return dataclasses.replace(
        app_module.cfg, sql_server=server, sql_database=database,
        sql_schema="dbo", sql_table="vap_run",
    )


class FakeCursor:
    """Records executed statements and replays canned results.

    `rowcounts` are the values `@@ROWCOUNT` should report, consumed one per
    MERGE - 1 for an inserted row, 2 for an updated one.
    """

    def __init__(self, conn):
        self._conn = conn
        self.rowcount = -1
        self._result = None

    def execute(self, sql, params=None):
        self._conn.statements.append((sql, params))
        self.rowcount = self._conn.rowcounts.pop(0) if self._conn.rowcounts else 1
        self._result = (self.rowcount,)
        return self

    def fetchone(self):
        return self._result

    def fetchall(self):
        return []

    def close(self):
        pass


class FakeConnection:
    def __init__(self, rowcounts=None):
        self.statements = []
        self.rowcounts = list(rowcounts or [])
        self.commits = 0

    def execute(self, sql, params=None):
        return FakeCursor(self).execute(sql, params)

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def close(self):
        pass


def test_sql_mirror_merge_is_keyed_on_the_natural_triple():
    """The local `id` is AUTOINCREMENT and reused after a prune, so it must
    never be the merge key - the (symbol, window, as_of) triple must be."""
    conn = FakeConnection(rowcounts=[1])
    cfg = _sql_cfg()

    inserted, updated = sql_mirror.upsert_runs(
        conn, cfg, [(1, "136", 60, "2026-11-06T10:00:00+00:00", "2026-11-06T10:00:01+00:00",
                     100.0, 99.0, 101.0, 500.0, "[]")]
    )
    merge, params = conn.statements[0]
    assert "MERGE [dbo].[vap_run]" in merge
    assert "SELECT @@ROWCOUNT;" in merge
    assert "t.[symbol_id] = s.[symbol_id]" in merge
    assert "t.[window_minutes] = s.[window_minutes]" in merge
    assert "t.[as_of] = s.[as_of]" in merge
    # The key must not include id.
    assert "t.[id] = s.[id]" not in merge.split("WHEN MATCHED")[0]
    # The insert reads the source alias, never a bare bracketed column list.
    assert "VALUES (s.[id], s.[symbol_id]" in merge
    assert inserted == 1 and updated == 0


def test_sql_mirror_upsert_rowcount_classification():
    """A MERGE reports 1 for an insert and 2 for an update."""
    conn = FakeConnection(rowcounts=[2, 2, 1])
    rows = [(i, "136", 60, f"2026-11-06T10:0{i}:00+00:00", "x", 1.0, 1.0, 1.0, 1.0, "[]")
            for i in range(3)]
    inserted, updated = sql_mirror.upsert_runs(conn, _sql_cfg(), rows)
    assert updated == 2 and inserted == 1


def test_sql_mirror_empty_write_is_a_noop():
    conn = FakeConnection()
    assert sql_mirror.upsert_runs(conn, _sql_cfg(), []) == (0, 0)
    assert conn.statements == []


def test_sql_mirror_read_runs_preserves_column_order():
    """`read_runs` must select COLUMNS in the same order the DDL declares, so
    the tuples it hands the MERGE line up with the parameter list."""
    conn = FakeConnection()
    calls = []
    def capture(sql, params=None):
        calls.append(sql)
        return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
    conn.execute = capture
    sql_mirror.read_runs(conn)
    sql = calls[0]
    assert "FROM vap_run" in sql
    # Order matters: id first, and the key triple present.
    positions = [sql.index(name) for name in sql_mirror.COLUMNS]
    assert positions == sorted(positions)
    for name in sql_mirror.KEY_COLUMNS:
        assert name in sql


# --- Daily trade analytics (/analytics/, /api/analytics) ---------------------------

def _day_report(instance, day, trades=1):
    return {"schema_version": 1, "meta": {"instance": instance, "date": day, "partial": False},
            "summary": {"trades": trades}}


def _reports_dir(instances=("ax5m", "ax1m"), days=("2026-11-17", "2026-11-18")):
    """A reports dir like `autotrade trades-report` writes, plus a file outside it that must never be served."""
    root = pathlib.Path(tempfile.mkdtemp(prefix="axioma-reports-"))
    base = root / "reports"
    for name in instances:
        (base / name).mkdir(parents=True)
        for day in days:
            (base / name / f"{day}.json").write_text(_json.dumps(_day_report(name, day)))
        (base / name / "index.json").write_text(_json.dumps(
            {"schema_version": 1, "instance": name, "days": [{"date": d, "trades": 1} for d in days]}))
    (root / "secret.json").write_text('{"secret": "OUTSIDE-THE-REPORTS-DIR"}')
    (base / "stray.txt").write_text("not an instance")
    return base


def _with_reports(cfg, base):
    return dataclasses.replace(cfg, analytics_dir=str(base))


def test_analytics_routes_are_behind_the_login_wall():
    base = _reports_dir()
    with _gated() as client, mock.patch.object(app_module, "cfg", _with_reports(app_module.cfg, base)):
        r = client.get("/analytics/")
        assert r.status_code == 302 and r.headers["Location"].endswith("/login?next=%2Fanalytics%2F")
        assert client.get("/analytics").status_code in (301, 302, 308)
        for url in ("/api/analytics", "/api/analytics/ax5m/2026-11-18"):
            r = client.get(url)
            assert r.status_code == 401 and r.json == {"error": "login required"}, url
        for path in ("/analytics/", "/api/analytics", "/analytics"):
            assert path not in app_module.PUBLIC_PATHS
        assert _login(client).status_code == 200
        page = client.get("/analytics/")
        assert page.status_code == 200 and b"TRADE ANALYTICS" in page.data
        assert page.headers["Cache-Control"] == "no-store"
        assert client.get("/api/analytics").status_code == 200
        assert client.get("/api/analytics/ax5m/2026-11-18").status_code == 200


def test_analytics_page_is_self_contained():
    html = (pathlib.Path(app_module.STATIC_DIR) / "analytics.html").read_text()
    assert "<script src" not in html and "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in html and "@import" not in html and "/api/analytics" in html


def test_analytics_listing_and_day_fetch():
    base = _reports_dir()
    with mock.patch.object(app_module, "cfg", _with_reports(app_module.cfg, base)):
        client = app_module.app.test_client()
        r = client.get("/api/analytics")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        assert [i["name"] for i in r.json["instances"]] == ["ax1m", "ax5m"]            # stray.txt is not an instance
        assert r.json["instances"][1]["index"]["days"][0] == {"date": "2026-11-17", "trades": 1}
        r = client.get("/api/analytics/ax1m/2026-11-18")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        assert r.json["meta"]["instance"] == "ax1m" and r.json["meta"]["date"] == "2026-11-18"
        r = client.get("/api/analytics/ax1m/2026-11-19")                                # well-formed, not written
        assert r.status_code == 404 and r.headers["Cache-Control"] == "no-store"
        assert client.get("/api/analytics/ax9m/2026-11-18").status_code == 404          # no such instance directory
        assert client.post("/api/analytics").status_code == 405                         # read-only
        (base / "ax1m" / "index.json").unlink()                                         # an instance without an index
        inst = {i["name"]: i for i in client.get("/api/analytics").json["instances"]}
        assert inst["ax1m"]["index"] is None and inst["ax1m"]["error"] and inst["ax5m"]["index"]


def test_analytics_rejects_traversal_and_bad_names():
    base = _reports_dir()
    outside = base.parent / "secret.json"
    (base / "ax5m" / "2026-11-20.json").symlink_to(outside)                             # a symlink out of the dir
    elsewhere = pathlib.Path(tempfile.mkdtemp(prefix="axioma-elsewhere-"))
    (elsewhere / "2026-11-18.json").write_text('{"secret": "OUTSIDE-THE-REPORTS-DIR"}')
    (base / "evil").symlink_to(elsewhere, target_is_directory=True)                     # an instance dir out of the dir
    urls = [
        "/api/analytics/../secret.json/2026-11-18", "/api/analytics/%2e%2e/2026-11-18", "/api/analytics/..%2fax5m/2026-11-18",
        "/api/analytics/ax5m/%2e%2e", "/api/analytics/ax5m/..%2f..%2fsecret", "/api/analytics/ax5m/2026-11-18.json",
        "/api/analytics/ax5m/2026-11-18%00", "/api/analytics/ax5m/..", "/api/analytics/./2026-11-18",
        "/api/analytics/%2Froot%2Fx/2026-11-18", "/api/analytics/ax5m/%2Froot", "/api/analytics/AX5M/2026-11-18",
        "/api/analytics/ax5m/2026-13-45", "/api/analytics/ax5m/2026-1-1", "/api/analytics/ax5m/20261118",
        "/api/analytics/ax5m/2026-11-18/extra", "/api/analytics/ax5m/index", "/api/analytics/ax5m/latest",
        "/api/analytics/" + "a" * 33 + "/2026-11-18", "/api/analytics/stray.txt/2026-11-18",
        "/api/analytics/ax5m/2026-11-20",                       # symlink to a file outside the reports dir
        "/api/analytics/evil/2026-11-18",                       # symlinked instance dir outside the reports dir
        "/api/analytics/ax5m%5C..%5C/2026-11-18", "/api/analytics/ax5m/%E2%80%A6",
    ]
    with mock.patch.object(app_module, "cfg", _with_reports(app_module.cfg, base)):
        client = app_module.app.test_client()
        for url in urls:
            r = client.get(url, follow_redirects=True)      # werkzeug may merge "//" first: the target must still fail
            assert r.status_code in (400, 404), (url, r.status_code)
            assert b"OUTSIDE-THE-REPORTS-DIR" not in r.data, url
        # an absolute path as the date or instance is rejected before any path is built
        assert client.get("/api/analytics//etc/passwd", follow_redirects=True).status_code in (400, 404)
    import trade_reports as tr
    for bad in ("../x", "/etc", "a/b", "", "A", "x" * 33, "a.b", None):
        try:
            tr.instance_index(str(base), bad)
        except tr.NotFound:
            pass
        else:
            raise AssertionError(bad)
    for bad in ("2026-02-30", "2026-11-18/../x", "x", "", None, "2026-11-18\n"):
        assert not tr.valid_day(bad), bad
    assert tr.valid_day("2026-11-18")


def test_analytics_empty_or_missing_reports_dir():
    empty = pathlib.Path(tempfile.mkdtemp(prefix="axioma-empty-reports-"))
    for base in (empty, empty / "does-not-exist"):
        with mock.patch.object(app_module, "cfg", _with_reports(app_module.cfg, base)):
            client = app_module.app.test_client()
            r = client.get("/api/analytics")
            assert r.status_code == 200 and r.json == {"instances": []}
            assert client.get("/api/analytics/ax5m/2026-11-18").status_code == 404
            page = client.get("/analytics/")
            assert page.status_code == 200 and b"No trade reports yet" in page.data


def test_analytics_dir_config_default_and_override():
    import config as config_module
    assert config_module.DEFAULT_ANALYTICS_DIR.endswith(os.path.join("ctrader_autotrade", "reports"))
    assert app_module.cfg.analytics_dir == (os.environ.get("ANALYTICS_DIR", "").strip()
                                            or config_module.DEFAULT_ANALYTICS_DIR)


def _trades_cron():
    path = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "axioma-trades-report.cron"
    return path.read_text()


class _StReportsWorld(_StWorld):
    """The healthy world plus the trades-report cron file and a reports dir {instance: [file names]}."""

    def __init__(self, reports=None, installed=True):
        super().__init__()
        self.reports = {"ax5m": ["2026-11-18.json", "index.json"], "ax1m": ["2026-11-17.json", "index.json"]} \
            if reports is None else reports
        if installed:
            self.files["/etc/cron.d/axioma-trades-report"] = _trades_cron()
        for inst in ("ax5m", "ax1m"):
            self.files[f"/var/log/axioma/trades-report-{inst}.log"] = "trades-report: wrote 1 day(s)\n"
            self.mtimes[f"/var/log/axioma/trades-report-{inst}.log"] = ST_NOW - 43000

    def listdir(self, path):
        if path == "/etc/cron.d":
            return ["axioma-flat", "axioma-trades-report", ".placeholder"]
        if path == "/reports" or path.startswith("/reports/"):
            if self.reports is None:
                raise FileNotFoundError(path)
            return list(self.reports) if path == "/reports" else list(self.reports[path.split("/")[2]])
        return super().listdir(path)

    def sources(self):
        src = super().sources()
        src.listdir = self.listdir
        src.paths.reports_dir = "/reports"
        return src


def _st_report_jobs(world):
    payload = status_mod.collect(world.sources())
    jobs = {j["name"]: j for j in payload["sections"]["cron"]["jobs"] if j["name"].startswith("trades-report")}
    return payload, jobs


def test_status_cron_lists_the_trades_report_jobs():
    payload, jobs = _st_report_jobs(_StReportsWorld())
    assert set(jobs) == {"trades-report ax5m", "trades-report ax1m"}
    five, one = jobs["trades-report ax5m"], jobs["trades-report ax1m"]
    assert five["status"] == "ok" and five["latest_report"] == "2026-11-18" and five["report_age_days"] == 0
    assert one["status"] == "ok" and one["latest_report"] == "2026-11-17" and one["report_age_days"] == 1
    assert "yesterday" in one["detail"] and five["schedule"] == "20 0 * * *" and five["user"] == "root"
    assert five["command"] == "autotrade --config config.toml trades-report --last-day"
    assert one["command"] == "autotrade --config config.1m.toml trades-report --last-day"
    assert five["log"] == "trades-report-ax5m.log" and one["log"] == "trades-report-ax1m.log"
    assert payload["overall"] == "ok"
    text = _json.dumps(payload)
    assert ".venv" not in text and "/var/log" not in text
    # the existing export jobs are untouched
    cron_jobs = _st_by_name(payload["sections"]["cron"]["jobs"])
    assert cron_jobs["metrics_5m"]["status"] == "ok" and cron_jobs["metrics_1m"]["status"] == "ok"


def test_status_trades_report_freshness_boundaries():
    c = status_mod.classify_report_age
    assert [c(a)[0] for a in (-1, 0, 1, 2, 3, 9)] == ["ok", "ok", "ok", "warn", "down", "down"]
    assert c(None)[0] == "warn"
    for newest, want in (("2026-11-18", "ok"), ("2026-11-17", "ok"), ("2026-11-16", "warn"), ("2026-11-15", "down")):
        world = _StReportsWorld({"ax5m": [f"{newest}.json", "2020-01-01.json", "index.json", "latest.json"],
                                 "ax1m": ["2026-11-18.json"]})
        payload, jobs = _st_report_jobs(world)
        assert jobs["trades-report ax5m"]["status"] == want, (newest, jobs["trades-report ax5m"])
        assert jobs["trades-report ax1m"]["status"] == "ok"
        assert payload["overall"] == {"ok": "ok", "warn": "warn", "down": "down"}[want]
    # no daily file yet (just installed): warn, not down
    payload, jobs = _st_report_jobs(_StReportsWorld({"ax5m": ["index.json"], "ax1m": []}))
    assert jobs["trades-report ax5m"]["status"] == "warn" and "no daily report" in jobs["trades-report ax1m"]["detail"]


def test_status_trades_report_not_installed_is_na_and_missing_dir_is_quiet():
    # reports exist but the cron file is not installed: n/a (does not count against overall)
    payload, jobs = _st_report_jobs(_StReportsWorld(installed=False))
    assert {j["status"] for j in jobs.values()} == {"n/a"} and len(jobs) == 2
    assert "not scheduled" in jobs["trades-report ax5m"]["detail"] and payload["overall"] == "ok"
    # no reports dir and no cron file: nothing to report on
    world = _StReportsWorld(installed=False)
    world.reports = None
    payload, jobs = _st_report_jobs(world)
    assert jobs == {} and payload["overall"] == "ok"
    world = _StReportsWorld()
    world.reports = None
    _, jobs = _st_report_jobs(world)                        # installed but the dir is not there yet: warn
    assert [j["status"] for j in jobs.values()] == ["warn", "warn"]
    # cron.service not running -> the jobs are down like the export jobs
    world = _StReportsWorld()
    world.units["cron.service"] = _st_block("cron.service", active="inactive", sub="dead", since=None)
    _, jobs = _st_report_jobs(world)
    assert {j["status"] for j in jobs.values()} == {"down"}
    assert status_mod.trades_report_instance("x >> /var/log/axioma/trades-report-ax1m.log") == "ax1m"
    assert status_mod.trades_report_instance("flock /run/lock/axioma-trades-ax5m.lock x") == "ax5m"
    assert status_mod.trades_report_instance("trades-report-../../x.log") is None


def test_sql_mirror_login_failure_names_the_grant():
    """An unprovisioned identity must produce the fix, not a raw ODBC error."""
    cfg = _sql_cfg()

    class Failing:
        def get_token(self, scope):
            return types.SimpleNamespace(token="fake")

    import pyodbc as real_pyodbc
    original = real_pyodbc.connect
    def boom(*a, **k):
        raise real_pyodbc.InterfaceError(
            "('28000', \"[28000] [Microsoft][ODBC Driver 18 for SQL Server]"
            "[SQL Server]Login failed for user ''. (18456) (SQLDriverConnect)\")"
        )
    real_pyodbc.connect = boom
    try:
        try:
            sql_mirror.connect(cfg, credential=Failing())
        except sql_mirror.SqlMirrorError as exc:
            text = str(exc)
            assert "CREATE USER [axiomavm01] FROM EXTERNAL PROVIDER" in text
            assert "db_datawriter" in text
            assert cfg.sql_database in text
        else:
            raise AssertionError("expected SqlMirrorError")
    finally:
        real_pyodbc.connect = original


def test_sql_mirror_ensure_table_creation_sql():
    """The mirror DDL keeps the JSON column textual and keys the table.

    `ensure_table` probes INFORMATION_SCHEMA and sys.indexes first; both probes
    must answer "missing" for the DDL to be emitted.
    """
    conn = FakeConnection()
    # fetchone() returning None == "not found", for the table and the index.
    emitted = []
    def capture(sql, params=None):
        emitted.append(sql)
        return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
    conn.execute = capture
    sql_mirror.ensure_table(conn, _sql_cfg())
    ddl = " ".join(emitted)
    assert "CREATE TABLE [dbo].[vap_run]" in ddl
    assert "[high_volume_nodes] NVARCHAR(MAX) NOT NULL" in ddl
    assert "[symbol_id] NVARCHAR(64) NOT NULL" in ddl
    assert "CREATE UNIQUE INDEX [IX_vap_run_key]" in ddl
    assert "ON [dbo].[vap_run] ([symbol_id], [window_minutes], [as_of])" in ddl


def test_sql_mirror_token_is_packed_for_attrs_before():
    """The token must be a length-prefixed UTF-16LE blob.

    pyodbc's `access_token=` keyword is silently ignored against Fabric SQL
    Database, so `connect` passes the token through `attrs_before` - which means
    the packing itself is load-bearing: a wrong length prefix, or a NUL
    terminator, and the server answers 18456.
    """
    import struct

    packed = sql_mirror._token_bytes("abc")
    encoded = "abc".encode("utf-16-le")
    assert isinstance(packed, bytes)
    assert packed[:4] == struct.pack("<I", len(encoded))
    assert packed[4:] == encoded
    # No NUL terminator.
    assert packed[-2:] != b"\x00\x00"


# --- The local symbol mapping snapshot ----------------------------------------
#
# `snapshot_symbols` reads dbo.symbols from Fabric and swaps the local
# `symbol_mapping` table. These stay offline: the read is faked, and the point
# worth pinning down is that the mapping is keyed on the (broker, account,
# symbol) triple and that a re-run replaces rather than appends.

def test_db_replace_symbol_mapping_is_keyed_on_the_triple():
    """The same symbol id on two accounts is two rows, never a collision."""
    conn = db_module.connect(":memory:")
    rows = [
        ("acgmarkets", "49208255", 136, "XAUUSD.pro", "Metals (Pro)"),
        ("icmarketssc", "48664595", 136, "GOLD", "Metals"),
    ]
    written = db_module.replace_symbol_mapping(conn, rows, captured_at="2026-11-09T00:00:00Z")
    assert written == 2
    got = db_module.load_symbol_mapping(conn)
    assert [(r["broker"], r["ctid_trader_account"], r["symbol_id"]) for r in got] == [
        ("acgmarkets", "49208255", 136),
        ("icmarketssc", "48664595", 136),
    ]
    assert all(r["captured_at"] == "2026-11-09T00:00:00Z" for r in got)
    # The broker's own labels collapse onto the canonical classes.
    assert [r["asset_class"] for r in got] == ["Commodities", "Commodities"]


def test_db_replace_symbol_mapping_replaces_not_appends():
    """A snapshot is a replace: re-running it must not accumulate old rows."""
    conn = db_module.connect(":memory:")
    db_module.replace_symbol_mapping(
        conn, [("acgmarkets", "49208255", 1, "EURUSD", "Forex (Spot)"),
               ("acgmarkets", "49208255", 2, "GBPUSD", "Forex (Spot)")])
    # The second pull saw only one of them (a symbol was delisted upstream).
    db_module.replace_symbol_mapping(
        conn, [("acgmarkets", "49208255", 1, "EURUSD", "Forex (Spot)")])
    got = db_module.load_symbol_mapping(conn)
    assert len(got) == 1 and got[0]["symbol_name"] == "EURUSD"


def test_db_symbol_mapping_can_be_narrowed_by_account():
    conn = db_module.connect(":memory:")
    db_module.replace_symbol_mapping(conn, [
        ("acgmarkets", "49208255", 1, "EURUSD", "Forex (Spot)"),
        ("icmarketssc", "48664595", 1, "EURUSD", "Forex"),
    ])
    got = db_module.load_symbol_mapping(conn, broker="icmarketssc")
    assert len(got) == 1 and got[0]["ctid_trader_account"] == "48664595"


def test_canonical_asset_class_maps_every_broker_label():
    """Every class the brokers actually ship lands on a canonical value.

    These are the real labels from `dbo.asset_classes`, across both brokers.
    """
    expected = {
        "Forex": "FX",
        "Forex (Pro)": "FX",
        "Forex (Raw)": "FX",
        "Forex (Spot)": "FX",
        "Indices": "Index",
        "Indices (Pro)": "Index",
        "Indices (Raw)": "Index",
        "Metals": "Commodities",
        "Metals (Pro)": "Commodities",
        "Metals (Raw)": "Commodities",
        "Oil": "Commodities",
        "Oil (Pro)": "Commodities",
        "Oil (Raw)": "Commodities",
        "Commodities": "Commodities",
        "Futures Commodities": "Commodities",
        "Cryptocurrencies": "Crypto",
        "EU Equities (CFDs)": "Equities",
        "US Equities (CFDs)": "Equities",
    }
    for label, want in expected.items():
        assert db_module.canonical_asset_class(label) == want, label


def test_canonical_asset_class_is_never_off_the_canonical_set():
    """Whatever the broker ships - known, unknown or absent - the answer is one
    of the five (or the explicit Other), never a raw broker label."""
    allowed = set(db_module.ASSET_CLASSES) | {db_module.ASSET_CLASS_UNKNOWN}
    for label in list(db_module.ASSET_CLASS_MAP) + [
        "Bonds", "Futures", "Whatever (Pro)", None, "", "  ",
    ]:
        assert db_module.canonical_asset_class(label) in allowed


def test_canonical_asset_class_leaves_bonds_and_missing_as_other():
    """Bonds and a symbol with no catalogue row have no home in the five."""
    assert db_module.canonical_asset_class("Bonds") == db_module.ASSET_CLASS_UNKNOWN
    assert db_module.canonical_asset_class("Futures") == db_module.ASSET_CLASS_UNKNOWN
    assert db_module.canonical_asset_class(None) == db_module.ASSET_CLASS_UNKNOWN


def test_standardize_symbol_strips_the_account_tier_only():
    """`.pro`/`.raw` are the account tier and come off; a real dot stays."""
    assert db_module.standardize_symbol("AUDCAD.pro") == "AUDCAD"
    assert db_module.standardize_symbol("AUDCAD.raw") == "AUDCAD"
    # Already-standard names are untouched.
    assert db_module.standardize_symbol("AUDCAD") == "AUDCAD"
    assert db_module.standardize_symbol("XAUUSD") == "XAUUSD"
    # A dot that is not a tier suffix is part of the contract, not the account:
    # a blanket rsplit('.') would mangle every one of these.
    for name in ("WTI_H6", "GCZ26_CFD", "Corn_H6", "VIX_F6"):
        assert db_module.standardize_symbol(name) == name
    # Only a trailing suffix is a tier; an interior "pro" is the instrument.
    assert db_module.standardize_symbol("PROTON") == "PROTON"


def test_db_standardized_name_is_derived_on_write():
    """The stored standardized_name is derived, not carried from the source."""
    conn = db_module.connect(":memory:")
    db_module.replace_symbol_mapping(conn, [
        ("acgmarkets", "49208255", 104, "AUDCAD.pro", "Forex (Pro)"),
        ("acgmarkets", "49208255", 204, "AUDCAD.raw", "Forex (Raw)"),
    ])
    got = db_module.load_symbol_mapping(conn)
    # Both tiers collapse to the same instrument.
    assert {r["standardized_name"] for r in got} == {"AUDCAD"}
    assert {r["symbol_name"] for r in got} == {"AUDCAD.pro", "AUDCAD.raw"}


def test_snapshot_symbols_reads_the_source_triple_in_order():
    """`read_symbols` selects the three key columns plus the name and class, in
    order, and normalises a NULL name to the empty string."""
    import snapshot_symbols

    calls = []
    def capture(sql, params=None):
        calls.append(sql)
        return types.SimpleNamespace(
            fetchall=lambda: [("acgmarkets", "49208255", 136, None, "Metals (Pro)")])
    conn = types.SimpleNamespace(execute=capture)
    rows = snapshot_symbols.read_symbols(conn)

    assert "FROM dbo.symbols" in calls[0]
    # The class is resolved through the broker's own catalogue, on the account.
    assert "LEFT JOIN dbo.symbols_category" in calls[0]
    assert "LEFT JOIN dbo.asset_classes" in calls[0]
    assert "sc.ctidTraderAccountId = s.ctidTraderAccountId" in calls[0]
    assert "ORDER BY s.broker, s.ctidTraderAccountId, s.symbolId" in calls[0]
    # An account id is text on the source; it stays text, and a NULL name
    # becomes "" so the local column is never NULL.
    assert rows == [("acgmarkets", "49208255", 136, "", "Metals (Pro)")]


def test_db_symbol_mapping_migrates_an_older_snapshot_table():
    """A database written before the class/name columns existed is widened.

    `CREATE TABLE IF NOT EXISTS` never alters an existing table, so the older
    `symbol_mapping` (no standardized_name / asset_class) has to be migrated or
    every read of the new columns fails.
    """
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # The previous release's table, already populated with a stale snapshot.
    conn.execute(
        "CREATE TABLE symbol_mapping ("
        " broker TEXT NOT NULL, ctid_trader_account TEXT NOT NULL,"
        " symbol_id INTEGER NOT NULL, symbol_name TEXT,"
        " captured_at TEXT NOT NULL,"
        " PRIMARY KEY (broker, ctid_trader_account, symbol_id))"
    )
    conn.execute(
        "INSERT INTO symbol_mapping VALUES ('acgmarkets','49208255',104,'AUDCAD.pro','t')"
    )

    db_module.init_db(conn)  # must not raise, must add the columns

    cols = {r["name"] for r in conn.execute("PRAGMA table_info(symbol_mapping)")}
    assert {"standardized_name", "asset_class"} <= cols
    # The old row survives and the new columns read as NULL until the next pull.
    row = conn.execute(
        "SELECT symbol_name, standardized_name, asset_class FROM symbol_mapping"
    ).fetchone()
    assert row["symbol_name"] == "AUDCAD.pro"
    assert row["standardized_name"] is None and row["asset_class"] is None
    # init_db is idempotent: a second open is a no-op, not a duplicate column.
    db_module.init_db(conn)


# --- The instrument mapping in the app ---------------------------------------
#
# `/api/symbols` and `/api/asset-classes` join the collected (broker, account,
# symbol) triple from the feed to the local `symbol_mapping` snapshot. These stay
# offline: the feed is faked and the mapping is written straight into a temp
# database, so the join logic is exercised without Kusto or Fabric.

class FakeSymbolReader:
    """A feed that collects a fixed set of (broker, account, symbol) rows."""

    def __init__(self, rows):
        self.rows = rows

    def run(self, query):
        return [dict(r) for r in self.rows]


def feed_row(broker, account, symbol_id, events=1):
    return {"broker": broker, "ctidTraderAccountId": account,
            "symbolId": symbol_id, "events": events}


def _mapping_db(rows):
    """A temp database holding exactly `rows` in symbol_mapping."""
    path = os.path.join(tempfile.gettempdir(), f"axioma-test-map-{os.getpid()}.db")
    if os.path.exists(path):
        os.remove(path)
    conn = db_module.connect(path)
    try:
        db_module.replace_symbol_mapping(conn, rows)
    finally:
        conn.close()
    return path


def test_symbols_enriches_collected_triples_with_the_mapping():
    """The join is on broker+account+symbol, and an unmapped triple still comes
    through with its feed provenance rather than being dropped. Only icmarketssc
    is listed: other cTrader brokers are filtered out."""
    feed = [
        feed_row("icmarketssc", "48664595", 41),
        feed_row("icmarkets", "48449283", 114),
        feed_row("acgmarkets", "49208255", 136),
    ]
    rows = [
        ("icmarketssc", "48664595", 41, "XAUUSD.pro", "Metals (Pro)"),
        # Same symbol id, a different broker: must not match the row above.
        ("acgmarkets", "49208255", 41, "EURCHF.pro", "Forex (Spot)"),
    ]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/symbols").json

    gold, chf = [x for x in out if x["venue"] == "ctrader"]
    assert len(out) == 2 and all(x["broker"] == "icmarketssc" for x in out)
    assert gold["symbolId"] == "41"
    assert gold["standardizedName"] == "XAUUSD" and gold["assetClass"] == "Commodities"
    assert gold["broker"] == "icmarketssc" and gold["account"] == "48664595"

    # The feed's icmarkets/48449283 symbol 114 has NO catalogue row (the mapping's
    # 41 belongs to a different broker). Joining on the id alone would mislabel it,
    # so the strict triple join must leave it unmapped - but keep its provenance,
    # with the broker reported under the catalogue's spelling.
    assert chf["symbolId"] == "114"
    assert chf["broker"] == "icmarketssc"  # feed said "icmarkets"
    assert chf["account"] == "48449283"
    assert chf["standardizedName"] is None and chf["assetClass"] is None


def test_broker_alias_joins_the_feeds_spelling_to_the_catalogue():
    """The feed's `icmarkets` must match the catalogue's `icmarketssc`.

    Without the alias a raw string compare fails and every one of that broker's
    instruments comes through unmapped.
    """
    feed = [feed_row("icmarkets", "48664595", 41)]
    rows = [("icmarketssc", "48664595", 41, "XAUUSD", "Metals")]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/symbols").json

    assert out[0]["assetClass"] == "Commodities"
    assert out[0]["standardizedName"] == "XAUUSD"
    assert out[0]["broker"] == "icmarketssc"


def test_canonical_broker_leaves_unknown_names_untouched():
    """An alias is applied; anything else is returned as it stands, not guessed
    onto a known broker."""
    assert app_module.canonical_broker("icmarkets") == "icmarketssc"
    assert app_module.canonical_broker("ICMarkets") == "icmarketssc"
    assert app_module.canonical_broker("acgmarkets") == "acgmarkets"
    assert app_module.canonical_broker("some-new-broker") == "some-new-broker"
    assert app_module.canonical_broker(None) is None


def test_symbols_never_matches_on_symbol_id_alone():
    """A catalogue row for the same id on another broker must not be used."""
    feed = [feed_row("icmarkets", "48449283", 114)]
    rows = [("acgmarkets", "49208255", 114, "EURCHF.pro", "Forex (Spot)")]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/symbols").json

    assert out[0]["assetClass"] is None
    assert out[0]["standardizedName"] is None


def test_symbols_lists_only_icmarketssc():
    """Other cTrader brokers in the feed are not offered in the terminal."""
    feed = [feed_row("icmarketssc", "48664595", 41), feed_row("acgmarkets", "49208255", 136)]
    rows = [("icmarketssc", "48664595", 41, "XAUUSD.pro", "Metals (Pro)"),
            ("acgmarkets", "49208255", 136, "XAUUSD.pro", "Metals (Pro)")]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/symbols").json
        classes = client.get("/api/asset-classes").json
    assert [x["broker"] for x in out if x["venue"] == "ctrader"] == ["icmarketssc"]
    assert sum(c["count"] for c in classes) == 1


def test_asset_classes_counts_the_collected_triples():
    """Counts are over the collected triples, in canonical order, zeroes kept."""
    feed = [
        feed_row("icmarketssc", "48664595", 136),
        feed_row("icmarketssc", "48664595", 137),
        feed_row("icmarketssc", "48664595", 1),
    ]
    rows = [
        ("icmarketssc", "48664595", 136, "XAUUSD.pro", "Metals (Pro)"),
        ("icmarketssc", "48664595", 137, "XAGUSD.pro", "Metals (Pro)"),
        ("icmarketssc", "48664595", 1, "EURUSD", "Forex (Spot)"),
    ]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/asset-classes").json

    by_class = {c["assetClass"]: c["count"] for c in out}
    assert by_class["FX"] == 1 and by_class["Commodities"] == 2
    # The canonical order is the server's, and empty classes are still listed.
    order = [c["assetClass"] for c in out]
    assert order[: len(db_module.ASSET_CLASSES)] == list(db_module.ASSET_CLASSES)
    assert by_class["Equities"] == 0 and by_class["Crypto"] == 0
    assert sum(by_class.values()) == len(feed)


def test_asset_classes_reports_unmapped_under_other():
    """A collected triple the mapping lacks is counted, under the unknown key."""
    feed = [feed_row("icmarkets", "48449283", 114)]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db([]))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        client = app_module.app.test_client()
        out = client.get("/api/asset-classes").json

    by_class = {c["assetClass"]: c["count"] for c in out}
    assert by_class[db_module.ASSET_CLASS_UNKNOWN] == 1


def test_build_vap_grid_delay_waits_only_when_positive():
    """The slot wait is opt-in by value: 0/unset reads at once, >0 sleeps."""
    import build_vap

    with mock.patch.object(build_vap.time, "sleep") as slept:
        build_vap._wait_for_ticks(0)
        build_vap._wait_for_ticks(0.0)
        build_vap._wait_for_ticks(None)
        assert not slept.called, "a zero/None delay must not sleep"

        build_vap._wait_for_ticks(5)
        slept.assert_called_once_with(5)


def test_build_vap_config_defaults_the_grid_delay_to_one():
    """VAP_GRID_DELAY defaults to 1, and 0 turns the wait off. The cron line
    sources this .env, so the value is the knob the job actually reads."""
    import config

    env = dict(os.environ, KUSTO_TABLE="agg_dom", KUSTO_CLUSTER_URI="u",
               KUSTO_DATABASE="d", PRICE_SCALE="100000", TERMINAL_DIST="/tmp")
    with mock.patch.dict(os.environ, env, clear=True):
        os.environ.pop("VAP_GRID_DELAY", None)
        assert config.load_config().vap_grid_delay == 1.0
        os.environ["VAP_GRID_DELAY"] = "0"
        assert config.load_config().vap_grid_delay == 0.0
        os.environ["VAP_GRID_DELAY"] = "12.5"
        assert config.load_config().vap_grid_delay == 12.5


# --- Account scoping and trade-flow proxies ----------------------------------

def test_queries_scope_by_account_when_given():
    """A symbol id is shared across brokers; the account pins the instrument."""
    import queries

    scoped = queries.series("agg_dom", "114", 60, 10, account="48449283")
    assert "symbolId == '114' and ctidTraderAccountId == '48449283'" in scoped
    bare = queries.series("agg_dom", "114", 60, 10)
    assert "ctidTraderAccountId ==" not in bare


def test_routes_pass_the_account_and_reject_a_bad_one():
    fake = FakeReader()
    with mock.patch.object(app_module, "reader", fake):
        client = app_module.app.test_client()
        assert client.get("/api/kpis?symbol=136&account=49208255").status_code == 200
        assert "ctidTraderAccountId == '49208255'" in fake.calls[-1]
        assert client.get("/api/kpis?symbol=136&account=x1").status_code == 400


def test_instrument_key_and_rekey_bare_runs():
    assert db_module.instrument_key("114", "48449283") == "48449283:114"
    assert db_module.instrument_key("114") == "114"

    conn = db_module.connect(":memory:")
    profile = analytics.volume_at_price(VAP_RAW, 1.0)
    db_module.save_profile(conn, "114", 60, "2026-11-06T10:00:00+00:00", profile)
    db_module.save_profile(conn, "114", 60, "2026-11-06T10:05:00+00:00", profile)
    # The same stop already recorded under the scoped key: the bare one is a dup.
    db_module.save_profile(conn, "48449283:114", 60, "2026-11-06T10:05:00+00:00", profile)
    assert db_module.rekey_bare_runs(conn, {"114": "48449283"}) == 1
    keys = {r[0] for r in conn.execute("SELECT symbol_id FROM vap_run")}
    assert keys == {"48449283:114"}
    assert conn.execute("SELECT COUNT(*) FROM vap_run").fetchone()[0] == 2


def test_tick_signs_carry_through_zero_ticks():
    assert analytics._tick_signs([1, 2, 2, 1, 1, 3]) == [0, 1, 1, -1, -1, 1]


def test_order_flow_signs_events_by_the_mid_move():
    # Mids 100 -> 101 -> 102 -> 101: unsigned, buy 20, buy 30, sell 40.
    out = analytics.order_flow(ROWS)
    assert out["buy_events"] == 50 and out["sell_events"] == 40
    assert close(out["imbalance"], 10 / 90)
    assert [p["cumulative"] for p in out["series"]] == [0, 20, 50, 10]
    assert "proxy" in out


def test_burst_impact_measures_the_follow_through():
    # A quiet tape with one up-burst at i=5 that keeps going for 3 buckets.
    rows = []
    mids = [100, 100, 100, 100, 100, 101, 102, 103, 103, 103]
    for i, m in enumerate(mids):
        rows.append(series_row(i, m - 0.25, m + 0.25, 50 if i == 5 else 5))
    out = analytics.burst_impact(rows, horizons=(1, 2), quantile=0.95)
    assert out["bursts"] == 1 and out["threshold"] == 50
    curve = {c["horizon_s"]: c["mean_bps"] for c in out["curve"]}
    # From the pre-burst mid 100: +2 after one bucket, +3 after two (bps of 100).
    assert close(curve[10], 200.0) and close(curve[20], 300.0)
    assert out["events"][0]["direction"] == 1


def test_burst_impact_empty_on_a_short_window():
    assert analytics.burst_impact(ROWS[:2])["bursts"] == 0


def test_raw_ticks_infer_the_side_from_the_next_older_update():
    newest_first = [
        {"timestamp": "t3", "eventSeq": 3, "best_bid": 101_00, "best_ask": 101_50},
        {"timestamp": "t2", "eventSeq": 2, "best_bid": 100_00, "best_ask": 100_50},
        {"timestamp": "t1", "eventSeq": 1, "best_bid": 100_00, "best_ask": 100_50},
    ]
    out = analytics.raw_ticks(newest_first, 100)
    assert [t["side"] for t in out] == ["buy", None, None]
    assert out[0]["bid"] == 101.0 and close(out[0]["spread"], 0.5)


def test_proxy_routes():
    fake = FakeReader()
    with mock.patch.object(app_module, "reader", fake):
        client = app_module.app.test_client()
        flow = client.get("/api/order-flow?symbol=136&bin_seconds=60").json
        assert flow["buy_events"] == 50
        assert "60s" in fake.calls[-1]
        assert client.get("/api/impact?symbol=136").status_code == 200
        assert client.get("/api/activity-days?symbol=136&days=0").status_code == 400


class FlatReader:
    """Kusto stand-in for export_flat: 10s buckets from 09:00 to 10:10 UTC."""
    def __init__(self):
        self.calls = []

    def run(self, query):
        self.calls.append(query)
        if "first_tick" in query:
            return [{"first_tick": "2026-11-06T09:00:00+00:00",
                     "last_tick": "2026-11-06T10:10:00+00:00", "events": 1}]
        if "ctidTraderAccountId, symbolId" in query and "summarize events = count(), last_seen" in query:
            return [{"broker": "icmarkets", "ctidTraderAccountId": "48449283", "symbolId": 136}]
        if "SERIES_RANGE" in query:
            out = []
            for i in range(70 * 6):                         # 70 minutes of 10s buckets
                t = 9 * 3600 + i * 10
                mid = 10000 + (i % 7) * 10                  # raw units (PRICE_SCALE=100)
                out.append({"bucket": f"2026-11-06T{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}Z",
                            "best_bid": mid - 25, "best_ask": mid + 25, "events": 1 + i % 5,
                            "imbalance_ratio": 0.0, "rel_spread": None, "rel_vwap_spread": None})
            return out
        if "epoch_ms" in query:
            base = 1793955600000                            # 2026-11-06T09:00:00Z
            return [{"epoch_ms": base + i * 250, "events": 1} for i in range(70 * 240)]
        raise AssertionError("unexpected query: " + query[:80])


def test_export_flat_grid_and_slot_ends():
    import export_flat
    from datetime import datetime, timezone

    t = datetime(2026, 11, 6, 10, 7, 33, tzinfo=timezone.utc)
    assert export_flat.floor_slot(t) == datetime(2026, 11, 6, 10, 5, tzinfo=timezone.utc)
    ends = export_flat.slot_ends(datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc), t)
    assert ends == [datetime(2026, 11, 6, 10, 5, tzinfo=timezone.utc)]
    assert export_flat.parse_time("2026-11-06").hour == 0


def test_export_flat_longer_timeframes():
    import export_flat
    from datetime import datetime, timedelta, timezone
    for key, minutes, table in (("15m", 15, "metrics_15m"), ("30m", 30, "metrics_30m"), ("1h", 60, "metrics_1h")):
        tf = export_flat.TIMEFRAMES[key]
        assert (tf.slot_minutes, tf.table, tf.vap_windows) == (minutes, table, (60, 120, 180, 240))
        assert tf.vap_columns == export_flat.TIMEFRAMES["5m"].vap_columns
        t = datetime(2026, 11, 6, 10, 47, 31, tzinfo=timezone.utc)
        floor = export_flat.floor_slot(t, tf)
        assert floor.minute % minutes == 0 if minutes < 60 else floor.minute == 0
        assert floor <= t < floor + timedelta(minutes=minutes)
        ends = export_flat.slot_ends(datetime(2026, 11, 6, 8, 0, tzinfo=timezone.utc), t, tf)
        assert ends[0] == datetime(2026, 11, 6, 8, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
        assert ends[-1] == floor and all(b - a == timedelta(minutes=minutes) for a, b in zip(ends, ends[1:]))
        # the CLI accepts the choice; --list reads an empty scratch table, no Kusto
        with tempfile.TemporaryDirectory() as tmp:
            cfg = types.SimpleNamespace(db_path=str(pathlib.Path(tmp) / "scratch.db"))
            with mock.patch.object(export_flat, "load_config", return_value=cfg), \
                    contextlib.redirect_stdout(__import__("io").StringIO()) as out:
                assert export_flat.main(["--timeframe", key, "--list"]) == 0
            assert out.getvalue().strip() == f"{table} is empty"


def test_export_flat_range_queries_are_half_open_utc():
    from datetime import datetime, timezone

    a = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
    b = datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc)
    q = app_module.queries.series_range("t", "136", a, b, 10, "48449283")
    assert "timestamp >= datetime(2026-11-06T09:00:00Z)" in q
    assert "timestamp < datetime(2026-11-06T10:00:00Z)" in q
    assert "ctidTraderAccountId == '48449283'" in q and "10s" in q


def test_export_flat_rows_match_the_api_analytics():
    """A row's slot metrics equal analytics on exactly that slot's buckets."""
    import export_flat
    from datetime import datetime, timezone

    cfg = app_module.cfg
    reader = FlatReader()
    ident = {"broker": "icmarkets", "ctid_trader_account": "48449283", "symbol_id": "136",
             "symbol_name": None, "standardized_name": None, "asset_class": None}
    end = datetime(2026, 11, 6, 10, 5, tzinfo=timezone.utc)
    start_data = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
    [row] = export_flat.export_chunk(cfg, reader, ident, [end], start_data)

    assert row["slot_start"] == "2026-11-06T10:00:00Z" and row["slot_end"] == "2026-11-06T10:05:00Z"
    raw = reader.run("SERIES_RANGE")
    slot = export_flat._scaled(raw[60 * 6:65 * 6], cfg.price_scale)   # 10:00:00..10:04:50
    k = analytics.kpis(slot, 10)
    assert row["events"] == k["ticks"] and row["book_buckets"] == 30
    assert close(row["realised_vol_pct"], k["realised_vol_pct"])
    assert close(row["spread_mean"], 0.5)
    assert row["tick_distinct_timestamps"] == 5 * 240          # ticks in [10:00, 10:05)
    # 1h VAP covered by the data read, 4h only partly (history starts at 09:00).
    assert row["vap_60m_coverage"] == 1.0 and close(row["vap_240m_coverage"], 65 / 240)
    assert row["vap_60m_poc"] is not None
    assert set(row) >= set(export_flat.COLUMNS)


def _metrics_db():
    """A fresh database file for the metrics tests (each connect() opens it anew)."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    return path


def test_export_flat_table_upserts_on_the_key():
    import export_flat

    path = _metrics_db()
    conn = db_module.connect(path)
    try:
        base = {c: None for c in export_flat.COLUMNS}
        a = {**base, "slot_start": "2026-11-06T10:00:00Z", "slot_end": "2026-11-06T10:05:00Z",
             "ctid_trader_account": "1", "symbol_id": 136, "events": 5, "has_data": 1,
             "mid_open": float("nan")}
        assert db_module.save_metrics(conn, [a], export_flat.COLUMNS) == 1
        db_module.save_metrics(conn, [{**a, "events": 9}], export_flat.COLUMNS)   # replaced
        db_module.save_metrics(conn, [{**a, "symbol_id": 114}], export_flat.COLUMNS)
        rows = conn.execute("SELECT symbol_id, events, mid_open, computed_at FROM metrics_5m "
                            "ORDER BY symbol_id").fetchall()
        assert [(r["symbol_id"], r["events"]) for r in rows] == [(114, 5), (136, 9)]
        assert rows[0]["mid_open"] is None and rows[0]["computed_at"]       # NaN -> NULL
        types = {r["name"]: r["type"] for r in conn.execute("PRAGMA table_info(metrics_5m)")}
        assert types["slot_end"] == "TEXT" and types["events"] == "INTEGER"
        assert types["vap_60m_poc"] == "REAL" and types["vap_60m_hvn_count"] == "INTEGER"
        pk = [r["name"] for r in sorted(conn.execute("PRAGMA table_info(metrics_5m)"),
                                        key=lambda r: r["pk"]) if r["pk"]]
        assert pk == ["ctid_trader_account", "symbol_id", "slot_end"]
    finally:
        conn.close()
        os.unlink(path)


def test_export_flat_table_adds_new_columns():
    """A column the exporter gains later is added to an existing table, not lost."""
    path = _metrics_db()
    conn = db_module.connect(path)
    try:
        cols = ["slot_start", "slot_end", "ctid_trader_account", "symbol_id", "events"]
        db_module.save_metrics(conn, [{"slot_end": "x", "ctid_trader_account": "1",
                                       "symbol_id": 1, "events": 2}], cols)
        db_module.save_metrics(conn, [{"slot_end": "y", "ctid_trader_account": "1",
                                       "symbol_id": 1, "events": 3, "new_metric": 0.5}],
                               cols + ["new_metric"])
        got = conn.execute("SELECT slot_end, new_metric FROM metrics_5m ORDER BY slot_end").fetchall()
        assert [tuple(r) for r in got] == [("x", None), ("y", 0.5)]
    finally:
        conn.close()
        os.unlink(path)


def test_export_flat_main_writes_the_table():
    import export_flat

    path = _metrics_db()
    with mock.patch.dict(os.environ, {"DB_PATH": path}):
        code = export_flat.main(["--start", "2026-11-06T10:00:00Z", "--end", "2026-11-06T10:10:00Z"],
                                reader=FlatReader())
        assert code == 0
        # Re-running the same range must not duplicate.
        assert export_flat.main(["--start", "2026-11-06T10:05:00Z", "--end", "2026-11-06T10:10:00Z"],
                                reader=FlatReader()) == 0
        conn = db_module.connect(path)
        try:
            rows = conn.execute("SELECT * FROM metrics_5m ORDER BY slot_end").fetchall()
            assert [r["slot_end"] for r in rows] == ["2026-11-06T10:05:00Z", "2026-11-06T10:10:00Z"]
            # Coverage is measured against the feed's first tick (09:00), not --start.
            assert rows[0]["vap_60m_coverage"] == 1.0
            assert abs(rows[1]["vap_240m_coverage"] - 70 / 240) < 1e-9
            assert rows[0]["symbol_id"] == 136 and rows[0]["has_data"] == 1
            [summary] = db_module.metrics_summary(conn)
            assert summary["slots"] == 2 and summary["live_slots"] == 2
        finally:
            conn.close()
        assert export_flat.main(["--list"]) == 0
    os.unlink(path)


def _flat_rows(tf_name, ends, data_start=None):
    import export_flat
    from datetime import datetime, timezone
    ident = {"broker": "icmarkets", "ctid_trader_account": "48449283", "symbol_id": "136",
             "symbol_name": None, "standardized_name": None, "asset_class": None}
    tf = export_flat.TIMEFRAMES[tf_name]
    start = data_start or datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
    return export_flat.export_chunk(app_module.cfg, FlatReader(), ident, ends, start, tf)


def test_export_flat_5m_output_is_unchanged():
    """Golden digest of two 5m rows, taken from the exporter before --timeframe existed."""
    import export_flat, hashlib, json
    from datetime import datetime, timezone
    ends = [datetime(2026, 11, 6, 10, m, tzinfo=timezone.utc) for m in (5, 10)]
    rows = _flat_rows("5m", ends)
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    assert digest == "59f40edf06555a41c48358615128277cfca675f6504d8294ce50f09833386a53"
    assert export_flat.COLUMNS == export_flat.TIMEFRAMES["5m"].columns and len(export_flat.COLUMNS) == 65
    assert export_flat.TIMEFRAMES["5m"].table == "metrics_5m"


def test_export_flat_1m_slots_are_half_open_and_keyed_on_slot_end():
    import export_flat
    from datetime import datetime, timezone
    tf = export_flat.TIMEFRAMES["1m"]
    t = lambda h, m, s=0: datetime(2026, 11, 6, h, m, s, tzinfo=timezone.utc)
    assert export_flat.floor_slot(t(10, 7, 45), tf) == t(10, 7)
    # (floor(start), floor(end)]: the slot ending exactly at `start` is excluded.
    assert export_flat.slot_ends(t(10, 0), t(10, 3, 30), tf) == [t(10, 1), t(10, 2), t(10, 3)]
    [row] = _flat_rows("1m", [t(10, 1)])
    assert row["slot_start"] == "2026-11-06T10:00:00Z" and row["slot_end"] == "2026-11-06T10:01:00Z"
    assert row["book_buckets"] == 6                              # 10:00:00..10:00:50
    assert row["tick_distinct_timestamps"] == 240                # ticks in [10:00, 10:01)
    raw = FlatReader().run("SERIES_RANGE")
    k = analytics.kpis(export_flat._scaled(raw[60 * 6:61 * 6], app_module.cfg.price_scale), 10)
    assert row["events"] == k["ticks"] and close(row["realised_vol_pct"], k["realised_vol_pct"])


def test_export_flat_1m_vap_windows_and_columns():
    import export_flat
    from datetime import datetime, timezone
    tf = export_flat.TIMEFRAMES["1m"]
    assert tf.vap_windows == (15, 30, 60) and tf.table == "metrics_1m"
    assert tf.vap_columns == [f"vap_{w}m_{f}" for w in (15, 30, 60) for f in export_flat.VAP_FIELDS]
    assert not any(c.startswith("vap_240m") for c in tf.columns)
    assert [c for c in tf.columns if not c.startswith("vap_")] == \
        [c for c in export_flat.COLUMNS if not c.startswith("vap_")]
    [row] = _flat_rows("1m", [datetime(2026, 11, 6, 10, 20, tzinfo=timezone.utc)])
    assert set(row) >= set(tf.columns) and "vap_120m_poc" not in row
    assert row["vap_15m_coverage"] == 1.0 and row["vap_60m_coverage"] == 1.0
    [early] = _flat_rows("1m", [datetime(2026, 11, 6, 9, 30, tzinfo=timezone.utc)])
    assert close(early["vap_60m_coverage"], 30 / 60) and early["vap_30m_coverage"] == 1.0


def test_export_flat_1m_main_upsert_is_idempotent():
    import export_flat

    path = _metrics_db()
    args = ["--timeframe", "1m", "--start", "2026-11-06T10:00:00Z", "--end", "2026-11-06T10:03:00Z"]
    with mock.patch.dict(os.environ, {"DB_PATH": path}):
        assert export_flat.main(args, reader=FlatReader()) == 0
        assert export_flat.main(args, reader=FlatReader()) == 0
        conn = db_module.connect(path)
        try:
            rows = conn.execute("SELECT * FROM metrics_1m ORDER BY slot_end").fetchall()
            assert [r["slot_end"] for r in rows] == [
                "2026-11-06T10:01:00Z", "2026-11-06T10:02:00Z", "2026-11-06T10:03:00Z"]
            assert "vap_15m_poc" in rows[0].keys() and "vap_240m_poc" not in rows[0].keys()
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='metrics_5m'").fetchone() is None
            [summary] = db_module.metrics_summary(conn, "metrics_1m")
            assert summary["slots"] == 3
        finally:
            conn.close()
    os.unlink(path)


def test_export_flat_closed_market_writes_nothing():
    import export_flat

    class Silent(FlatReader):
        def run(self, query):
            return [] if "last_seen" in query else super().run(query)

    path = _metrics_db()
    with mock.patch.dict(os.environ, {"DB_PATH": path}):
        assert export_flat.main(["--start", "2026-11-08T10:00:00Z", "--end", "2026-11-08T10:10:00Z"],
                                reader=Silent()) == 0
        conn = db_module.connect(path)
        try:
            assert db_module.metrics_summary(conn) == []
        finally:
            conn.close()
    os.unlink(path)


def _with_research(cfg):
    site = pathlib.Path(tempfile.mkdtemp(prefix="axioma-research-"))
    (site / "charts").mkdir()
    (site / "index.html").write_text("<title>research</title>")
    (site / "charts" / "a.png").write_bytes(b"png")
    (site / "screen-1m").mkdir()
    (site / "screen-1m" / "index.html").write_text("<title>screen 1m</title>")
    return dataclasses.replace(cfg, research_dist=str(site))


def test_research_item_folders_serve_their_index():
    """/research/<item>/ serves the item's index.html; /research/<item> redirects there;
    a missing item or an escape attempt is a 404."""
    with mock.patch.object(app_module, "cfg", _with_research(_built_sites())):
        client = app_module.app.test_client()
        page = client.get("/research/screen-1m/")
        assert page.status_code == 200 and b"screen 1m" in page.data
        r = client.get("/research/screen-1m")
        assert r.status_code == 301 and r.headers["Location"].endswith("/research/screen-1m/")
        assert client.get("/research/screen-1m/index.html").status_code == 200
        assert client.get("/research/nope/").status_code == 404
        assert client.get("/research/charts/").status_code == 404  # folder without an index
        assert client.get("/research/../webapp/").status_code == 404


def test_research_report_served():
    with mock.patch.object(app_module, "cfg", _with_research(_built_sites())):
        client = app_module.app.test_client()
        assert client.get("/research").headers["Location"].endswith("/research/")
        page = client.get("/research/")
        assert page.status_code == 200 and b"research" in page.data
        assert client.get("/research/charts/a.png").status_code == 200
        assert client.get("/research/../.env").status_code == 404


def test_research_404_until_published():
    cfg = dataclasses.replace(_built_sites(), research_dist=tempfile.mkdtemp(prefix="axioma-empty-"))
    with mock.patch.object(app_module, "cfg", cfg):
        r = app_module.app.test_client().get("/research/")
        assert r.status_code == 404 and b"No research report" in r.data


def test_research_behind_login_and_returns_after_sign_in():
    """The report is behind the pilot login; the redirect tells the login page
    to continue to /research/ after signing in."""
    with _gated() as client, mock.patch.object(app_module, "cfg", _with_research(app_module.cfg)):
        r = client.get("/research/")
        assert r.status_code == 302 and r.headers["Location"].endswith("/login?next=%2Fresearch%2F")
        assert client.get("/research/charts/a.png").status_code == 302
        assert client.get("/terminal/").headers["Location"].endswith("/login?next=%2Fterminal%2F")
        assert _login(client).status_code == 200
        assert client.get("/research/").status_code == 200
        assert client.get("/research-notes").status_code == 404  # prefix match is exact


# --- Hand-maintained symbol names (symbol_manual) ---------------------------

def _tmp_db(name):
    path = os.path.join(tempfile.gettempdir(), f"axioma-test-{name}-{os.getpid()}.db")
    if os.path.exists(path):
        os.remove(path)
    return path


def test_manual_symbol_overlays_the_snapshot_for_its_triple():
    """A manual row wins over the snapshot for the same triple, and only there."""
    path = _tmp_db("manual-overlay")
    conn = db_module.connect(path)
    try:
        db_module.replace_symbol_mapping(conn, [
            ("icmarketssc", "48664595", 136, "XAUUSD.pro", "Metals (Pro)"),
            ("icmarketssc", "48664595", 114, "EURCHF.pro", "Forex (Spot)"),
        ])
        db_module.upsert_symbol_manual(conn, [
            ("icmarketssc", "48664595", 136, "Gold", "commodities"),
        ])
    finally:
        conn.close()

    cfg = dataclasses.replace(app_module.cfg, db_path=path)
    feed = [feed_row("icmarketssc", "48664595", 136), feed_row("icmarketssc", "48664595", 114)]
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)):
        gold, chf = app_module.app.test_client().get("/api/symbols").json

    assert gold["standardizedName"] == "Gold" and gold["assetClass"] == "Commodities"
    # The untouched triple still shows the snapshot's name.
    assert chf["standardizedName"] == "EURCHF" and chf["assetClass"] == "FX"


class DeadReader:
    """A feed that cannot be reached, as when its hostname stops resolving."""

    def run(self, query):
        raise OSError("name resolution failed")


def test_symbols_fall_back_to_the_catalogue_when_the_feed_is_down():
    path = _tmp_db("feed-down")
    conn = db_module.connect(path)
    try:
        db_module.upsert_symbol_manual(conn, [("icmarketssc", "48664595", 136, "XAUUSD", "Commodities")])
    finally:
        conn.close()

    cfg = dataclasses.replace(app_module.cfg, db_path=path)
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", DeadReader()):
        client = app_module.app.test_client()
        symbols = client.get("/api/symbols")
        classes = client.get("/api/asset-classes")

    assert symbols.status_code == 200 and classes.status_code == 200
    (gold,) = symbols.json
    assert gold["symbolId"] == "136" and gold["standardizedName"] == "XAUUSD"
    assert gold["assetClass"] == "Commodities" and gold["lastSeen"] is None
    assert {c["assetClass"]: c["count"] for c in classes.json}["Commodities"] == 1


def test_manual_symbol_survives_a_snapshot_rerun():
    """replace_symbol_mapping clears symbol_mapping; symbol_manual must be untouched."""
    path = _tmp_db("manual-survives")
    conn = db_module.connect(path)
    try:
        db_module.upsert_symbol_manual(conn, [
            ("acgmarkets", "49208255", 136, "XAUUSD", "Commodities"),
        ])
        db_module.replace_symbol_mapping(conn, [])
        db_module.replace_symbol_mapping(conn, [
            ("acgmarkets", "49208255", 1, "EURUSD", "Forex (Spot)"),
        ])
        manual = db_module.load_symbol_manual(conn)
    finally:
        conn.close()
    assert [(r["symbol_id"], r["standardized_name"], r["asset_class"]) for r in manual] == \
        [(136, "XAUUSD", "Commodities")]


def test_manual_symbol_upsert_updates_in_place():
    path = _tmp_db("manual-upsert")
    conn = db_module.connect(path)
    try:
        db_module.upsert_symbol_manual(conn, [("acgmarkets", "49208255", 136, "XAU", "Metals")])
        db_module.upsert_symbol_manual(conn, [("acgmarkets", "49208255", 136, "XAUUSD.pro", "Metals")])
        got = db_module.load_symbol_manual(conn)
    finally:
        conn.close()
    assert len(got) == 1
    assert got[0]["symbol_name"] == "XAUUSD.pro" and got[0]["standardized_name"] == "XAUUSD"
    assert got[0]["asset_class"] == "Commodities"


def test_load_symbols_reads_the_seed_file():
    import load_symbols
    rows = load_symbols.read_rows(load_symbols.DEFAULT_CSV)
    assert ("acgmarkets", "49208255", 136, "XAUUSD", "Commodities") in rows


def test_load_symbols_refuses_a_row_without_its_account():
    import load_symbols
    path = _tmp_db("symbols-csv")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("broker,ctid_trader_account,symbol_id,symbol_name,asset_class\n"
                     "acgmarkets,,136,XAUUSD,Commodities\n")
    try:
        load_symbols.read_rows(path)
    except load_symbols.SymbolFileError as exc:
        assert "ctid_trader_account" in str(exc) and ":2:" in str(exc)
    else:
        raise AssertionError("a row with no account must be refused")


def test_load_symbols_refuses_a_non_numeric_symbol_id():
    import load_symbols
    path = _tmp_db("symbols-csv-bad")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("broker,ctid_trader_account,symbol_id,symbol_name,asset_class\n"
                     "acgmarkets,49208255,XAUUSD,XAUUSD,Commodities\n")
    try:
        load_symbols.read_rows(path)
    except load_symbols.SymbolFileError as exc:
        assert "symbol_id" in str(exc)
    else:
        raise AssertionError("a non-numeric symbol_id must be refused")


# --- P7d: depth sources and the Fabric bars sink ----------------------------------------------

import depth_source  # noqa: E402
import bars_sink  # noqa: E402


class FakeDepth(depth_source.DepthSource):
    """Raw ct_depth rows: 3 events per 10 s bucket (offsets 0 s, 3.5 s, 7 s) from 09:00 to 10:10 UTC."""
    name = "fake"

    def __init__(self):
        self.reads = []

    def raw_rows(self, account, symbol_id, start, end):
        from datetime import datetime, timedelta, timezone
        self.reads.append((account, symbol_id, start, end))
        out, base = [], datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
        for i in range(70 * 6):
            mid = 10000 + (i % 7) * 10
            for k, off in enumerate((0.0, 3.5, 7.0)):
                ts = base + timedelta(seconds=i * 10 + off)
                if start <= ts < end:
                    out.append({"ts": ts, "event_seq": i * 3 + k, "best_bid": mid - 25 + k,
                                "best_ask": mid + 25 + k, "imbalance_ratio": float(k),
                                "rel_spread": None, "rel_vwap_spread": None})
        return out

    def symbols(self, start, end):
        return [{"broker": "icmarkets", "ctidTraderAccountId": "48449283", "symbolId": "136"}]

    def first_tick(self):
        from datetime import datetime, timezone
        return datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)


def test_depth_source_buckets_match_the_kusto_shapes():
    from datetime import datetime, timezone
    src = FakeDepth()
    a = datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc)
    rows = src.series("1", "136", a, datetime(2026, 11, 6, 10, 1, tzinfo=timezone.utc), 10)
    assert len(rows) == 6 and rows[0]["bucket"] == "2026-11-06T10:00:00+00:00"
    first = rows[0]                                    # last book state = third event, mean of 0,1,2
    assert first["events"] == 3 and first["imbalance_ratio"] == 1.0
    i = 60 * 6
    mid = 10000 + (i % 7) * 10
    assert first["best_bid"] == mid - 25 + 2 and first["best_ask"] == mid + 25 + 2
    assert first["timestamp"] == "2026-11-06T10:00:07+00:00"
    ticks = src.ticks("1", "136", a, datetime(2026, 11, 6, 10, 0, 10, tzinfo=timezone.utc))
    assert [t["epoch_ms"] % 10000 for t in ticks] == [0, 3500, 7000] and all(t["events"] == 1 for t in ticks)
    assert ticks == sorted(ticks, key=lambda t: t["epoch_ms"])


def test_export_flat_depth_source_equals_the_kusto_path():
    """Rows from raw depth equal rows from the bucket reader fed the same buckets."""
    import export_flat
    from datetime import datetime, timedelta, timezone

    class BucketReader:
        """Kusto-shaped reader that returns the same buckets (computed independently of export_chunk)."""
        def run(self, query):
            src = FakeDepth()
            a, b = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc), datetime(2026, 11, 6, 10, 10, tzinfo=timezone.utc)
            return (src.series("48449283", "136", a, b, 10) if "SERIES_RANGE" in query
                    else src.ticks("48449283", "136", a, b))

    cfg = app_module.cfg
    ident = {"broker": "icmarkets", "ctid_trader_account": "48449283", "symbol_id": "136",
             "symbol_name": None, "standardized_name": None, "asset_class": None}
    end = datetime(2026, 11, 6, 10, 5, tzinfo=timezone.utc)
    start_data = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
    src = FakeDepth()
    [via_depth] = export_flat.export_chunk(cfg, src, ident, [end], start_data)
    [via_kusto] = export_flat.export_chunk(cfg, BucketReader(), ident, [end], start_data)
    assert via_depth == via_kusto and via_depth["events"] > 0
    assert src.reads[0][2] == end - timedelta(minutes=240)


def test_questdb_source_refuses_a_window_beyond_its_ttl():
    from datetime import datetime, timedelta, timezone
    qdb_src = depth_source.QuestDepth("http://127.0.0.1:1")
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    qdb_src.check_range(now - timedelta(hours=40), now, now)
    try:
        qdb_src.check_range(now - timedelta(hours=49), now, now)
    except depth_source.DepthSourceError as exc:
        assert "fabric" in str(exc)
    else:
        raise AssertionError("a window older than the TTL must be refused")
    try:
        qdb_src.raw_rows("1; DROP TABLE x", "136", now, now)
    except depth_source.DepthSourceError:
        pass
    else:
        raise AssertionError("non-numeric ids must be refused")


class FakeFabric:
    """DB-API stand-in for a Fabric connection; keeps a dict table keyed on the PK."""
    def __init__(self, table_cols, fail=False, types=None):
        self.types = types or {}
        self.cols, self.fail, self.rows, self.log, self.closed = table_cols, fail, {}, [], False
        self._insert_cols = None

    def cursor(self):
        return self

    def close(self):
        self.closed = True

    def fetchall(self):
        return [(c, self.types.get(c, "varchar")) for c in self.cols]

    def execute(self, sql, params=()):
        self.log.append(sql.split("(")[0].strip())
        if self.fail and sql.startswith("INSERT"):
            raise RuntimeError("boom")
        if sql.startswith("INSERT"):
            self._insert_cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
            row = dict(zip(self._insert_cols, params))
            self.inserted = getattr(self, "inserted", []) + [row]
            self.rows[(str(row["ctid_trader_account"]), str(row["symbol_id"]), row["slot_end"])] = row
        if sql.startswith("DELETE"):
            account, symbol, lo, hi = params
            self.rows = {k: v for k, v in self.rows.items()
                         if not (k[0] == account and k[1] == symbol and lo <= k[2] <= hi)}

    def executemany(self, sql, payload):
        self.execute(sql)
        for values in payload:
            row = dict(zip(self._insert_cols, values))
            self.rows[(str(row["ctid_trader_account"]), str(row["symbol_id"]), row["slot_end"])] = row


def test_bars_sink_upserts_by_key_and_reports_missing_columns():
    import export_flat
    tf = export_flat.TIMEFRAMES["5m"]
    cols = list(tf.columns[:-1]) + ["computed_at"]                    # an older table without the last column
    fake = FakeFabric(cols, types={"symbol_id": "bigint", "events": "bigint", "mid_open": "float"})
    base = {c: None for c in tf.columns}
    row = {**base, "slot_start": "a", "slot_end": "2026-11-06T10:05:00Z", "ctid_trader_account": "1",
           "symbol_id": 136, "events": 5, "mid_open": float("nan")}
    notes = []
    assert bars_sink.write_rows([row], tf.columns, tf.table, "T1", lambda: fake, notes.append) == 1
    assert bars_sink.write_rows([{**row, "events": 9}], tf.columns, tf.table, "T2", lambda: fake) == 1
    [only] = fake.rows.values()
    assert only["events"] == 9 and only["computed_at"] == "T2" and only["mid_open"] is None
    assert fake.closed and notes and tf.columns[-1] in notes[0]
    assert fake.log.count("DELETE FROM bars.metrics_5m WHERE ctid_trader_account = ? AND symbol_id = ? "
                          "AND slot_end >= ? AND slot_end <= ?") == 2


def test_bars_sink_casts_values_to_the_fabric_column_types():
    """The driver raises "Unable to cast Python instance of type float to C++ type" for a float bound to an
    int column, an int to a float column, or an executemany whose first row has None where a later one has a float."""
    import export_flat
    tf = export_flat.TIMEFRAMES["1m"]
    types = {c: "varchar" for c in tf.columns + ["computed_at"]}
    types.update(symbol_id="bigint", events="bigint", mid_open="float", spread_mean="float",
                 vap_15m_volume_events="float", burst_impact_60s_bps="float")
    fake = FakeFabric(tf.columns + ["computed_at"], types=types)

    class NpFloat:
        def item(self):
            return 1.5

    base = {c: None for c in tf.columns}
    r1 = {**base, "slot_start": "a", "slot_end": "2026-11-06T10:01:00Z", "ctid_trader_account": 48664595.0,
          "symbol_id": 10026.0, "events": 7.0, "mid_open": 5, "spread_mean": float("inf"),
          "vap_15m_volume_events": 3, "burst_impact_60s_bps": None}
    r2 = {**r1, "slot_end": "2026-11-06T10:02:00Z", "burst_impact_60s_bps": NpFloat(), "mid_open": float("nan")}
    assert bars_sink.write_rows([r1, r2], tf.columns, tf.table, "T", lambda: fake) == 2
    a, b = fake.inserted
    assert (a["symbol_id"], a["events"], a["mid_open"], a["vap_15m_volume_events"]) == (10026, 7, 5.0, 3.0)
    assert type(a["symbol_id"]) is int and type(a["events"]) is int
    assert type(a["mid_open"]) is float and type(a["vap_15m_volume_events"]) is float
    assert a["ctid_trader_account"] == "48664595" and a["spread_mean"] is None
    assert b["burst_impact_60s_bps"] == 1.5 and b["mid_open"] is None
    assert "executemany" not in fake.log


def test_export_flat_dual_sink_failure_does_not_break_sqlite():
    import export_flat

    path = _metrics_db()
    cols = export_flat.TIMEFRAMES["5m"].columns + ["computed_at"]
    good, bad = FakeFabric(cols), FakeFabric(cols, fail=True)
    args = ["--start", "2026-11-06T10:00:00Z", "--end", "2026-11-06T10:10:00Z", "--fabric"]
    with mock.patch.dict(os.environ, {"DB_PATH": path}):
        assert export_flat.main(args, reader=FlatReader(), fabric_connect=lambda: good) == 0
        conn = db_module.connect(path)
        try:
            lite = {(r["ctid_trader_account"], str(r["symbol_id"]), r["slot_end"]): r["computed_at"]
                    for r in conn.execute("SELECT * FROM metrics_5m")}
        finally:
            conn.close()
        assert set(good.rows) == set(lite) and len(lite) == 2
        assert {r["computed_at"] for r in good.rows.values()} == set(lite.values())   # identical stamp
        assert export_flat.main(args, reader=FlatReader(), fabric_connect=lambda: bad) == 0   # logged, not fatal
        assert export_flat.main(args[:-1], reader=FlatReader(), fabric_connect=lambda: 1 / 0) == 0  # sink off
    os.unlink(path)


class _QdbStub(depth_source.DepthSource):
    name = "stub"

    def __init__(self, newest):
        self.newest, self.reads = newest, []

    def newest_tick(self, account, symbol_id, since):
        return self.newest

    def raw_rows(self, account, symbol_id, start, end):
        self.reads.append((start, end))
        return []


def test_webapp_reads_questdb_only_when_switched_on_and_in_range():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    fake = FakeReader()
    with mock.patch.object(app_module, "reader", fake):
        client = app_module.app.test_client()
        # Default: no QuestDB source -> Kusto.
        client.get("/api/series?symbol=136&account=48449283&minutes=60")
        assert len(fake.calls) == 1
        fake.calls.clear()
        stub = _QdbStub(now - timedelta(minutes=5))
        with mock.patch.object(app_module, "qdb", stub):
            assert client.get("/api/series?symbol=136&account=48449283&minutes=60").status_code == 200
            assert len(stub.reads) == 1 and not fake.calls
            start, end = stub.reads[0]
            assert end - start == timedelta(minutes=60)
            # Window beyond the horizon (the API caps a window at 24 h, so shrink the horizon), no account, or no
            # recent tick: Kusto.
            with mock.patch.object(depth_source, "QUESTDB_HORIZON_HOURS", 12):
                client.get("/api/series?symbol=136&account=48449283&minutes=1440")
            client.get("/api/series?symbol=136&minutes=60")
            assert len(stub.reads) == 1 and len(fake.calls) == 2
            stub.newest = None
            client.get("/api/series?symbol=136&account=48449283&minutes=60")
            assert len(stub.reads) == 1 and len(fake.calls) == 3
            # QuestDB failing falls back too.
            stub.newest = now
            with mock.patch.object(stub, "raw_rows", side_effect=depth_source.DepthSourceError("down")):
                assert client.get("/api/series?symbol=136&account=48449283&minutes=60").status_code == 200
            assert len(fake.calls) == 4


# --- Binance venue (binance_source.py) -----------------------------------------
#
# A fake QuestDB (SQL text -> rows, recorded) and a fake Fabric (sql, params -> tuples, recorded) stand in for
# the live stores; `BN_NOW` pins the clock so the 23 h routing is deterministic.

import binance_source  # noqa: E402
from datetime import datetime as _dt, timedelta as _td, timezone as _tz  # noqa: E402

BN_NOW = _dt(2026, 11, 21, 12, 0, tzinfo=_tz.utc)


def _q(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class FakeBnQdb:
    """QuestDB /exec stand-in: dispatches on the SQL text, records every statement."""

    def __init__(self, newest=BN_NOW - _td(seconds=1), first=BN_NOW - _td(hours=22, minutes=59, seconds=59),
                 down=False, no_l5=False):
        self.newest, self.first, self.down, self.calls = newest, first, down, []
        self.no_l5 = no_l5

    def __call__(self, sql):
        self.calls.append(sql)
        if self.down:
            raise depth_source.DepthSourceError("QuestDB URLError: refused")
        if "LATEST ON" in sql:
            return [{"symbol": "BTCUSDT", "ts": _q(self.newest)}, {"symbol": "XAGUSDT", "ts": _q(BN_NOW - _td(hours=12))}]
        if sql.startswith("SELECT ts FROM") and sql.endswith("LIMIT 1"):
            return [{"ts": _q(self.first)}] if self.first else []
        if sql.startswith("SELECT ts FROM") and sql.endswith("LIMIT -1"):
            return [{"ts": _q(self.newest)}] if self.newest else []
        if "datediff('T'" in sql:
            return [{"g": None, "n": 1, "ev": 3}, {"g": 3, "n": 1, "ev": 1}, {"g": 17, "n": 1, "ev": 1}]
        if "SAMPLE BY 1h" in sql:
            return [{"ts": "2026-11-21T10:00:00.000000Z", "n": 5}, {"ts": "2026-11-21T11:00:00.000000Z", "n": 7}]
        if "FROM bn_book_l5" in sql and "SAMPLE BY" in sql:
            if self.no_l5:
                return []
            # Two snapshot buckets: (10-12)/22 and (30-10)/40.
            return [{"ts": _q(BN_NOW - _td(seconds=20)), "bid": 10.0, "ask": 12.0},
                    {"ts": _q(BN_NOW - _td(seconds=10)), "bid": 30.0, "ask": 10.0}]
        if "FROM bn_book_l5" in sql:
            row = {"ts": _q(self.newest), "bid_qty_sum_5": 10.0, "ask_qty_sum_5": 12.0}
            for i in range(1, 6):
                row.update({f"bid_px_{i}": 100.0 - i, f"bid_qty_{i}": 2.0, f"ask_px_{i}": 100.0 + i,
                            f"ask_qty_{i}": 2.4})
            return [row]
        if "ASOF JOIN" in sql:
            return [{"ts": "2026-11-21T11:59:58.000000Z", "agg_id": 1, "price": 101.0, "qty": 0.5,
                     "is_buyer_maker": False, "bid_px": 100.9, "ask_px": 101.0, "bid_qty": 3.0, "ask_qty": 1.0},
                    {"ts": "2026-11-21T11:59:59.000000Z", "agg_id": 2, "price": 100.9, "qty": 0.2,
                     "is_buyer_maker": True, "bid_px": 100.9, "ask_px": 101.0, "bid_qty": 3.0, "ask_qty": 1.2}]
        if "FROM bn_agg_trade" in sql and "SAMPLE BY" in sql:
            return [{"ts": "2026-11-21T11:58:00.000000Z", "buy_qty": 3.0, "sell_qty": 1.0, "buy_n": 6, "n": 8},
                    {"ts": "2026-11-21T11:59:00.000000Z", "buy_qty": 0.5, "sell_qty": 2.5, "buy_n": 1, "n": 5}]
        if "GROUP BY price" in sql:
            return [{"price": 100.0, "vol": 1.0, "n": 2}, {"price": 101.0, "vol": 3.0, "n": 4},
                    {"price": 102.0, "vol": 1.0, "n": 1}]
        if "FROM bn_mark_price" in sql:
            return [{"ts": _q(self.newest), "mark_px": 100.5, "index_px": 100.4, "est_settle_px": None,
                     "funding_rate": 0.0001, "next_funding_ts": "2026-11-21T16:00:00.000000Z"}]
        if "FROM bn_book_ticker" in sql and "SAMPLE BY" in sql:
            # Mids 100, 101, 102, 101 (spread 0.5), the four newest 10 s buckets of the window.
            return [{"ts": _q(BN_NOW - _td(seconds=40 - 10 * i)), "last_ts": _q(BN_NOW - _td(seconds=31 - 10 * i)),
                     "bid": m - 0.25, "ask": m + 0.25, "imb": 0.1, "events": 10 * (i + 1)}
                    for i, m in enumerate((100.0, 101.0, 102.0, 101.0))]
        raise AssertionError(f"unexpected QuestDB SQL: {sql}")


class FakeBnFabric:
    """Fabric SQL stand-in: records (sql, params); bucketed series rows for the asked range."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, sql, params=()):
        self.calls.append((sql, params))
        if self.fail:
            raise self.fail
        if "CROSS APPLY" in sql:
            start, end = params[1], params[2]
            k = int((start - _dt(1970, 1, 1)).total_seconds()) // 10
            # The fetch start (before the window: trimmed away) and two buckets an hour in.
            return [(k, start + _td(seconds=9), 99.0, 99.5, 1, 0.0),
                    (k + 360, start + _td(seconds=3609), 99.75, 100.25, 4, 0.0),
                    (k + 361, start + _td(seconds=3619), 100.75, 101.25, 6, 0.0)]
        if "MAX(ts)" in sql:
            return [(_dt(2026, 11, 20, 21, 0),)]
        return []


def _bn(qdb=None, fabric=None):
    return binance_source.BinanceData(qdb or FakeBnQdb(), fabric, now=lambda: BN_NOW)


def test_binance_instruments_are_a_separate_venue():
    """Binance symbols list as broker binance / account usdm next to the cTrader triples; the paired cTrader
    instrument carries its pair; the asset classes count both venues."""
    feed = [feed_row("icmarkets", "48664595", 10026)]
    rows = [("icmarketssc", "48664595", 10026, "BTCUSD", "Crypto")]
    cfg = dataclasses.replace(app_module.cfg, db_path=_mapping_db(rows))
    with mock.patch.object(app_module, "cfg", cfg), \
         mock.patch.object(app_module, "reader", FakeSymbolReader(feed)), \
         mock.patch.object(app_module, "bn", _bn()):
        client = app_module.app.test_client()
        out = client.get("/api/symbols").json
        classes = {c["assetClass"]: c["count"] for c in client.get("/api/asset-classes").json}

    ct, venue = out[0], out[1:]
    assert ct["venue"] == "ctrader" and ct["pair"] == {"broker": "binance", "account": "usdm",
                                                        "symbolId": "BTCUSDT", "name": "BTCUSDT"}
    assert [i["symbolId"] for i in venue] == ["BTCUSDT", "ETHUSDT", "XAUUSDT", "XAUTUSDT", "XAGUSDT", "PAXGUSDT"]
    assert all(i["broker"] == "binance" and i["account"] == "usdm" and i["venue"] == "binance" for i in venue)
    by = {i["symbolId"]: i for i in venue}
    assert by["BTCUSDT"]["lastSeen"] == "2026-11-21T11:59:59+00:00" and by["ETHUSDT"]["lastSeen"] is None
    assert by["XAGUSDT"]["historical"] and by["XAGUSDT"]["standardizedName"] == "XAGUSDT (historical)"
    assert not by["XAUUSDT"]["historical"] and by["XAUUSDT"]["pair"]["symbolId"] == "41"
    assert by["ETHUSDT"]["pair"] is None and by["ETHUSDT"]["assetClass"] == "Crypto"
    assert classes["Crypto"] == 3 and classes["Commodities"] == 4


def test_binance_venue_off_or_unknown_symbol_is_rejected():
    with mock.patch.object(app_module, "bn", _bn()):
        client = app_module.app.test_client()
        assert client.get("/api/series?symbol=DOGEUSDT&account=usdm").status_code == 400
        assert client.get("/api/series?symbol=BTCUSDT'--&account=usdm").status_code == 400
    # WEBAPP_BINANCE=0 (bn None): "usdm" is not a cTrader account.
    assert app_module.app.test_client().get("/api/series?symbol=BTCUSDT&account=usdm").status_code == 400


def test_binance_series_endpoints_shape_and_questdb_only_within_23h():
    """Every series-built endpoint answers in the cTrader shapes from QuestDB SAMPLE BY buckets (no raw ticks,
    no PRICE_SCALE), and a 4 h window never touches Fabric."""
    qdb, fabric = FakeBnQdb(), FakeBnFabric()
    with mock.patch.object(app_module, "bn", _bn(qdb, fabric)):
        client = app_module.app.test_client()
        r = client.get("/api/series?symbol=BTCUSDT&account=usdm&minutes=240&bin_seconds=10")
        assert r.status_code == 200 and r.headers["X-Binance-Source"] == "questdb"
        rows = r.json
        assert [round((x["best_bid"] + x["best_ask"]) / 2, 6) for x in rows] == [100.0, 101.0, 102.0, 101.0]
        assert set(rows[0]) == {"bucket", "timestamp", "best_bid", "best_ask", "rel_spread", "rel_vwap_spread",
                                "imbalance_ratio", "events"}
        assert rows[0]["bucket"] == "2026-11-21T11:59:20+00:00" and rows[0]["rel_vwap_spread"] is None
        sample = [s for s in qdb.calls if "SAMPLE BY 10s" in s]
        assert sample and "last(bid_px)" in sample[0] and "ts >= '2026-11-21T07:59:59.000001Z'" in sample[0]
        k = client.get("/api/kpis?symbol=BTCUSDT&account=usdm&minutes=240").json
        assert k["ticks"] == 100 and close(k["last_mid"], 101.0) and close(k["avg_spread"], 0.5)
        assert client.get("/api/spread?symbol=BTCUSDT&account=usdm").json["median"] == 0.5
        assert len(client.get("/api/volatility?symbol=BTCUSDT&account=usdm&window=2").json) == 2
        assert client.get("/api/acf?symbol=BTCUSDT&account=usdm&max_lag=2").json["lags"][0]["lag"] == 1
        assert "curve" in client.get("/api/impact?symbol=BTCUSDT&account=usdm").json
    assert fabric.calls == []


def test_binance_routes_older_ranges_to_fabric():
    """A window reaching past QuestDB's oldest row is split: Fabric before the hour-ceiled cutover (hour-aligned
    fetch, trimmed), QuestDB after; QuestDB down -> everything from Fabric."""
    bn = _bn(FakeBnQdb(), None)
    first = _dt(2026, 11, 20, 13, 0, 0, 5000, tzinfo=_tz.utc)          # a TTL-trimmed hourly partition
    bn._qdb_first = lambda table, symbol: first
    end = BN_NOW
    assert bn.segments("bn_book_ticker", "BTCUSDT", _dt(2026, 11, 20, 14, 0, tzinfo=_tz.utc), end) == \
        [("questdb", _dt(2026, 11, 20, 14, 0, tzinfo=_tz.utc), end)]
    split = bn.segments("bn_book_ticker", "BTCUSDT", _dt(2026, 11, 20, 12, 0, tzinfo=_tz.utc), end)
    cut = _dt(2026, 11, 20, 14, 0, tzinfo=_tz.utc)
    assert split == [("fabric", _dt(2026, 11, 20, 12, 0, tzinfo=_tz.utc), cut), ("questdb", cut, end)]
    assert bn.segments("bn_book_ticker", "BTCUSDT", _dt(2026, 11, 19, 0, 0, tzinfo=_tz.utc),
                       _dt(2026, 11, 20, 0, 0, tzinfo=_tz.utc))[0][0] == "fabric"
    bn._qdb_first = lambda table, symbol: None
    assert bn.segments("bn_book_ticker", "BTCUSDT", cut, end) == [("fabric", cut, end)]

    qdb, fabric = FakeBnQdb(), FakeBnFabric()
    with mock.patch.object(app_module, "bn", _bn(qdb, fabric)):
        r = app_module.app.test_client().get("/api/series?symbol=XAUUSDT&account=usdm&minutes=1440")
    assert r.status_code == 200 and set(r.headers["X-Binance-Source"].split("+")) == {"questdb", "fabric"}
    sql, params = fabric.calls[0]
    assert "market.bn_book_ticker" in sql and params[0] == "XAUUSDT"
    assert params[1] == _dt(2026, 11, 20, 11, 0) and params[2] == _dt(2026, 11, 20, 14, 0)   # hour-aligned, naive
    buckets = [x["bucket"] for x in r.json]
    assert buckets[:2] == ["2026-11-20T12:00:00+00:00", "2026-11-20T12:00:10+00:00"]      # trimmed to the window
    assert buckets == sorted(buckets)

    down, fabric = FakeBnQdb(down=True), FakeBnFabric()
    with mock.patch.object(app_module, "bn", _bn(down, fabric)):
        r = app_module.app.test_client().get("/api/series?symbol=XAUUSDT&account=usdm&minutes=60")
    assert r.status_code == 200 and r.headers["X-Binance-Source"] == "fabric"
    assert "QuestDB unreachable" in r.headers["X-Binance-Note"]


def test_binance_without_fabric_is_na_not_an_error():
    """History that only Fabric holds, with Fabric unavailable: the QuestDB part is still served (noted); with
    nothing left the answer is an n/a payload (200); with no store at all for a live read, a 503."""
    old = FakeBnQdb(first=BN_NOW - _td(hours=2))
    with mock.patch.object(app_module, "bn", _bn(old, None)):
        client = app_module.app.test_client()
        r = client.get("/api/series?symbol=BTCUSDT&account=usdm&minutes=1440")
        assert r.status_code == 200 and isinstance(r.json, list)
        assert "needs Fabric" in r.headers["X-Binance-Note"]
    stopped = FakeBnQdb(newest=None, first=None)
    with mock.patch.object(app_module, "bn", _bn(stopped, None)):
        client = app_module.app.test_client()
        for url in ("/api/series?symbol=XAGUSDT&account=usdm", "/api/kpis?symbol=XAGUSDT&account=usdm",
                    "/api/tick-gaps?symbol=XAGUSDT&account=usdm", "/api/ticks?symbol=XAGUSDT&account=usdm",
                    "/api/order-flow?symbol=XAGUSDT&account=usdm",
                    "/api/volume-at-price?symbol=XAGUSDT&account=usdm&window=60"):
            r = client.get(url)
            assert r.status_code == 200 and r.json["na"].startswith("n/a for Binance"), url
        assert client.get("/api/volume-at-price/windows?symbol=XAGUSDT&account=usdm").json == {}
    gone = FakeBnQdb(newest=BN_NOW, first=BN_NOW - _td(hours=1))
    with mock.patch.object(app_module, "bn", _bn(gone, FakeBnFabric(fail=TimeoutError("slow")))):
        r = app_module.app.test_client().get("/api/series?symbol=BTCUSDT&account=usdm&minutes=1440")
        assert r.status_code == 200 and "Fabric query failed" in r.headers["X-Binance-Note"]
    with mock.patch.object(app_module, "bn", _bn(FakeBnQdb(), None)):
        with mock.patch.object(app_module.bn, "series", side_effect=binance_source.BinanceError("QuestDB: down")):
            assert app_module.app.test_client().get("/api/series?symbol=BTCUSDT&account=usdm").status_code == 503


def test_binance_book_ticks_flow_vap_activity_shapes():
    """Book from bn_book_l5, ticks = trades with the aggressor side, order flow = real signed quantity,
    volume-at-price = traded quantity per trade price (not stored), activity from hourly counts."""
    with mock.patch.object(app_module, "bn", _bn()):
        client = app_module.app.test_client()
        book = client.get("/api/book?symbol=BTCUSDT&account=usdm").json
        assert book["best_bid"] == 99.0 and book["best_ask"] == 101.0 and len(book["bids"]) == 5
        assert book["bids"][0] == [99.0, 2.0] and book["asks"][-1] == [105.0, 2.4]
        assert (book["total_bid"], book["total_ask"]) == (10.0, 12.0)

        ticks = client.get("/api/ticks?symbol=BTCUSDT&account=usdm&limit=2").json
        assert [t["seq"] for t in ticks] == [2, 1]                         # newest first
        assert ticks[0]["side"] == "sell" and ticks[1]["side"] == "buy"    # buyer-maker -> seller aggressed
        assert ticks[0]["kind"] == "trade" and ticks[0]["price"] == 100.9 and ticks[0]["qty"] == 0.2
        assert close(ticks[0]["spread"], 0.1) and ticks[0]["bid_size"] == 3.0

        flow = client.get("/api/order-flow?symbol=BTCUSDT&account=usdm&minutes=240&bin_seconds=60").json
        assert flow["basis"] == "trades" and flow["buy_events"] == 7 and flow["sell_events"] == 6
        assert [p["signed"] for p in flow["series"]] == [2.0, -2.0]
        assert [p["cumulative"] for p in flow["series"]] == [2.0, 0.0]
        assert (flow["buy_volume"], flow["sell_volume"], flow["imbalance"]) == (3.5, 3.5, 0.0)
        assert flow["book_levels"] == 5
        assert close(flow["book_imbalance"], ((10 - 12) / 22 + (30 - 10) / 40) / 2)   # 5-level, not top-of-book

        vap = client.get("/api/volume-at-price?symbol=BTCUSDT&account=usdm&window=60").json
        assert vap["poc"] is not None and close(vap["total_volume"], 5.0) and vap["source"] == "questdb"
        assert sum(b["ticks"] for b in vap["bins"]) == 7 and vap["volume_unit"] == "traded quantity"
        assert set(client.get("/api/volume-at-price/windows?symbol=BTCUSDT&account=usdm").json) == \
            {"60", "120", "180", "240"}
        refreshed = client.post("/api/volume-at-price/refresh?symbol=BTCUSDT&account=usdm").json
        assert refreshed["account"] == "usdm" and set(refreshed["windows"]) == {"60", "120", "180", "240"}

        assert client.get("/api/activity?symbol=BTCUSDT&account=usdm&days=1").json == \
            [{"hour": 10, "events": 5}, {"hour": 11, "events": 7}]
        assert client.get("/api/activity-days?symbol=BTCUSDT&account=usdm&days=2").json == \
            [{"day": "2026-11-21", "events": 12}]
        gaps = client.get("/api/tick-gaps?symbol=BTCUSDT&account=usdm").json
        assert gaps == analytics.tick_gaps([{"epoch_ms": 1000, "events": 3}, {"epoch_ms": 1003, "events": 1},
                                            {"epoch_ms": 1020, "events": 1}])
    # The Binance profile is never written to the cTrader record store.
    conn = db_module.connect(app_module.cfg.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM vap_run WHERE symbol_id LIKE '%USDT%'").fetchone()[0] == 0
    finally:
        conn.close()


def test_binance_book_imbalance_is_bounded_and_falls_back_to_top_of_book():
    qdb = FakeBnQdb()
    data = _bn(qdb, None)
    start, end = data.window("BTCUSDT", 240)
    imb, levels = data.book_imbalance("BTCUSDT", start, end)
    assert levels == 5 and close(imb, ((10 - 12) / 22 + (30 - 10) / 40) / 2)
    sql = [c for c in qdb.calls if "FROM bn_book_l5" in c and "SAMPLE BY" in c]
    assert len(sql) == 1 and "SAMPLE BY 160s" in sql[0]            # 240 min / 90 snapshots, rounded up
    # No L5 rows: the top-of-book quantity ratio (imb 0.1 in the quote buckets), flagged as 1 level.
    flat = _bn(FakeBnQdb(no_l5=True), None)
    imb, levels = flat.book_imbalance("BTCUSDT", start, end)
    assert levels == 1 and close(imb, 0.1)
    with mock.patch.object(app_module, "bn", flat):
        out = app_module.app.test_client().get("/api/order-flow?symbol=BTCUSDT&account=usdm&minutes=240").json
        assert out["book_levels"] == 1 and close(out["book_imbalance"], 0.1) and out["basis"] == "trades"


def test_binance_gap_histogram_matches_the_per_millisecond_analytics():
    import random
    rng = random.Random(7)
    stamps, ms = [], 1_000
    for _ in range(500):
        ms += rng.choice([1, 1, 2, 3, 7, 40, 600, 2500, 9000])
        stamps.append({"epoch_ms": ms, "events": rng.randint(1, 4)})
    hist = {}
    prev = None
    for r in stamps:
        gap = None if prev is None else r["epoch_ms"] - prev
        n, ev = hist.get(gap, (0, 0))
        hist[gap] = (n + 1, ev + r["events"])
        prev = r["epoch_ms"]
    rows = [(g, n, ev) for g, (n, ev) in hist.items()]
    assert binance_source.gaps_from_histogram(rows) == analytics.tick_gaps(stamps)
    from statistics import median
    for values in ([1], [1, 2], [5, 1, 3, 3], [2, 2, 9, 1, 1]):
        counts = {}
        for v in values:
            counts[v] = counts.get(v, 0) + 1
        assert binance_source.weighted_median(counts) == median(values)
    assert binance_source.weighted_median({}) is None


def test_binance_basis_maths():
    b = [{"bucket": "2026-11-21T10:00:00+00:00", "best_bid": 100.9, "best_ask": 101.1},
         {"bucket": "2026-11-21T10:00:10+00:00", "best_bid": 101.9, "best_ask": 102.1},
         {"bucket": "2026-11-21T10:00:20+00:00", "best_bid": None, "best_ask": 103.0}]
    c = [{"bucket": "2026-11-21T10:00:00Z", "best_bid": 99.5, "best_ask": 100.5},       # Kusto's spelling
         {"bucket": "2026-11-21T10:00:10Z", "best_bid": 101.5, "best_ask": 102.5},
         {"bucket": "2026-11-21T10:00:30Z", "best_bid": 103.0, "best_ask": 103.0}]
    points, s = binance_source.basis(b, c)
    assert [p["bucket"] for p in points] == ["2026-11-21T10:00:00+00:00", "2026-11-21T10:00:10+00:00",
                                             "2026-11-21T10:00:20+00:00", "2026-11-21T10:00:30+00:00"]
    assert close(points[0]["basis_bp"], 100.0) and close(points[1]["basis_bp"], 0.0)
    assert points[2]["basis_bp"] is None and points[2]["binance_mid"] is None and points[3]["binance_mid"] is None
    assert s["n"] == 2 and close(s["mean"], 50.0) and close(s["last"], 0.0) and close(s["max"], 100.0)
    assert close(s["std"], math.sqrt(2 * 50.0 ** 2))
    assert binance_source.basis([], c)[1]["n"] == 0


class _CtReader:
    """The cTrader feed for the comparison: four 10 s buckets matching FakeBnQdb's, mids 99, 100, 101, 100."""

    def __init__(self):
        self.calls = []

    def run(self, query):
        self.calls.append(query)
        return [{"bucket": f"2026-11-21T11:59:{20 + 10 * i}Z", "best_bid": (m - 0.5) * 100, "best_ask": (m + 0.5) * 100,
                 "events": 1, "rel_spread": None, "rel_vwap_spread": None}
                for i, m in enumerate((99.0, 100.0, 101.0, 100.0))]


def test_compare_endpoint_mids_basis_and_funding():
    ct = _CtReader()
    with mock.patch.object(app_module, "bn", _bn()), mock.patch.object(app_module, "reader", ct):
        client = app_module.app.test_client()
        out = client.get("/api/compare?symbol=BTCUSDT&account=usdm&minutes=60").json
        # Either side of the pair may be the selection.
        assert client.get("/api/compare?symbol=10026&account=48664595&minutes=60").json["basis"] == out["basis"]
        assert client.get("/api/compare?symbol=ETHUSDT&account=usdm").json["na"].startswith("n/a")
        assert client.get("/api/compare?symbol=136&account=49208255").json["na"].startswith("n/a")
    assert "symbolId == '10026' and ctidTraderAccountId == '48664595'" in ct.calls[0]
    assert out["ctrader"]["name"] == "BTCUSD" and out["binance"]["symbolId"] == "BTCUSDT"
    assert [p["binance_mid"] for p in out["series"]] == [100.0, 101.0, 102.0, 101.0]
    assert [p["ctrader_mid"] for p in out["series"]] == [99.0, 100.0, 101.0, 100.0]
    expected = [(100 / 99 - 1) * 1e4, 100.0, (102 / 101 - 1) * 1e4, 100.0]
    assert all(close(p["basis_bp"], e, 1e-6) for p, e in zip(out["series"], expected))
    assert out["basis"]["n"] == 4 and close(out["basis"]["last"], 100.0, 1e-6)
    assert out["funding"]["funding_rate"] == 0.0001 and close(out["funding"]["premium_bp"], (100.5 / 100.4 - 1) * 1e4, 1e-6)
    assert app_module.app.test_client().get("/api/compare?symbol=10026&account=48664595").json["na"]


def test_binance_cache_is_per_key_and_expires():
    clock = [0.0]
    cache = binance_source.Cache(clock=lambda: clock[0], max_entries=8)
    calls = []
    def load(v):
        calls.append(v)
        return v
    assert cache.get(("a",), 3, lambda: load(1)) == 1 and cache.get(("a",), 3, lambda: load(2)) == 1
    assert cache.get(("b",), 3, lambda: load(3)) == 3
    clock[0] = 4
    assert cache.get(("a",), 3, lambda: load(4)) == 4 and calls == [1, 3, 4]
    for i in range(20):
        cache.get(("k", i), 3, lambda: i)
    assert len(cache._entries) <= 8
    # Five panels built on one window share a single QuestDB scan.
    qdb = FakeBnQdb()
    with mock.patch.object(app_module, "bn", _bn(qdb)):
        client = app_module.app.test_client()
        for url in ("/api/kpis", "/api/spread", "/api/volatility", "/api/acf", "/api/impact"):
            client.get(url + "?symbol=BTCUSDT&account=usdm&minutes=240")
    assert len([s for s in qdb.calls if "SAMPLE BY 10s" in s and "bn_book_ticker" in s]) == 1

# --- symbols of an instance in /api/analytics ---------------------------------------

def _bot_dir(files):
    d = pathlib.Path(tempfile.mkdtemp(prefix="axioma-bot-"))
    for name, text in files.items():
        (d / name).write_text(text)
    return str(d)


def test_analytics_symbols_fallback_from_bot_config():
    import trade_reports as tr
    base = _reports_dir(instances=("ax5m", "ax1m", "ax5m-bn", "ax9m"))
    bot = _bot_dir({
        "config.toml": 'symbols = ["XAUUSD", "BTCUSD"]\n[instance]\nname = "ax5m"\n',
        "config.1m.toml": 'symbols = ["XAUUSD"]\n[instance]\nname = "ax1m"\n',
        "config.5m-bn.toml": 'symbols = ["BTCUSD"]\n[instance]\nname = "ax5m-bn"\n',
    })
    inst = {i["name"]: i for i in tr.overview(str(base), bot)["instances"]}
    assert (inst["ax5m"]["symbols"], inst["ax5m"]["symbols_source"]) == (["XAUUSD", "BTCUSD"], "config")
    assert inst["ax1m"]["symbols"] == ["XAUUSD"] and inst["ax5m-bn"]["symbols"] == ["BTCUSD"]
    assert (inst["ax9m"]["symbols"], inst["ax9m"]["symbols_source"]) == (None, None)     # no config for it


def test_analytics_symbols_default_instance_name_and_index_wins():
    import trade_reports as tr
    base = _reports_dir(instances=("ax5m", "ax1m"))
    (base / "ax1m" / "index.json").write_text(_json.dumps({"schema_version": 1, "instance": "ax1m", "days": [],
                                                           "symbols": ["ETHUSD"]}))
    bot = _bot_dir({"config.toml": 'symbols = ["XAUUSD", "BTCUSD"]\n',                  # no [instance]: ax5m
                    "config.1m.toml": 'symbols = ["XAUUSD"]\n[instance]\nname = "ax1m"\n'})
    inst = {i["name"]: i for i in tr.overview(str(base), bot)["instances"]}
    assert (inst["ax5m"]["symbols"], inst["ax5m"]["symbols_source"]) == (["XAUUSD", "BTCUSD"], "config")
    assert (inst["ax1m"]["symbols"], inst["ax1m"]["symbols_source"]) == (["ETHUSD"], "report")


def test_analytics_symbols_tolerate_missing_and_invalid_config():
    import trade_reports as tr
    base = _reports_dir(instances=("ax5m",))
    for bot in (str(base.parent / "no-such-dir"), _bot_dir({}), _bot_dir({"config.toml": "symbols = [[[ not toml"}),
                _bot_dir({"config.toml": 'symbols = "XAUUSD"\n'}), _bot_dir({"config.toml": "symbols = [1, 2]\n"}),
                _bot_dir({"config.toml": 'instance = 3\nsymbols = ["A"]\n'}), _bot_dir({"config.toml": "\xff\xfe"})):
        (i,) = tr.overview(str(base), bot)["instances"]
        if i["symbols_source"] != "config":
            assert i["symbols"] is None and i["symbols_source"] is None
    (i,) = tr.overview(str(base), _bot_dir({"config.toml": "symbols = [[[ not toml"}))["instances"]
    assert i["symbols"] is None


def test_analytics_api_includes_symbols():
    base = _reports_dir(instances=("ax5m",))
    with mock.patch.object(app_module, "cfg", _with_reports(app_module.cfg, base)):
        client = app_module.app.test_client()
        r = client.get("/api/analytics")
        assert r.status_code == 200 and "symbols" in r.json["instances"][0] and "symbols_source" in r.json["instances"][0]


def _tb(i):
    return datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc) + _td(seconds=10 * i)


def _quote_at(i, bid, ask):
    """A series row on bucket i with the ISO bucket string BinanceData emits (+00:00)."""
    return {**series_row(0, bid, ask, 5), "bucket": _tb(i).isoformat()}


def _flow_at(i, buy, sell, trades):
    """A flow row on series bucket i, with the datetime bucket flow_range returns."""
    return (_tb(i), buy, sell, trades // 2, trades)


def test_trade_burst_impact_selects_by_quantity_and_signs_by_aggressor():
    # Mids fall 100 -> 99 at the biggest bucket (i=5) while the aggressors are net buyers: the sign follows the
    # aggressor quantity, not the mid move. i=3 trades a lot too but nets exactly zero and is skipped.
    mids = [100, 100, 100, 100, 100, 99, 99.5, 100, 100, 100]
    rows = [_quote_at(i, m - 0.25, m + 0.25) for i, m in enumerate(mids)]
    flow = [_flow_at(i, 1.0, 1.5, 4) for i in (0, 1, 2, 4, 6, 7, 8, 9)]
    flow += [_flow_at(3, 20.0, 20.0, 40), _flow_at(5, 30.0, 10.0, 12)]
    out = analytics.trade_burst_impact(rows, flow, horizons=(1, 2), quantile=0.9)
    assert out["basis"] == "trades" and "aggressor" in out["proxy"]
    assert out["threshold"] == 40.0 and out["bursts"] == 1        # i=3 (qty 40) ranks 1st but nets zero
    event = out["events"][0]
    assert event["bucket"] == _tb(5).isoformat() and event["direction"] == 1
    assert event["qty"] == 40.0 and event["trades"] == 12 and event["events"] == 12
    assert close(event["move_bps"], 100.0)
    curve = {c["horizon_s"]: c["mean_bps"] for c in out["curve"]}
    # Pre-burst mid 100: +1 sign * (99.5 - 100) = -50 bps after one bucket, 0 after two.
    assert close(curve[10], -50.0) and close(curve[20], 0.0)
    assert close(event["impact_bps"], 0.0)                        # headline = the last horizon here


def test_trade_burst_impact_takes_the_sell_side_and_ignores_buckets_without_a_mid():
    mids = [100, 100, 100, 100, 100]
    rows = [_quote_at(i, m - 0.25, m + 0.25) for i, m in enumerate(mids)]
    rows[2] = _quote_at(2, None, None)
    flow = [_flow_at(1, 1.0, 1.0, 2), _flow_at(2, 90.0, 0.0, 9), _flow_at(3, 2.0, 8.0, 5)]
    out = analytics.trade_burst_impact(rows, flow, horizons=(1,), quantile=0.9)
    assert out["bursts"] == 1 and out["events"][0]["direction"] == -1 and out["events"][0]["qty"] == 10.0


def test_trade_burst_impact_empty_without_trades():
    rows = [_quote_at(i, 99.75, 100.25) for i in range(6)]
    out = analytics.trade_burst_impact(rows, [])
    assert out["bursts"] == 0 and out["basis"] == "trades" and out["curve"] == []
    assert analytics.trade_burst_impact(rows, [_flow_at(1, 0.0, 0.0, 0)])["bursts"] == 0


class FakeBnTradesQdb(FakeBnQdb):
    """FakeBnQdb whose bn_agg_trade buckets sit on the series' 10 s buckets (11:59:20 .. 11:59:50)."""

    def __init__(self, trades=True, **kw):
        super().__init__(**kw)
        self.trades = trades

    def __call__(self, sql):
        if "FROM bn_agg_trade" in sql and "SAMPLE BY" in sql:
            self.calls.append(sql)
            if not self.trades:
                return []
            return [{"ts": _q(BN_NOW - _td(seconds=40 - 10 * i)), "buy_qty": b, "sell_qty": s, "buy_n": 1, "n": n}
                    for i, (b, s, n) in enumerate([(1.0, 1.0, 2), (5.0, 1.0, 6), (1.0, 1.0, 2), (1.0, 2.0, 3)])]
        return super().__call__(sql)


def test_binance_impact_is_trade_based():
    """/api/impact for Binance is the trade-quantity burst, same keys plus basis/qty/trades; no trades is n/a."""
    qdb = FakeBnTradesQdb()
    with mock.patch.object(app_module, "bn", _bn(qdb, FakeBnFabric())):
        client = app_module.app.test_client()
        r = client.get("/api/impact?symbol=BTCUSDT&account=usdm&minutes=240")
        assert r.status_code == 200
        out = r.json
        assert out["basis"] == "trades" and out["threshold"] == 6.0 and out["bursts"] == 1
        assert set(out) >= {"proxy", "threshold", "bursts", "headline_horizon_s", "curve", "events"}
        e = out["events"][0]
        assert e["bucket"] == "2026-11-21T11:59:30+00:00" and e["direction"] == 1
        assert e["qty"] == 6.0 and e["trades"] == 6 and e["events"] == 6
        # Pre-burst mid 100, the next bucket's mid 102: +200 bps (the longer horizons run off the 4 buckets).
        curve = {c["horizon_s"]: c["mean_bps"] for c in out["curve"]}
        assert close(curve[10], 200.0)
    with mock.patch.object(app_module, "bn", _bn(FakeBnTradesQdb(trades=False), FakeBnFabric())):
        r = app_module.app.test_client().get("/api/impact?symbol=BTCUSDT&account=usdm")
        assert r.status_code == 200 and "na" in r.json


def test_status_trade_and_signal_reads_the_config():
    """The autotrader cards list the traded symbols and each symbol's signal source (no secrets)."""
    import status as status_module
    bn = {"symbols": ["BTCUSD", "ETHUSD"], "data": {"source": "questdb_binance",
          "binance_symbols": {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"}}}
    out = status_module._trade_and_signal(bn)
    assert out["symbols"] == "BTCUSD, ETHUSD"
    assert out["signal"] == "BTCUSD <- Binance BTCUSDT; ETHUSD <- Binance ETHUSDT"
    mixed = {"symbols": ["XAUUSD", "BTCUSD"], "signal": {
        "XAUUSD": {"venue": "ctrader", "account": "48449283", "symbol_id": 41},
        "BTCUSD": {"venue": "binance", "symbol": "BTCUSDT"}}}
    assert "cTrader account 48449283 id 41" in status_module._trade_and_signal(mixed)["signal"]
    own = status_module._trade_and_signal({"symbols": ["XAUUSD"]})
    assert own["signal"] == "XAUUSD <- cTrader (own account)"



if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"{len(tests)} passed")


# --- WEBAPP_RAW_SOURCE=platform: QuestDB + Fabric, never Kusto (2026-11-23) ------------------------------

PL_NOW = _dt(2026, 11, 23, 12, 0, tzinfo=_tz.utc)


class FakeStore:
    """A QuestDepth / FabricDepth stand-in: records (method, args); newest None = no row; down raises."""

    def __init__(self, name, newest=None, down=False):
        self.name, self.newest, self.down, self.calls = name, newest, down, []

    def _rec(self, what, *args):
        self.calls.append((what,) + args)
        if self.down:
            raise depth_source.DepthSourceError(f"{self.name} down")

    def newest_tick(self, account, symbol_id, since):
        self._rec("newest", account, symbol_id, since)
        return self.newest if self.newest is not None and self.newest >= since else None

    def series(self, account, symbol_id, start, end, bin_seconds):
        self._rec("series", start, end)
        return [{"bucket": start.isoformat(), "best_bid": 100, "best_ask": 102, "events": 1, "src": self.name}]

    def ticks(self, account, symbol_id, start, end):
        self._rec("ticks", start, end)
        return [{"epoch_ms": 1000, "events": 3}, {"epoch_ms": 1003, "events": 1}]

    def hour_counts(self, account, symbol_id, start, end):
        self._rec("hours", start, end)
        return [{"hour": 10, "events": 5}]

    def day_counts(self, account, symbol_id, start, end):
        self._rec("days", start, end)
        return [{"day": _dt(2026, 11, 22, tzinfo=_tz.utc), "events": 9}]

    def latest_book(self, account, symbol_id, since):
        self._rec("book", since)
        if self.newest is None:
            return None
        return {"timestamp": self.newest.isoformat(), "best_bid": 100, "best_ask": 102, "total_bid": 1,
                "total_ask": 1, "bids": "[[100,1]]", "asks": "[[102,1]]"}

    def recent(self, account, symbol_id, limit, since):
        self._rec("recent", limit)
        return [] if self.newest is None else [{"timestamp": self.newest.isoformat(), "eventSeq": 1,
                                                "best_bid": 100, "best_ask": 102, "total_bid": 1, "total_ask": 1}]

    def symbols(self, start, end):
        self._rec("symbols", start, end)
        return [{"broker": "icmarketssc", "ctidTraderAccountId": "48449283", "symbolId": "41", "events": 5,
                 "last_seen": PL_NOW.isoformat()}]


def _platform(q_newest=PL_NOW - _td(seconds=2), f_newest=PL_NOW - _td(seconds=30), q_down=False):
    q, f = FakeStore("qdb", q_newest, q_down), FakeStore("fabric", f_newest)
    return depth_source.PlatformDepth(q, f, now=lambda: PL_NOW), q, f


def test_platform_routes_by_horizon_with_kusto_window_semantics():
    pl, q, f = _platform()
    rows = pl.series("48449283", "41", 60, 10)
    assert rows[0]["src"] == "qdb" and not [c for c in f.calls if c[0] == "series"]
    _, start, end = q.calls[-1]
    assert end - start == _td(minutes=60) and end == q.newest + _td(microseconds=1)   # (end - m, end]
    # a window reaching past QuestDB's 47 h: Fabric, anchored on Fabric's newest row
    with mock.patch.object(depth_source, "QUESTDB_HORIZON_HOURS", 12):
        assert pl.series("48449283", "41", 1440, 10)[0]["src"] == "fabric"
    # a stream QuestDB no longer holds (retired collector, weekend gold): Fabric
    pl, q, f = _platform(q_newest=None)
    assert pl.series("48664595", "41", 60, 10)[0]["src"] == "fabric"
    # no row anywhere in the anchor lookback: nothing
    pl, q, f = _platform(q_newest=None, f_newest=PL_NOW - _td(days=40))
    assert pl.series("48664595", "41", 60, 10) == [] and pl.ticks("48664595", "41", 60) == []
    # QuestDB failing: Fabric
    pl, q, f = _platform(q_down=True)
    assert pl.series("48449283", "41", 60, 10)[0]["src"] == "fabric"


def test_platform_activity_book_recent_and_days():
    pl, q, f = _platform()
    assert pl.activity("48449283", "41", 1) == [{"hour": 10, "events": 5}] and q.calls[-1][0] == "hours"
    pl.activity("48449283", "41", 7)
    assert f.calls[-1][0] == "hours"                                  # 7 days: beyond QuestDB -> Fabric
    pl.activity_days("48449283", "41", 1)
    assert q.calls[-1][0] == "days"
    pl.activity_days("48449283", "41", 42)
    assert f.calls[-1][0] == "days" and f.calls[-1][1] == PL_NOW - _td(days=42)
    assert pl.book("48449283", "41")["timestamp"] == q.newest.isoformat()
    assert pl.recent("48449283", "41", 15)[0]["eventSeq"] == 1 and q.calls[-1] == ("recent", 15)
    pl, q, f = _platform(q_newest=None)
    assert pl.book("48664595", "41")["timestamp"] == f.newest.isoformat()     # QuestDB has none: Fabric
    pl, q, f = _platform(q_newest=None, f_newest=None)
    assert pl.book("48664595", "41") is None and pl.recent("48664595", "41", 5) == []


def test_platform_symbols_add_catalogue_streams_fabric_saw_this_week():
    pl, q, f = _platform()
    cat = [("icmarketssc", "48449283", "41"), ("icmarketssc", "48664595", "41"), ("x", "1;drop", "2")]
    rows = pl.symbols(cat)
    keys = [(r["ctidTraderAccountId"], r["symbolId"]) for r in rows]
    assert keys == [("48449283", "41"), ("48664595", "41")]          # seen in QuestDB once; bad ids skipped
    assert rows[1]["last_seen"] == f.newest.isoformat() and rows[1]["events"] is None
    pl, q, f = _platform(f_newest=PL_NOW - _td(days=8))
    assert [(r["ctidTraderAccountId"]) for r in pl.symbols(cat)] == ["48449283"]   # older than 7 days: not listed


def test_webapp_platform_mode_never_queries_kusto():
    fake = FakeReader()
    now = _dt.now(_tz.utc)
    pl = depth_source.PlatformDepth(FakeStore("qdb", now - _td(seconds=2)), FakeStore("fabric", now - _td(seconds=30)))
    urls = ["/api/series?symbol=41&account=48449283&minutes=60", "/api/book?symbol=41&account=48449283",
            "/api/kpis?symbol=41&account=48449283", "/api/activity?symbol=41&account=48449283&days=1",
            "/api/activity-days?symbol=41&account=48449283&days=42", "/api/tick-gaps?symbol=41&account=48449283",
            "/api/ticks?symbol=41&account=48449283&limit=5", "/api/volume-at-price?symbol=41&account=48449283",
            "/api/symbols", "/api/series?symbol=41&minutes=60"]
    with mock.patch.object(app_module, "reader", fake), mock.patch.object(app_module, "plat", pl), \
            mock.patch.object(app_module, "qdb", None):
        client = app_module.app.test_client()
        for url in urls:
            assert client.get(url).status_code == 200, url
        book = client.get("/api/book?symbol=41&account=48449283").get_json()
        assert book["best_bid"] == 1.0 and book["bids"] == [[1.0, 1]]           # raw / PRICE_SCALE (100)
        assert client.get("/api/activity-days?symbol=41&account=48449283&days=42").get_json() == \
            [{"day": "2026-11-22", "events": 9}]
        assert client.get("/api/series?symbol=41&minutes=60").get_json() == []   # no account: no rows
    assert fake.calls == []


def _st_toml(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as fh:
        fh.write(text)
    return path


def test_status_streams_overlay_merge_semantics():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        repo = _st_toml(tmp, "repo.toml", '[[stream]]\nbroker = "bb"\naccount = "1"\nsymbol_id = 5\nname = "EURUSD"\n'
                                          'retired = "2026-01-01"\n[[stream]]\nbroker = "bb"\naccount = "1"\n'
                                          'symbol_id = 6\nname = "GBPUSD"\n')
        over = _st_toml(tmp, "over.toml", '[[stream]]\nbroker = "bb"\naccount = "1"\nsymbol_id = 5\nname = "EURUSD"\n'
                                          '[[stream]]\nbroker = "bb"\naccount = "2"\nsymbol_id = 7\nname = "XAUUSD"\n'
                                          'retired = "2026-11-23"\n')
        missing = os.path.join(tmp, "none.toml")
        bad = _st_toml(tmp, "bad.toml", "[[stream\n")
        assert status_mod.retired_streams(repo, missing) == {("bb", "1", "5"): "2026-01-01"}
        assert status_mod.retired_streams(repo, over) == {("bb", "2", "7"): "2026-11-23"}   # overlay replaces the repo entry
        assert status_mod.retired_streams(repo, bad) == {("bb", "1", "5"): "2026-01-01"}    # a bad overlay loses only itself
        assert status_mod.retired_streams(bad, over) == {("bb", "2", "7"): "2026-11-23"}
        assert status_mod.retired_streams(missing, missing) == {} and status_mod.retired_streams(bad, bad) == {}
        labels = status_mod.stream_labels(repo, over)
        assert labels[("bb", "1", "6")] == ("GBPUSD", None) and labels[("bb", "2", "7")] == ("XAUUSD", "2026-11-23")
        # another broker's entry for the same account + symbol id is another stream
        other = _st_toml(tmp, "other.toml", '[[stream]]\nbroker = "cc"\naccount = "1"\nsymbol_id = 6\nname = "X"\n')
        labels = status_mod.stream_labels(repo, other)
        assert labels[("bb", "1", "6")] == ("GBPUSD", None) and labels[("cc", "1", "6")] == ("X", None)
        # a legacy entry (no broker) is keyed with broker None
        legacy = _st_toml(tmp, "legacy.toml", '[[stream]]\naccount = "3"\nsymbol_id = 9\nname = "Y"\n'
                                              'retired = "2026-11-23"\n')
        assert status_mod.stream_labels(missing, legacy) == {(None, "3", "9"): ("Y", "2026-11-23")}


def test_status_collector_named_only_by_the_overlay_gets_a_data_status():
    import tempfile
    world = _StWorld()
    inst = "ctrader-collector@icmarketssc-21643149-GBPUSD.service"
    world.units[inst] = _st_block(inst)
    world.list_units.append(inst)
    world.wants.append(inst)
    world.kusto_rows.append({"broker": "icmarketssc", "ctidTraderAccountId": "21643149", "symbolId": "77",
                             "rows_15m": 5, "last_event": "2026-11-18T11:59:59.5+00:00",
                             "last_ingested": "2026-11-18T12:00:00.1+00:00"})
    with tempfile.TemporaryDirectory() as tmp:
        over = _st_toml(tmp, "over.toml", '[[stream]]\nbroker = "icmarketssc"\naccount = "21643149"\nsymbol_id = 77\n'
                                          'name = "GBPUSD"\n')
        # the same account + symbol id under another broker, and a legacy entry without broker: neither names it
        other = _st_toml(tmp, "other.toml", '[[stream]]\nbroker = "acgmarkets"\naccount = "21643149"\n'
                                            'symbol_id = 77\nname = "GBPUSD"\n')
        legacy = _st_toml(tmp, "legacy.toml", '[[stream]]\naccount = "21643149"\nsymbol_id = 77\nname = "GBPUSD"\n')
        plain = status_mod.collect(dataclasses.replace(world.sources(), retired=lambda: {}))
        src = dataclasses.replace(world.sources(), stream_labels=lambda: status_mod.stream_labels(over, over))
        payload = status_mod.collect(src)
        broken = status_mod.collect(dataclasses.replace(world.sources(), stream_labels=lambda: 1 / 0))
        unnamed = [status_mod.collect(dataclasses.replace(world.sources(),
                                                          stream_labels=lambda f=f: status_mod.stream_labels(f, f)))
                   for f in (other, legacy)]

    def coll(p):
        return _st_by_name(p["sections"]["collectors"])["icmarketssc-21643149-GBPUSD"]
    assert coll(plain)["data_status"] == "unknown" and "catalogue" in coll(plain)["detail"]
    got = coll(payload)
    assert got["symbolId"] == "77" and got["data_status"] != "unknown", got
    named = {s["symbolId"]: s for s in payload["sections"]["kql"]["streams"]}
    assert named["77"]["symbol"] == "GBPUSD"
    assert named["41"]["symbol"] == "XAUUSD"                       # the catalogue stays authoritative
    assert coll(broken)["data_status"] == "unknown"                # a failing labels call only loses the fallback
    for p in unnamed:
        assert coll(p)["data_status"] == "unknown" and coll(p)["symbolId"] is None


def test_status_streams_from_questdb_and_retired_streams_are_na():
    world = _StWorld()
    rows = [["icmarketssc", "48449283", "41", "2026-11-18T11:59:59.500000Z", "2026-11-18T11:59:59.630000Z", 2300],
            ["icmarketssc", "48664595", "10026", "2026-11-18T08:00:00.000000Z", None, 0],
            ["icmarketssc", "48664595", "41", "2026-11-18T08:00:00.000000Z", None, 0],
            ["icmarketssc", "48664595", "7", "2026-11-18T08:00:00.000000Z", None, 0]]
    base = world.platform.qdb

    def qdb(sql):
        return [list(r) for r in rows] if sql == status_mod.QDB_STREAMS_SQL else base(sql)
    src = dataclasses.replace(world.sources(), kusto=None, qdb=qdb, streams_source="questdb",
                              retired=lambda: {("icmarketssc", "48664595", "10026"): "2026-11-23",
                                               ("otherbroker", "48664595", "41"): "2026-11-23",
                                               (None, "48664595", "7"): "2026-11-20"})
    sec = status_mod.collect(src)["sections"]["kql"]
    assert sec["name"] == "ct_depth" and sec["status"] == "ok"
    by = {(s["account"], s["symbolId"]): s for s in sec["streams"]}
    assert by[("48449283", "41")]["ingestion_lag_s"] == 0.13 and by[("48449283", "41")]["rows_15m"] == 2300
    assert by[("48664595", "10026")]["status"] == "n/a" and "retired 2026-11-23" in by[("48664595", "10026")]["detail"]
    assert by[("48664595", "41")]["status"] != "n/a"               # retired under another broker only
    assert by[("48664595", "7")]["status"] == "n/a"                # a legacy (broker-less) retired mark still holds
    assert status_mod.retired_streams(local="/no/such/overlay")[("icmarketssc", "48664595", "41")] == "2026-11-23"
    assert status_mod.retired_streams("/no/such/file", local="/no/such/overlay") == {}
