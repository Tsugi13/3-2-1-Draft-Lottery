import json
import tempfile
import threading
import unittest
from pathlib import Path

import functions as fn
import storage as st
from app import COOKIE_NAME, create_app


def cookie_of(client):
    c = client.get_cookie(COOKIE_NAME)
    return c.value if c else None


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.app = create_app(data_dir=self.dir)
        self.client = self.app.test_client()
        self.teams = fn.get_default_teams()

    def tearDown(self):
        self._tmp.cleanup()

    def files(self):
        return sorted(self.dir.glob("*.json"))

    def visit(self, client=None):
        """Load the page like a browser would: this is where the cookie is issued."""
        client = client or self.client
        client.get("/").close()
        return client


class CookieIdentityTests(ApiTestCase):
    def test_first_visit_issues_a_secure_random_key(self):
        r = self.client.get("/")
        header = r.headers["Set-Cookie"]
        self.assertTrue(st.is_valid_key(cookie_of(self.client)))
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        self.assertIn("Max-Age=31536000", header)
        self.assertEqual(self.files(), [])                    # visiting alone creates no file

    def test_key_is_stable_across_requests(self):
        self.visit()
        key = cookie_of(self.client)
        self.client.get("/api/state")
        self.client.get("/")
        self.assertEqual(cookie_of(self.client), key)

    def test_forged_or_malformed_cookie_is_replaced(self):
        for bad in ["../../etc/passwd", "x", "a" * 80]:
            c = self.app.test_client()
            c.set_cookie(COOKIE_NAME, bad)
            c.get("/")
            self.assertNotEqual(cookie_of(c), bad)
            self.assertTrue(st.is_valid_key(cookie_of(c)))

    def test_state_changing_calls_require_an_existing_cookie(self):
        # a client that never loaded the page has no cookie (a fresh client per call: the
        # first response would otherwise hand it one, exactly as a real browser would store it)
        for method, url, body in [("put", "/api/standings", {"teams": self.teams}),
                                  ("post", "/api/lottery", {}),
                                  ("put", "/api/history/2026", {"picks": {"A": 1}}),
                                  ("post", "/api/history/save-draw", {})]:
            r = getattr(self.app.test_client(), method)(url, json=body)
            self.assertEqual(r.status_code, 400, url)
            self.assertIn("Cookies", r.get_json()["error"])
        self.assertEqual(self.files(), [])                     # and nothing was written

    def test_static_files_do_not_set_cookies(self):
        r = self.client.get("/static/css/style.css")
        self.assertNotIn("Set-Cookie", r.headers)
        r.close()


class PersistenceTests(ApiTestCase):
    def test_state_for_new_user_is_defaults_and_creates_nothing(self):
        self.visit()
        d = self.client.get("/api/state").get_json()
        self.assertEqual(len(d["standings"]["teams"]), 30)
        self.assertEqual(d["history"], [])
        self.assertIsNone(d["last_draw"])
        self.assertFalse(d["user"]["returning"])
        self.assertEqual(self.files(), [])

    def test_standings_are_saved_to_this_users_json_file(self):
        self.visit()
        edited = [{**t, "wins": 10} if t["team"] == "Utah Jazz" else t for t in self.teams]
        r = self.client.put("/api/standings", json={"teams": edited, "loser_7v8": fn.DEFAULT_7V8_LOSERS})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["pool"]), 16)

        files = self.files()
        self.assertEqual([f.stem for f in files], [st.user_id(cookie_of(self.client))])
        saved = json.loads(files[0].read_text())
        self.assertEqual(next(t for t in saved["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"], 10)

        state = self.client.get("/api/state").get_json()
        self.assertTrue(state["user"]["returning"])
        self.assertEqual(next(t for t in state["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"], 10)

    def test_data_survives_a_server_restart(self):
        self.visit()
        self.client.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
        key = cookie_of(self.client)

        restarted = create_app(data_dir=self.dir).test_client()   # new process, same disk
        restarted.set_cookie(COOKIE_NAME, key)
        d = restarted.get("/api/state").get_json()
        self.assertEqual(d["history"][0]["year"], 2026)

    def test_users_cannot_see_each_other(self):
        a, b = self.visit(), self.visit(self.app.test_client())
        a.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
        self.assertEqual(len(a.get("/api/state").get_json()["history"]), 1)
        self.assertEqual(b.get("/api/state").get_json()["history"], [])
        self.assertEqual(len(self.files()), 1)

    def test_reset_standings_restores_defaults(self):
        self.visit()
        edited = [{**t, "wins": 1} for t in self.teams]
        self.client.put("/api/standings", json={"teams": edited})
        d = self.client.delete("/api/standings").get_json()
        self.assertEqual(d["teams"], fn.get_default_teams())
        self.assertEqual(self.client.get("/api/state").get_json()["standings"]["teams"], fn.get_default_teams())

    def test_reset_for_user_without_file_creates_nothing(self):
        self.visit()
        self.assertEqual(self.client.delete("/api/standings").status_code, 200)
        self.assertEqual(self.files(), [])

    def test_damaged_standings_in_file_fall_back_to_defaults(self):
        self.visit()
        self.client.put("/api/standings", json={"teams": self.teams})
        path = self.files()[0]
        data = json.loads(path.read_text())
        data["standings"]["teams"] = data["standings"]["teams"][:5]
        path.write_text(json.dumps(data))
        self.assertEqual(len(self.client.get("/api/state").get_json()["standings"]["teams"]), 30)

    def test_concurrent_saves_never_corrupt_the_file(self):
        self.visit()
        key = cookie_of(self.client)
        errors = []

        def worker(n):
            try:
                c = self.app.test_client()
                c.set_cookie(COOKIE_NAME, key)
                for i in range(15):
                    edited = [{**t, "wins": (n + i) % 80} if t["team"] == "Utah Jazz" else t for t in self.teams]
                    if c.put("/api/standings", json={"teams": edited}).status_code != 200:
                        errors.append("bad status")
            except Exception as e:                               # pragma: no cover
                errors.append(repr(e))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        json.loads(self.files()[0].read_text())                  # still valid JSON
        self.assertEqual([p.suffix for p in self.dir.iterdir()], [".json"])


class LotteryAndHistoryTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.visit()

    def test_lottery_uses_the_users_saved_standings_and_stores_the_draw(self):
        # make the Lakers (53 W) the worst team in the league: they must land in the pool
        edited = [{**t, "wins": 1} if t["team"] == "Los Angeles Lakers" else t for t in self.teams]
        self.client.put("/api/standings", json={"teams": edited})
        d = self.client.post("/api/lottery", json={"year": 2027}).get_json()
        self.assertEqual(len(d["results"]), 16)
        self.assertIn("Los Angeles Lakers", {r["team"] for r in d["results"]})
        saved = self.client.get("/api/state").get_json()["last_draw"]
        self.assertEqual(saved["year"], 2027)
        self.assertEqual([r["team"] for r in saved["results"]], [r["team"] for r in d["results"]])

    def test_lottery_without_saved_standings_uses_defaults(self):
        d = self.client.post("/api/lottery", json={}).get_json()
        self.assertEqual(len(d["results"]), 16)

    def test_history_put_delete_and_flags(self):
        t = "Utah Jazz"
        for y, p in [(2025, 2), (2026, 1), (2027, 1)]:
            d = self.client.put(f"/api/history/{y}", json={"picks": {t: p}}).get_json()
        self.assertEqual([e["year"] for e in d["history"]], [2027, 2026, 2025])
        self.assertEqual(d["history"][0]["top"][0]["flag"], "blocked")      # back-to-back #1
        d = self.client.delete("/api/history/2027").get_json()
        self.assertEqual([e["year"] for e in d["history"]], [2026, 2025])

    def test_putting_the_same_year_replaces_it(self):
        self.client.put("/api/history/2026", json={"picks": {"A": 1}})
        d = self.client.put("/api/history/2026", json={"picks": {"B": 1}}).get_json()
        self.assertEqual(len(d["history"]), 1)
        self.assertEqual(d["history"][0]["top"][0]["team"], "B")

    def test_save_draw_copies_the_servers_last_draw_into_history(self):
        self.assertEqual(self.client.post("/api/history/save-draw").status_code, 400)   # nothing drawn yet
        draw = self.client.post("/api/lottery", json={"year": 2027}).get_json()
        d = self.client.post("/api/history/save-draw").get_json()
        self.assertEqual(d["history"][0]["year"], 2027)
        self.assertEqual(d["history"][0]["top"][0]["team"], draw["results"][0]["team"])

    def test_next_draw_respects_protection_rules_from_saved_history(self):
        pool_team = fn.analyze(self.teams, fn.DEFAULT_7V8_LOSERS)["pool"][0]["team"]
        self.client.put("/api/history/2026", json={"picks": {pool_team: 1}})
        for _ in range(60):
            first = self.client.post("/api/lottery", json={"year": 2027}).get_json()["results"][0]["team"]
            self.assertNotEqual(first, pool_team)

    def test_bad_input_is_rejected_with_400(self):
        t = self.teams
        for body in [{"teams": "nope"}, {"teams": t[1:]},
                     {"teams": [{**x, "wins": 99} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "wins": True} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "conf": "X"} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "team": "Same"} for x in t]}]:
            r = self.client.put("/api/standings", json=body)
            self.assertEqual(r.status_code, 400, str(body)[:60])
            self.assertIn("error", r.get_json())
        for url, body in [("/api/history/2026", {"picks": {"A": 0}}), ("/api/history/2026", {"picks": {}}),
                          ("/api/history/1800", {"picks": {"A": 1}}), ("/api/lottery", {"year": "twenty"})]:
            method = self.client.post if "lottery" in url else self.client.put
            self.assertEqual(method(url, json=body).status_code, 400, url)
        self.assertEqual(len(list(self.dir.glob("*.json"))), 0)               # rejected input never reaches disk

    def test_malformed_json_unknown_route_and_oversize(self):
        r = self.client.put("/api/standings", data="{oops", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.get("/api/nope")
        self.assertEqual((r.status_code, "error" in r.get_json()), (404, True))
        r = self.client.put("/api/standings", data="x" * 70000, content_type="application/json")
        self.assertEqual(r.status_code, 413)

    def test_history_is_capped(self):
        for y in range(1990, 2040):
            self.client.put(f"/api/history/{y}", json={"picks": {"A": 1}})
        self.assertEqual(self.client.put("/api/history/2040", json={"picks": {"A": 1}}).status_code, 400)

    def test_server_full_returns_503_for_new_profiles_only(self):
        app = create_app(data_dir=self.dir / "small", max_users=1)
        a, b = self.visit(app.test_client()), self.visit(app.test_client())
        self.assertEqual(a.put("/api/history/2026", json={"picks": {"A": 1}}).status_code, 200)
        self.assertEqual(b.put("/api/history/2026", json={"picks": {"A": 1}}).status_code, 503)
        self.assertEqual(a.put("/api/history/2027", json={"picks": {"A": 1}}).status_code, 200)

    def test_index_and_assets(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("/static/js/app.js?v=", html)
        js = self.client.get("/static/js/app.js")
        self.assertEqual(js.status_code, 200)
        js.close()


if __name__ == "__main__":
    unittest.main()
