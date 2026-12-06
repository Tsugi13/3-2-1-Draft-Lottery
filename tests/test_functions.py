import copy
import unittest
from datetime import date

import functions as fn

YEAR = 2027


def analyze_default():
    return fn.analyze(fn.get_default_teams(), fn.DEFAULT_7V8_LOSERS)


class PoolTests(unittest.TestCase):
    def test_default_data_has_15_teams_per_conference(self):
        teams = fn.get_default_teams()
        self.assertEqual(sum(t["conf"] == "E" for t in teams), 15)
        self.assertEqual(sum(t["conf"] == "W" for t in teams), 15)
        conf = {t["team"]: t["conf"] for t in teams}
        self.assertEqual(conf["LA Clippers"], "W")
        self.assertEqual(conf["Indiana Pacers"], "E")

    def test_pool_is_16_teams_37_balls_with_3_2_2_1_split(self):
        a = analyze_default()
        pool = a["pool"]
        self.assertEqual(len(pool), 16)
        self.assertEqual(a["total_balls"], 37)

        def n(zone, balls):
            return sum(t["zone"] == zone and t["balls"] == balls for t in pool)

        self.assertEqual((n("mid", 3), n("relegation", 2), n("playin", 2), n("playin", 1)), (7, 3, 4, 2))

    def test_odds_round_half_up_and_sum_close_to_100(self):
        pool = analyze_default()["pool"]
        self.assertEqual(next(t for t in pool if t["balls"] == 2)["odds"], 5.4)
        self.assertEqual(next(t for t in pool if t["balls"] == 3)["odds"], 8.1)
        self.assertAlmostEqual(sum(t["odds"] for t in pool), 100, delta=0.6)

    def test_stale_7v8_loser_falls_back_instead_of_shrinking_pool(self):
        a = fn.analyze(fn.get_default_teams(), {"E": "Indiana Pacers", "W": "Nobody FC"})
        self.assertEqual(len(a["pool"]), 16)
        self.assertEqual(sum(t["balls"] for t in a["pool"]), 37)
        self.assertTrue(a["loser_7v8"]["E"] and a["loser_7v8"]["W"])

    def test_tiebreak_uses_order(self):
        teams = fn.get_default_teams()
        orlando = next(t for t in teams if t["team"] == "Orlando Magic")
        philly = next(t for t in teams if t["team"] == "Philadelphia 76ers")
        self.assertLess(orlando["order"], philly["order"])  # both 45 wins
        orlando["order"], philly["order"] = philly["order"], orlando["order"]
        east = fn.rank_teams_in_conf(teams, "E")
        self.assertLess([t["team"] for t in east].index("Philadelphia 76ers"),
                        [t["team"] for t in east].index("Orlando Magic"))

    def test_analyze_does_not_mutate_input(self):
        teams = fn.get_default_teams()
        before = copy.deepcopy(teams)
        fn.analyze(teams, fn.DEFAULT_7V8_LOSERS)
        self.assertEqual(teams, before)


class DrawTests(unittest.TestCase):
    def test_every_team_drawn_once_with_picks_1_to_16(self):
        r = fn.run_lottery(analyze_default()["pool"], [], YEAR)
        self.assertEqual(len({x["team"] for x in r}), 16)
        self.assertEqual([x["pick"] for x in r], list(range(1, 17)))

    def test_deterministic_with_injected_rng(self):
        pool = analyze_default()["pool"]
        self.assertEqual(fn.run_lottery(pool, [], YEAR, lambda: 0.0), fn.run_lottery(pool, [], YEAR, lambda: 0.0))

    def test_back_to_back_number_one_is_blocked(self):
        pool = analyze_default()["pool"]
        t = pool[0]["team"]
        history = [{"year": YEAR - 1, "picks": {t: 1}}]
        for _ in range(300):
            self.assertNotEqual(fn.run_lottery(pool, history, YEAR)[0]["team"], t)

    def test_three_straight_top_fives_are_blocked(self):
        pool = analyze_default()["pool"]
        t = pool[0]["team"]
        history = [{"year": YEAR - 1, "picks": {t: 3}}, {"year": YEAR - 2, "picks": {t: 5}}]
        for _ in range(300):
            r = fn.run_lottery(pool, history, YEAR)
            self.assertGreater(next(x for x in r if x["team"] == t)["pick"], 5)

    def test_gap_in_history_is_not_consecutive(self):
        t = "Utah Jazz"
        history = [{"year": YEAR - 1, "picks": {t: 3}}, {"year": YEAR - 3, "picks": {t: 4}}]
        self.assertFalse(fn.check_history_constraints(t, history, 2, YEAR)["blocked"])

    def test_rerunning_a_year_ignores_its_own_saved_result(self):
        t = "Utah Jazz"
        history = [{"year": YEAR, "picks": {t: 1}}]
        self.assertFalse(fn.check_history_constraints(t, history, 1, YEAR)["blocked"])

    def test_warning_after_one_top_five(self):
        t = "Utah Jazz"
        c = fn.check_history_constraints(t, [{"year": YEAR - 1, "picks": {t: 4}}], 2, YEAR)
        self.assertFalse(c["blocked"])
        self.assertIn("top-5 pick last year", c["warning"])

    def test_blocked_teams_odds_are_redistributed_by_ball_weight(self):
        pool = analyze_default()["pool"]
        blocked = next(t for t in pool if t["balls"] == 3)["team"]
        heavy = next(t for t in pool if t["balls"] == 3 and t["team"] != blocked)["team"]
        history = [{"year": YEAR - 1, "picks": {blocked: 1}}]
        n, wins = 10000, {}
        for _ in range(n):
            w = fn.run_lottery(pool, history, YEAR)[0]["team"]
            wins[w] = wins.get(w, 0) + 1
        self.assertEqual(wins.get(blocked, 0), 0)
        expected = 3 / (37 - 3) * n
        self.assertAlmostEqual(wins[heavy], expected, delta=expected * 0.15)


class AnnotateHistoryTests(unittest.TestCase):
    def test_flags_and_ordering(self):
        t = "Utah Jazz"
        h = [{"year": 2025, "picks": {t: 2, "A": 1}}, {"year": 2027, "picks": {t: 1}}, {"year": 2026, "picks": {t: 1}}]
        out = fn.annotate_history(h)
        self.assertEqual([e["year"] for e in out], [2027, 2026, 2025])
        self.assertEqual(out[0]["top"][0]["flag"], "blocked")      # back-to-back #1
        self.assertEqual([r["pick"] for r in out[2]["top"]], [1, 2])  # sorted by pick
        self.assertIsNone(out[2]["top"][0]["flag"])


class DefaultDraftYearTests(unittest.TestCase):
    def test_this_year_until_june_next_year_after(self):
        self.assertEqual(fn.default_draft_year(date(2027, 1, 15)), 2027)
        self.assertEqual(fn.default_draft_year(date(2027, 6, 30)), 2027)
        self.assertEqual(fn.default_draft_year(date(2027, 7, 1)), 2028)
        self.assertEqual(fn.default_draft_year(date(2026, 12, 5)), 2027)


if __name__ == "__main__":
    unittest.main()
