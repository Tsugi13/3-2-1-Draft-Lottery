import json
import tempfile
import threading
import unittest
from pathlib import Path

import functions as fn
import storage as st
from app import COOKIE_NAME, MAX_DRAFT_YEARS, create_app

Y = fn.default_draft_year()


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

    def state(self, client=None, year=None):
        return (client or self.client).get("/api/state" + (f"?year={year}" if year else "")).get_json()

    def with_wins(self, team, wins):
        return [{**t, "wins": wins} if t["team"] == team else t for t in self.teams]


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
        # a fresh client per call: the first response would otherwise hand it a cookie, as a browser would store it
        for method, url, body in [("put", f"/api/years/{Y}/standings", {"teams": self.teams}),
                                  ("post", f"/api/years/{Y}/lottery", {}),
                                  ("put", "/api/active-year", {"year": Y + 1}),
                                  ("delete", f"/api/years/{Y}", None),
                                  ("put", "/api/history/2026", {"picks": {"A": 1}}),
                                  ("post", f"/api/years/{Y}/save-draw", {})]:
            r = getattr(self.app.test_client(), method)(url, json=body)
            self.assertEqual(r.status_code, 400, url)
            self.assertIn("Cookies", r.get_json()["error"])
        self.assertEqual(self.files(), [])

    def test_static_files_do_not_set_cookies(self):
        r = self.client.get("/static/css/style.css")
        self.assertNotIn("Set-Cookie", r.headers)
        r.close()


class PersistenceTests(ApiTestCase):
    def test_state_for_new_user_is_defaults_and_creates_nothing(self):
        self.visit()
        d = self.state()
        self.assertEqual(len(d["standings"]["teams"]), 30)
        self.assertEqual((d["years"], d["active_year"]), ([Y], Y))
        self.assertEqual(d["history"], [])
        self.assertIsNone(d["last_draw"])
        self.assertFalse(d["user"]["returning"])
        self.assertEqual(self.files(), [])

    def test_standings_are_saved_to_this_users_json_file_under_their_draft_year(self):
        self.visit()
        r = self.client.put(f"/api/years/{Y}/standings",
                            json={"teams": self.with_wins("Utah Jazz", 10), "loser_7v8": fn.DEFAULT_7V8_LOSERS})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["pool"]), 16)

        files = self.files()
        self.assertEqual([f.stem for f in files], [st.user_id(cookie_of(self.client))])
        saved = json.loads(files[0].read_text())
        teams = saved["drafts"][str(Y)]["standings"]["teams"]
        self.assertEqual(next(t for t in teams if t["team"] == "Utah Jazz")["wins"], 10)

        d = self.state()
        self.assertTrue(d["user"]["returning"])
        self.assertEqual(next(t for t in d["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"], 10)

    def test_data_survives_a_server_restart(self):
        self.visit()
        self.client.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
        self.client.put("/api/active-year", json={"year": Y + 1})
        key = cookie_of(self.client)

        restarted = create_app(data_dir=self.dir).test_client()   # new process, same disk
        restarted.set_cookie(COOKIE_NAME, key)
        d = self.state(restarted)
        self.assertEqual((d["history"][0]["year"], d["active_year"]), (2026, Y + 1))

    def test_users_cannot_see_each_other(self):
        a, b = self.visit(), self.visit(self.app.test_client())
        a.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
        self.assertEqual(len(self.state(a)["history"]), 1)
        self.assertEqual(self.state(b)["history"], [])
        self.assertEqual(len(self.files()), 1)

    def test_reset_standings_restores_defaults(self):
        self.visit()
        self.client.put(f"/api/years/{Y}/standings", json={"teams": [{**t, "wins": 1} for t in self.teams]})
        d = self.client.delete(f"/api/years/{Y}/standings").get_json()
        self.assertEqual(d["teams"], fn.get_default_teams())
        self.assertEqual(self.state()["standings"]["teams"], fn.get_default_teams())

    def test_reset_for_user_without_file_creates_nothing(self):
        self.visit()
        self.assertEqual(self.client.delete(f"/api/years/{Y}/standings").status_code, 200)
        self.assertEqual(self.files(), [])

    def test_damaged_standings_in_file_fall_back_to_defaults(self):
        self.visit()
        self.client.put(f"/api/years/{Y}/standings", json={"teams": self.teams})
        path = self.files()[0]
        data = json.loads(path.read_text())
        data["drafts"][str(Y)]["standings"]["teams"] = data["drafts"][str(Y)]["standings"]["teams"][:5]
        path.write_text(json.dumps(data))
        self.assertEqual(len(self.state()["standings"]["teams"]), 30)

    def test_old_single_year_file_is_picked_up_after_upgrade(self):
        self.visit()
        key = cookie_of(self.client)
        edited = {"teams": self.with_wins("Utah Jazz", 7), "loser_7v8": fn.DEFAULT_7V8_LOSERS}
        v1 = {"version": 1, "created_at": "t", "updated_at": "t", "standings": edited, "history": [],
              "last_draw": {"year": 2031, "drawn_at": "t", "results": [{"pick": 1, "team": "Utah Jazz"}]}}
        (self.dir / (st.user_id(key) + ".json")).write_text(json.dumps(v1))
        d = self.state()
        self.assertEqual((d["years"], d["active_year"]), ([2031], 2031))
        self.assertEqual(next(t for t in d["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"], 7)
        self.assertEqual(d["last_draw"]["results"][0]["team"], "Utah Jazz")

    def test_concurrent_saves_never_corrupt_the_file(self):
        self.visit()
        key = cookie_of(self.client)
        errors = []

        def worker(n):
            try:
                c = self.app.test_client()
                c.set_cookie(COOKIE_NAME, key)
                for i in range(15):
                    r = c.put(f"/api/years/{Y}/standings", json={"teams": self.with_wins("Utah Jazz", (n + i) % 80)})
                    if r.status_code != 200:
                        errors.append(r.status_code)
            except Exception as e:                               # pragma: no cover
                errors.append(repr(e))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        json.loads(self.files()[0].read_text())                  # still valid JSON
        self.assertEqual([p.suffix for p in self.dir.iterdir()], [".json"])


class DraftYearTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.visit()

    def test_adding_a_year_opens_it_with_default_standings(self):
        d = self.client.put("/api/active-year", json={"year": Y + 1}).get_json()
        self.assertEqual((d["years"], d["active_year"]), ([Y, Y + 1], Y + 1))
        self.assertEqual(d["standings"]["teams"], fn.get_default_teams())
        self.assertIsNone(d["last_draw"])

    def test_default_year_is_kept_when_another_is_added_first(self):
        self.client.put("/api/active-year", json={"year": Y + 3})
        self.assertEqual(self.state()["years"], [Y, Y + 3])           # the implicit default year didn't vanish

    def test_each_year_has_its_own_standings_and_draw(self):
        self.client.put(f"/api/years/{Y}/standings", json={"teams": self.with_wins("Utah Jazz", 5)})
        self.client.put("/api/active-year", json={"year": Y + 1})
        self.client.put(f"/api/years/{Y + 1}/standings", json={"teams": self.with_wins("Utah Jazz", 70)})
        self.client.post(f"/api/years/{Y}/lottery")

        a, b = self.state(year=Y), self.state(year=Y + 1)
        jazz = lambda d: next(t for t in d["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"]
        self.assertEqual((jazz(a), jazz(b)), (5, 70))
        self.assertEqual(a["last_draw"]["year"], Y)
        self.assertIsNone(b["last_draw"])

    def test_switching_year_is_remembered(self):
        self.client.put("/api/active-year", json={"year": Y + 1})
        self.assertEqual(self.state()["active_year"], Y + 1)
        self.client.put("/api/active-year", json={"year": Y})
        self.assertEqual(self.state()["active_year"], Y)

    def test_state_for_a_year_that_does_not_exist_is_404(self):
        self.assertEqual(self.client.get(f"/api/state?year={Y + 9}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/years/{Y + 9}/standings", json={"teams": self.teams}).status_code, 404)
        self.assertEqual(self.client.post(f"/api/years/{Y + 9}/lottery").status_code, 404)

    def test_deleting_a_year_keeps_history_and_moves_to_a_neighbour(self):
        self.client.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
        self.client.put("/api/active-year", json={"year": Y + 1})
        d = self.client.delete(f"/api/years/{Y + 1}").get_json()
        self.assertEqual((d["years"], d["active_year"]), ([Y], Y))
        self.assertEqual(len(d["history"]), 1)

    def test_deleting_the_open_middle_year_selects_the_next_one(self):
        for y in (Y + 1, Y + 2):
            self.client.put("/api/active-year", json={"year": y})
        self.client.put("/api/active-year", json={"year": Y + 1})
        d = self.client.delete(f"/api/years/{Y + 1}").get_json()
        self.assertEqual((d["years"], d["active_year"]), ([Y, Y + 2], Y + 2))

    def test_the_last_year_cannot_be_deleted(self):
        r = self.client.delete(f"/api/years/{Y}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("At least one", r.get_json()["error"])
        self.assertEqual(self.files(), [])

    def test_deleting_an_unknown_year_is_a_no_op(self):
        self.assertEqual(self.client.delete(f"/api/years/{Y + 9}").status_code, 200)

    def test_year_limit(self):
        for i in range(1, MAX_DRAFT_YEARS):
            self.assertEqual(self.client.put("/api/active-year", json={"year": Y + i}).status_code, 200)
        self.assertEqual(self.client.put("/api/active-year", json={"year": Y + MAX_DRAFT_YEARS}).status_code, 400)
        self.assertEqual(self.client.put("/api/active-year", json={"year": Y}).status_code, 200)   # switching still works

    def test_invalid_years_are_rejected(self):
        for bad in [{"year": "abc"}, {"year": 1800}, {"year": 3000}, {"year": None}, {}]:
            self.assertEqual(self.client.put("/api/active-year", json=bad).status_code, 400, str(bad))
        self.assertEqual(self.client.put("/api/years/1800/standings", json={"teams": self.teams}).status_code, 400)


class LotteryAndHistoryTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.visit()

    def test_lottery_uses_that_years_saved_standings_and_stores_the_draw(self):
        # make the Lakers (53 W) the worst team in the league: they must land in the pool
        self.client.put(f"/api/years/{Y}/standings", json={"teams": self.with_wins("Los Angeles Lakers", 1)})
        d = self.client.post(f"/api/years/{Y}/lottery").get_json()
        self.assertEqual((len(d["results"]), d["year"]), (16, Y))
        self.assertIn("Los Angeles Lakers", {r["team"] for r in d["results"]})
        saved = self.state()["last_draw"]
        self.assertEqual(saved["year"], Y)
        self.assertEqual([r["team"] for r in saved["results"]], [r["team"] for r in d["results"]])

    def test_lottery_without_saved_standings_uses_defaults(self):
        self.assertEqual(len(self.client.post(f"/api/years/{Y}/lottery").get_json()["results"]), 16)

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

    def test_save_draw_copies_that_years_draw_into_history(self):
        self.assertEqual(self.client.post(f"/api/years/{Y}/save-draw").status_code, 400)   # nothing drawn yet
        draw = self.client.post(f"/api/years/{Y}/lottery").get_json()
        d = self.client.post(f"/api/years/{Y}/save-draw").get_json()
        self.assertEqual(d["history"][0]["year"], Y)
        self.assertEqual(d["history"][0]["top"][0]["team"], draw["results"][0]["team"])

    def test_one_years_saved_draw_protects_the_next_years_draw(self):
        # draw Y, save it, open Y+1: the Y #1 pick must not win #1 again
        self.client.put("/api/active-year", json={"year": Y + 1})
        winners = set()
        for _ in range(40):
            first = self.client.post(f"/api/years/{Y}/lottery").get_json()["results"][0]["team"]
            winners.add(first)
            self.client.post(f"/api/years/{Y}/save-draw")
            nxt = self.client.post(f"/api/years/{Y + 1}/lottery").get_json()["results"]
            self.assertNotEqual(nxt[0]["team"], first)
        self.assertGreater(len(winners), 1)

    def test_bad_input_is_rejected_with_400(self):
        t = self.teams
        for body in [{"teams": "nope"}, {"teams": t[1:]},
                     {"teams": [{**x, "wins": 99} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "wins": True} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "conf": "X"} if i == 0 else x for i, x in enumerate(t)]},
                     {"teams": [{**x, "team": "Same"} for x in t]}]:
            r = self.client.put(f"/api/years/{Y}/standings", json=body)
            self.assertEqual(r.status_code, 400, str(body)[:60])
            self.assertIn("error", r.get_json())
        for url, body in [("/api/history/2026", {"picks": {"A": 0}}), ("/api/history/2026", {"picks": {}}),
                          ("/api/history/1800", {"picks": {"A": 1}})]:
            self.assertEqual(self.client.put(url, json=body).status_code, 400, url)
        self.assertEqual(len(list(self.dir.glob("*.json"))), 0)               # rejected input never reaches disk

    def test_malformed_json_unknown_route_and_oversize(self):
        url = f"/api/years/{Y}/standings"
        self.assertEqual(self.client.put(url, data="{oops", content_type="application/json").status_code, 400)
        r = self.client.get("/api/nope")
        self.assertEqual((r.status_code, "error" in r.get_json()), (404, True))
        self.assertEqual(self.client.put(url, data="x" * 70000, content_type="application/json").status_code, 413)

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
