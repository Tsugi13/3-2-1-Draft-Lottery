import copy
import json
import unittest

import functions as fn
import storage as st
from tests.test_api import Y, ApiTestCase, cookie_of
from validation import APP_NAME


def build_profile(test, client, years=(0, 1)):
    """A profile with edited standings, draws and history across draft years."""
    for off in years:
        client.put("/api/active-year", json={"year": Y + off})
        client.put(f"/api/years/{Y + off}/standings", json={"teams": test.with_wins("Utah Jazz", 3 + off)})
        client.post(f"/api/years/{Y + off}/lottery")
    client.put("/api/history/2025", json={"picks": {"Utah Jazz": 2, "Miami Heat": 1}})
    client.put("/api/history/2026", json={"picks": {"Utah Jazz": 1}})
    client.put("/api/active-year", json={"year": Y})


def exported(client):
    return json.loads(client.get("/api/export").get_data(as_text=True))


def do_import(client, data, mode="merge", dry_run=False):
    return client.post("/api/import", json={"mode": mode, "data": data, "dry_run": dry_run})


class ExportTests(ApiTestCase):
    def test_export_is_a_json_download_without_secrets(self):
        self.visit()
        build_profile(self, self.client)
        r = self.client.get("/api/export")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertIn(".json", r.headers["Content-Disposition"])
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        text = r.get_data(as_text=True)
        data = json.loads(text)
        self.assertEqual((data["app"], data["schema"]), (APP_NAME, st.SCHEMA_VERSION))
        self.assertEqual(sorted(data["drafts"]), [str(Y), str(Y + 1)])
        self.assertEqual([h["year"] for h in data["history"]], [2026, 2025])
        self.assertNotIn(cookie_of(self.client), text)                       # the key never leaves the server
        self.assertNotIn(st.user_id(cookie_of(self.client)), text)
        self.assertNotIn("created_at", data)

    def test_export_for_a_user_with_no_data_is_an_empty_profile(self):
        self.visit()
        data = exported(self.client)
        self.assertEqual((data["drafts"], data["history"]), ({}, []))
        self.assertEqual(self.files(), [])                                    # exporting never creates a file

    def test_export_survives_damaged_pieces_in_the_stored_file(self):
        self.visit()
        build_profile(self, self.client, years=(0,))
        path = self.files()[0]
        rec = json.loads(path.read_text())
        rec["drafts"][str(Y)]["standings"]["teams"] = rec["drafts"][str(Y)]["standings"]["teams"][:3]
        rec["drafts"][str(Y)]["last_draw"] = "garbage"
        rec["drafts"]["oops"] = {"standings": None}
        path.write_text(json.dumps(rec))
        data = exported(self.client)
        self.assertEqual(data["drafts"][str(Y)], {"standings": None, "last_draw": None})
        self.assertNotIn("oops", data["drafts"])
        self.assertEqual(len(data["history"]), 2)


class RoundTripTests(ApiTestCase):
    def test_export_then_replace_import_reproduces_the_profile_on_another_browser(self):
        a = self.visit()
        build_profile(self, a)
        file = exported(a)

        b = self.visit(self.app.test_client())                                # a different browser = a different user
        self.assertEqual(self.state(b)["history"], [])
        r = do_import(b, file, "replace")
        self.assertEqual(r.status_code, 200)

        for year in (Y, Y + 1):
            sa, sb = self.state(a, year), self.state(b, year)
            self.assertEqual(sb["standings"], sa["standings"])
            self.assertEqual(sb["last_draw"]["results"], sa["last_draw"]["results"])
        self.assertEqual(self.state(b)["history"], self.state(a)["history"])
        self.assertEqual(self.state(b)["years"], [Y, Y + 1])
        self.assertEqual(len(self.files()), 2)

    def test_the_raw_server_file_can_be_imported_too(self):
        a = self.visit()
        build_profile(self, a)
        raw = json.loads(self.files()[0].read_text())                        # data/users/<hash>.json as it sits on disk
        b = self.visit(self.app.test_client())
        self.assertEqual(do_import(b, raw, "replace").status_code, 200)
        self.assertEqual(self.state(b)["years"], [Y, Y + 1])

    def test_older_single_year_files_import(self):
        self.visit()
        old = {"version": 1, "standings": {"teams": self.with_wins("Utah Jazz", 7), "loser_7v8": fn.DEFAULT_7V8_LOSERS},
               "history": [{"year": 2026, "picks": {"A": 1}}],
               "last_draw": {"year": 2031, "drawn_at": "t", "results": [
                   {"pick": 1, "team": "Utah Jazz", "balls": 3, "wins": 7, "conf": "W", "seed": 15, "zone": "mid",
                    "constraint": {"blocked": False, "reason": None, "warning": None}}]}}
        r = do_import(self.client, old, "replace")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        d = self.state()
        self.assertEqual((d["years"], d["active_year"]), ([2031], 2031))
        self.assertEqual(d["last_draw"]["results"][0]["team"], "Utah Jazz")


class ModeTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.a = self.visit()
        build_profile(self, self.a)
        self.file = exported(self.a)

    def test_merge_keeps_what_the_file_does_not_mention_and_the_file_wins_on_clashes(self):
        b = self.visit(self.app.test_client())
        b.put("/api/active-year", json={"year": Y + 5})
        b.put(f"/api/years/{Y + 5}/standings", json={"teams": self.with_wins("Utah Jazz", 40)})
        b.put("/api/history/2024", json={"picks": {"Boston Celtics": 1}})
        b.put("/api/history/2026", json={"picks": {"Phoenix Suns": 1}})           # clashes with the file's 2026

        self.assertEqual(do_import(b, self.file, "merge").status_code, 200)
        d = self.state(b)
        self.assertEqual(d["years"], [Y, Y + 1, Y + 5])                          # b's own 2032 kept, file's years added
        self.assertEqual(d["active_year"], Y + 5)                                # the open year is not yanked away
        self.assertEqual({e["year"] for e in d["history"]}, {2024, 2025, 2026})
        self.assertEqual(next(e for e in d["history"] if e["year"] == 2026)["top"][0]["team"], "Utah Jazz")   # file won
        jazz = lambda s: next(t for t in s["standings"]["teams"] if t["team"] == "Utah Jazz")["wins"]
        self.assertEqual(jazz(self.state(b, Y + 5)), 40)

    def test_merge_keeps_the_default_year_a_new_user_is_looking_at(self):
        c = self.visit(self.app.test_client())
        only_future = {"app": APP_NAME, "drafts": {str(Y + 4): {"standings": None, "last_draw": None}}, "history": []}
        self.assertEqual(do_import(c, only_future, "merge").status_code, 200)
        self.assertEqual(self.state(c)["years"], [Y, Y + 4])

    def test_replace_discards_everything_not_in_the_file(self):
        b = self.visit(self.app.test_client())
        b.put("/api/active-year", json={"year": Y + 7})
        b.put("/api/history/2010", json={"picks": {"Boston Celtics": 1}})
        self.assertEqual(do_import(b, self.file, "replace").status_code, 200)
        d = self.state(b)
        self.assertEqual(d["years"], [Y, Y + 1])
        self.assertEqual({e["year"] for e in d["history"]}, {2025, 2026})

    def test_dry_run_reports_without_writing(self):
        b = self.visit(self.app.test_client())
        b.put("/api/history/2026", json={"picks": {"Phoenix Suns": 1}})
        snapshot = {p.name: p.read_text() for p in self.files()}

        merge = do_import(b, self.file, "merge", dry_run=True).get_json()
        self.assertTrue(merge["dry_run"])
        self.assertEqual(merge["summary"]["draft_years"], [Y, Y + 1])
        self.assertEqual(merge["summary"]["draws"], [Y, Y + 1])
        self.assertEqual(merge["summary"]["history_years"], [2025, 2026])
        self.assertEqual(merge["summary"]["affects"], {"draft_years": [], "history_years": [2026]})   # only 2026 clashes

        rep = do_import(b, self.file, "replace", dry_run=True).get_json()
        self.assertEqual(rep["summary"]["affects"]["history_years"], [2026])        # all b has now would be discarded
        self.assertEqual({p.name: p.read_text() for p in self.files()}, snapshot)  # nothing changed on disk

    def test_merge_that_would_exceed_the_year_limit_is_refused(self):
        b = self.visit(self.app.test_client())
        for i in range(19):
            b.put("/api/active-year", json={"year": Y + 20 + i})
        r = do_import(b, self.file, "merge")                                        # 20 + 2 new > 20
        self.assertEqual(r.status_code, 400)
        self.assertIn("limit", r.get_json()["error"])
        self.assertEqual(len(self.state(b)["years"]), 20)                           # untouched
        self.assertEqual(do_import(b, self.file, "merge", dry_run=True).status_code, 400)


class RejectionTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.visit()
        build_profile(self, self.client, years=(0,))
        self.file = exported(self.client)
        self.before = {p.name: p.read_text() for p in self.files()}

    def reject(self, data, expect="", mode="replace"):
        r = do_import(self.client, data, mode)
        self.assertEqual(r.status_code, 400, str(data)[:80])
        self.assertIn(expect, r.get_json()["error"])
        self.assertEqual({p.name: p.read_text() for p in self.files()}, self.before)   # a rejected file changes nothing

    def mutated(self, fn_):
        data = copy.deepcopy(self.file)
        fn_(data)
        return data

    def test_not_a_profile_file(self):
        for junk in [[], "text", 5, None, {}, {"hello": "world"}]:
            r = do_import(self.client, junk)
            self.assertEqual(r.status_code, 400, str(junk))
        self.assertEqual({p.name: p.read_text() for p in self.files()}, self.before)

    def test_file_from_another_app(self):
        self.reject(self.mutated(lambda d: d.update(app="something-else")), "this app")

    def test_bad_mode(self):
        r = do_import(self.client, self.file, "overwrite-everything")
        self.assertEqual(r.status_code, 400)

    def test_bad_history_and_drafts(self):
        self.reject(self.mutated(lambda d: d.update(history=[{"year": 2026, "picks": {"A": 0}}])), "pick")
        self.reject(self.mutated(lambda d: d.update(history=[{"year": 1800, "picks": {"A": 1}}])), "year")
        self.reject(self.mutated(lambda d: d.update(history=[{"year": 2026, "picks": {"A": 1}}] * 2)), "duplicate")
        self.reject(self.mutated(lambda d: d.update(drafts=[])), "drafts")
        self.reject(self.mutated(lambda d: d.update(drafts={"abcd": {}})), "drafts[abcd]")

    def test_bad_standings(self):
        def broken(d):
            d["drafts"][str(Y)]["standings"]["teams"][0]["wins"] = 999
        self.reject(self.mutated(broken), "wins")

        def truncated(d):
            d["drafts"][str(Y)]["standings"]["teams"] = d["drafts"][str(Y)]["standings"]["teams"][:10]
        self.reject(self.mutated(truncated), "30 teams")

    def test_a_saved_draw_cannot_smuggle_in_markup_or_wrong_types(self):
        def edit(**fields):
            def f(d):
                d["drafts"][str(Y)]["last_draw"]["results"][0].update(fields)
            return self.mutated(f)

        self.reject(edit(pick="<img src=x onerror=alert(1)>"), "pick")
        self.reject(edit(wins="<script>"), "wins")
        self.reject(edit(balls=99), "balls")
        self.reject(edit(zone="<b>"), "zone")
        self.reject(edit(conf="Z"), "conf")
        self.reject(edit(constraint={"blocked": "yes"}), "constraint")
        self.reject(edit(constraint={"blocked": False, "reason": "x" * 400}), "reason")

        def dup(d):
            r = d["drafts"][str(Y)]["last_draw"]["results"]
            r[1]["team"] = r[0]["team"]
        self.reject(self.mutated(dup), "duplicate")

    def test_unknown_fields_are_not_stored(self):
        data = self.mutated(lambda d: d["drafts"][str(Y)]["last_draw"]["results"][0].update(evil="<script>alert(1)</script>"))
        data["extra"] = {"x": 1}
        self.assertEqual(do_import(self.client, data, "replace").status_code, 200)
        stored = json.dumps(json.loads(self.files()[0].read_text()))
        self.assertNotIn("evil", stored)
        self.assertNotIn("script", stored)
        self.assertNotIn("extra", stored)

    def test_too_many_draft_years_in_one_file(self):
        many = {"app": APP_NAME, "drafts": {str(2000 + i): {"standings": None, "last_draw": None} for i in range(21)}}
        self.reject(many, "20 draft years")

    def test_requires_a_cookie(self):
        r = do_import(self.app.test_client(), self.file)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Cookies", r.get_json()["error"])

    def test_size_limits(self):
        big = {"app": APP_NAME, "history": [], "pad": "x" * (1024 * 1024 + 10)}
        self.assertEqual(do_import(self.client, big).status_code, 413)
        # other endpoints keep the small limit
        r = self.client.put(f"/api/years/{Y}/standings", data="x" * 70000, content_type="application/json")
        self.assertEqual(r.status_code, 413)
        # ...while a realistic maximum profile still fits comfortably
        self.assertLess(len(json.dumps(self.file)) * 20, 1024 * 1024)

    def test_import_accepts_unicode_team_names_and_stores_them_as_data(self):
        data = self.mutated(lambda d: d["history"].append({"year": 2020, "picks": {"São Paulo <b>FC</b>": 1}}))
        self.assertEqual(do_import(self.client, data, "replace").status_code, 200)
        self.assertEqual(self.state()["history"][-1]["top"][0]["team"], "São Paulo <b>FC</b>")   # stored verbatim; the page escapes it


if __name__ == "__main__":
    unittest.main()
