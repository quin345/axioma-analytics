"""Read-only research catalog pages: login, list and card of the real cards (temp copy), 404s, grade colours."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from admin_app import auth, research_pages
from admin_app.app import create_app

HOST = "https://admin.axiomanalytics.info"
PASSWORD = "correct horse battery"
REPO = Path(__file__).resolve().parents[2]
NAMES = ["BTCUSDT-rev1-rng60", "ETHUSDT-rev1-rng60", "XAUUSDT-rng60-rev1"]


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cat = Path(self.tmp.name) / "cat"
        shutil.copytree(REPO / "research" / "archive" / "strategy_catalog", self.cat)
        users = Path(self.tmp.name) / "users.json"
        users.write_text(json.dumps(dict(admin=auth.make_record(PASSWORD))))
        self.app = create_app(dict(secret_key="test-key", token_dir=str(Path(self.tmp.name) / "tok"),
                                   users_path=str(users), creds_path="/nonexistent", status_secret="x",
                                   research_dir=str(self.cat)))
        self.c = self.app.test_client()

    def login(self):
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def get(self, url):
        return self.c.get(url, base_url=HOST)

    def test_login_required(self):
        for u in ("/admin/research", "/admin/research/" + NAMES[0]):
            r = self.get(u)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))

    def test_list_renders_three_cards(self):
        self.login()
        r = self.get("/admin/research")
        self.assertEqual(r.status_code, 200)
        t = r.get_data(as_text=True)
        for n in NAMES:
            self.assertIn(f'href="/admin/research/{n}"', t)
        self.assertIn("sf1m-v1.1", t)
        self.assertIn("C01:direction", t)
        self.assertIn("-8.11", t)
        self.assertIn("1295", t)

    def test_detail_page(self):
        self.login()
        r = self.get("/admin/research/" + NAMES[0])
        self.assertEqual(r.status_code, 200)
        t = r.get_data(as_text=True)
        card = json.loads((self.cat / NAMES[0] / "card.json").read_text())
        for s in (card["prereg"]["sha256"], card["run_id"], "reversal_1m", "L01", "insufficient_sample",
                  "strategy.toml (the deploy artifact)", "[artifact]", "Bot gaps (1, information only)", "journal only", "90% CI", "test_fee_5bp",
                  "Cost path cfd (primary)", "Cost path binance", "entry_z"):
            self.assertIn(s, t)
        self.assertGreaterEqual(t.count("<tr><td>L0"), 3)

    def test_bad_and_traversal_names_404(self):
        self.login()
        (self.cat.parent / "secret").mkdir()
        (self.cat.parent / "secret" / "card.json").write_text("{}")
        for n in ("nope", "XAUUSDT-nothing", "..", "..%2Fsecret", "%2e%2e%2fsecret", "BTCUSDT-..%2F..%2Fsecret",
                  "index.json", "XAUUSDT-rev1%00", "btcusdt-rev1-rng60"):
            self.assertEqual(self.get("/admin/research/" + n).status_code, 404, n)

    def test_symlink_out_of_catalog_404(self):
        self.login()
        out = Path(self.tmp.name) / "outside"
        shutil.copytree(self.cat / NAMES[0], out)
        (self.cat / "BTCUSDT-evil").symlink_to(out)
        self.assertEqual(self.get("/admin/research/BTCUSDT-evil").status_code, 404)

    def test_deploy_status_is_green_and_the_research_verdict_neutral(self):
        for g in ("NOT DEPLOYABLE", "DEPLOYABLE (demo forward test)", "FORWARD-TEST CANDIDATE", "weird"):
            self.assertEqual(research_pages.grade_style(g), research_pages.VERDICT_STYLE)   # never red or green
        self.assertEqual(research_pages.verdict_label("NOT DEPLOYABLE"), "no edge after costs")
        self.login()
        for u in ("/admin/research", "/admin/research/" + NAMES[0]):
            t = self.get(u).get_data(as_text=True)
            self.assertIn("DEPLOYABLE</b>", t)
            self.assertIn("background:#1a7f37", t)
            self.assertNotIn("background:#b00", t)
            self.assertNotIn("NOT DEPLOYABLE", t)
            self.assertIn("no edge after costs", t)
        for g, col in (("DEPLOYABLE", "#1a7f37"), ("FORWARD-TEST CANDIDATE", "#1a7f37")):
            p = self.cat / NAMES[0] / "card.json"
            card = json.loads(p.read_text())
            card["verdict"]["grade"] = g
            card["x_unknown"] = {"a": "<script>"}
            p.write_text(json.dumps(card))
            idx = json.loads((self.cat / "index.json").read_text())
            idx[0]["grade"] = g
            (self.cat / "index.json").write_text(json.dumps(idx))
            for u in ("/admin/research", "/admin/research/" + NAMES[0]):
                t = self.get(u).get_data(as_text=True)
                self.assertIn(col, t)
            self.assertIn("x_unknown", t)
            self.assertNotIn("<script>", t)

    def test_no_write_routes(self):
        self.login()
        for rule in self.app.url_map.iter_rules():
            if rule.rule.startswith("/admin/research"):
                self.assertEqual(rule.methods - {"HEAD", "OPTIONS"}, {"GET"}, rule.rule)
        for m in ("post", "put", "delete"):
            self.assertEqual(getattr(self.c, m)("/admin/research", base_url=HOST).status_code, 405)
            self.assertEqual(getattr(self.c, m)("/admin/research/" + NAMES[0], base_url=HOST).status_code, 405)

    def test_dashboard_links_to_research(self):
        self.login()
        self.assertIn('href="/admin/research"', self.get("/admin/").get_data(as_text=True))

    def test_empty_catalog(self):
        self.login()
        (self.cat / "index.json").unlink()
        self.assertIn("No strategies", self.get("/admin/research").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
