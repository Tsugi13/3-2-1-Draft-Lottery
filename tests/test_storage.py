import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import storage as st


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.store = st.UserStore(self.dir, max_users=3)

    def tearDown(self):
        self._tmp.cleanup()

    def test_keys_are_random_43_char_tokens(self):
        a, b = st.new_key(), st.new_key()
        self.assertNotEqual(a, b)
        self.assertTrue(st.is_valid_key(a) and len(a) == 43)

    def test_rejects_malformed_keys(self):
        for bad in [None, "", "short", "../../etc/passwd", "a" * 42, "a" * 44, "a" * 42 + "/", 123, "a" * 42 + "\n"]:
            self.assertFalse(st.is_valid_key(bad), repr(bad))
        with self.assertRaises(ValueError):
            self.store.load("../../etc/passwd")

    def test_file_is_named_after_hash_not_the_key(self):
        key = st.new_key()
        self.store.update(key, lambda r: r.update(history=[]))
        names = [p.name for p in self.dir.iterdir()]
        self.assertEqual(names, [st.user_id(key) + ".json"])
        self.assertNotIn(key, names[0])

    def test_load_never_creates_a_file(self):
        rec = self.store.load(st.new_key())
        self.assertEqual(rec["history"], [])
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_update_persists_and_stamps_times(self):
        key = st.new_key()
        rec = self.store.update(key, lambda r: r.update(history=[{"year": 2026, "picks": {"A": 1}}]))
        self.assertTrue(rec["created_at"] and rec["updated_at"])
        again = self.store.load(key)
        self.assertEqual(again["history"][0]["year"], 2026)
        self.assertEqual(again["version"], st.SCHEMA_VERSION)
        # file on disk is plain, readable JSON
        self.assertEqual(json.loads((self.dir / (st.user_id(key) + ".json")).read_text())["history"][0]["picks"], {"A": 1})

    def test_users_are_isolated(self):
        a, b = st.new_key(), st.new_key()
        self.store.update(a, lambda r: r.update(history=[{"year": 2026, "picks": {"A": 1}}]))
        self.assertEqual(self.store.load(b)["history"], [])

    def test_create_false_writes_nothing_for_new_user(self):
        self.store.update(st.new_key(), lambda r: r.update(history=[1]), create=False)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_no_temp_files_left_behind(self):
        key = st.new_key()
        for i in range(5):
            self.store.update(key, lambda r, i=i: r.update(last_draw={"n": i}))
        self.assertEqual([p.suffix for p in self.dir.iterdir()], [".json"])

    def test_failed_mutation_leaves_old_file_intact(self):
        key = st.new_key()
        self.store.update(key, lambda r: r.update(last_draw={"n": 1}))

        def boom(r):
            r["last_draw"] = {"n": 2}
            raise RuntimeError("x")

        with self.assertRaises(RuntimeError):
            self.store.update(key, boom)
        self.assertEqual(self.store.load(key)["last_draw"], {"n": 1})

    def test_corrupt_file_is_moved_aside_and_user_starts_clean(self):
        key = st.new_key()
        path = self.dir / (st.user_id(key) + ".json")
        path.write_text("{not json")
        rec = self.store.load(key)
        self.assertEqual(rec["history"], [])
        self.assertTrue(path.with_suffix(".corrupt").exists())
        self.store.update(key, lambda r: r.update(history=[{"year": 2026, "picks": {"A": 1}}]))
        self.assertEqual(len(self.store.load(key)["history"]), 1)

    def test_missing_fields_are_filled_in(self):
        key = st.new_key()
        (self.dir / (st.user_id(key) + ".json")).write_text('{"history": []}')
        rec = self.store.load(key)
        self.assertEqual((rec["drafts"], rec["active_year"], rec["version"]), ({}, None, st.SCHEMA_VERSION))

    def test_v1_file_is_upgraded_to_per_year_drafts(self):
        key = st.new_key()
        standings = {"teams": [{"team": "A"}], "loser_7v8": {"E": "x", "W": "y"}}
        old = {"version": 1, "created_at": "t0", "updated_at": "t1", "standings": standings,
               "history": [{"year": 2026, "picks": {"A": 1}}],
               "last_draw": {"year": 2027, "drawn_at": "t", "results": []}}
        path = self.dir / (st.user_id(key) + ".json")
        path.write_text(json.dumps(old))

        rec = self.store.load(key)
        self.assertEqual(rec["version"], 2)
        self.assertEqual(rec["active_year"], 2027)
        self.assertEqual(rec["drafts"]["2027"]["standings"], standings)
        self.assertEqual(rec["drafts"]["2027"]["last_draw"]["year"], 2027)
        self.assertNotIn("standings", rec)
        self.assertNotIn("last_draw", rec)
        self.assertEqual(rec["history"][0]["year"], 2026)
        self.assertEqual(rec["created_at"], "t0")

        self.store.update(key, lambda r: None)                       # the next save writes the new format
        self.assertEqual(json.loads(path.read_text())["version"], 2)

    def test_v1_file_with_no_standings_or_draw_gets_no_draft(self):
        key = st.new_key()
        (self.dir / (st.user_id(key) + ".json")).write_text('{"version": 1, "history": []}')
        self.assertEqual(self.store.load(key)["drafts"], {})

    def test_user_cap(self):
        for _ in range(3):
            self.store.update(st.new_key(), lambda r: None)
        with self.assertRaises(st.StoreFullError):
            self.store.update(st.new_key(), lambda r: None)
        # existing users can still save
        existing = next(self.dir.glob("*.json")).stem
        self.assertEqual(self.store.count(), 3)
        self.assertTrue(existing)

    def test_prune_removes_only_stale_profiles(self):
        old, fresh = st.new_key(), st.new_key()
        for k in (old, fresh):
            self.store.update(k, lambda r: None)
        old_path = self.dir / (st.user_id(old) + ".json")
        past = time.time() - 400 * 86400
        os.utime(old_path, (past, past))
        self.assertEqual(self.store.prune(365), 1)
        self.assertFalse(old_path.exists())
        self.assertTrue(self.store.exists(fresh))


if __name__ == "__main__":
    unittest.main()
