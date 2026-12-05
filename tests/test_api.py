import unittest

import functions as fn
from app import app


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.teams = fn.get_default_teams()

    def test_defaults(self):
        d = self.client.get("/api/defaults").get_json()
        self.assertEqual(len(d["teams"]), 30)

    def test_pool(self):
        r = self.client.post("/api/pool", json={"teams": self.teams, "loser_7v8": fn.DEFAULT_7V8_LOSERS})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual((len(d["pool"]), d["total_balls"]), (16, 37))
        self.assertEqual(len(d["enriched"]), 30)

    def test_lottery_returns_16_picks_for_requested_year(self):
        r = self.client.post("/api/lottery", json={"teams": self.teams, "history": [], "year": 2027})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual((len(d["results"]), d["year"]), (16, 2027))

    def test_year_defaults_to_after_latest_history(self):
        h = [{"year": 2030, "picks": {"Utah Jazz": 1}}]
        d = self.client.post("/api/lottery", json={"teams": self.teams, "history": h}).get_json()
        self.assertEqual(d["year"], 2031)

    def test_history_endpoint_flags_rule_hits(self):
        t = "Utah Jazz"
        h = [{"year": 2025, "picks": {t: 2}}, {"year": 2026, "picks": {t: 1}}, {"year": 2027, "picks": {t: 1}}]
        d = self.client.post("/api/history", json={"history": h}).get_json()["history"]
        self.assertEqual([e["year"] for e in d], [2027, 2026, 2025])           # newest first
        self.assertEqual(d[0]["top"][0]["flag"], "blocked")                    # back-to-back #1
        self.assertIsNone(d[2]["top"][0]["flag"])

    def test_rejects_bad_input_with_400_and_json_error(self):
        t = self.teams
        bad_bodies = [
            {"teams": "nope"},
            {"teams": t[1:]},
            {"teams": [{**x, "wins": 99} if i == 0 else x for i, x in enumerate(t)]},
            {"teams": [{**x, "wins": "abc"} if i == 0 else x for i, x in enumerate(t)]},
            {"teams": [{**x, "wins": True} if i == 0 else x for i, x in enumerate(t)]},
            {"teams": [{**x, "conf": "X"} if i == 0 else x for i, x in enumerate(t)]},
            {"teams": [{**x, "team": "Same"} for x in t]},
            {"teams": t, "history": [{"year": 2026, "picks": {"A": 0}}]},
            {"teams": t, "history": [{"year": 2026, "picks": {}}, {"year": 2026, "picks": {}}]},
            {"teams": t, "year": "twenty"},
        ]
        for body in bad_bodies:
            r = self.client.post("/api/lottery", json=body)
            self.assertEqual(r.status_code, 400, str(body)[:80])
            self.assertIn("error", r.get_json())

    def test_numeric_strings_are_accepted_for_wins(self):
        teams = [{**x, "wins": str(x["wins"])} for x in self.teams]
        self.assertEqual(self.client.post("/api/pool", json={"teams": teams}).status_code, 200)

    def test_malformed_json_and_unknown_routes(self):
        r = self.client.post("/api/pool", data="{oops", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.get("/api/nope")
        self.assertEqual((r.status_code, "error" in r.get_json()), (404, True))

    def test_oversized_body_is_413(self):
        r = self.client.post("/api/pool", data="x" * 70000, content_type="application/json")
        self.assertEqual(r.status_code, 413)

    def test_index_page_renders_with_versioned_assets(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("/static/css/style.css?v=", html)
        self.assertIn("/static/js/app.js?v=", html)
        js = self.client.get("/static/js/app.js")
        self.assertEqual(js.status_code, 200)
        js.close()


if __name__ == "__main__":
    unittest.main()
