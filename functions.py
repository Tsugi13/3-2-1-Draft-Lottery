"""
functions.py — NBA 3-2-1 Draft Lottery logic
==============================================
Input model (per team):
  team   : str
  wins   : int  (0-82; losses = 82-wins)
  conf   : "E" | "W"
  order  : int  (tiebreaker index, 0 = worst when tied; set by drag-to-reorder)

Pipeline:
  1. rank_all_teams()   → sort 30 teams by wins asc, ties broken by .order
  2. assign_statuses()  → auto-label each team's lottery role
  3. build_lottery_pool() → 16 teams with ball counts
  4. apply_history_constraints() → flag / block teams that broke back-to-back / top-5 rules
  5. run_lottery()      → draw all 16 picks

3-2-1 Ball counts (37 total, 16 teams):
  Relegation zone (3 worst non-playoff)    → 2 balls each   ( 6)
  Mid zone (4th–10th worst non-playoff)    → 3 balls each   (21)
  Play-in 9/10 seeds (both confs)          → 2 balls each   ( 8)
  Play-in 7/8 loser (both confs)           → 1 ball each    ( 2)
  ─────────────────────────────────────────────────────────  37 ✓

Status assignment from wins ranking (league-wide, not per-conf):
  Rank 1–6  each conf (top 12 total) → playoff
  Rank 7-8  each conf (next 4)       → playin_high (7/8 seed; winner→playoff, loser→1 ball)
  Rank 9-10 each conf (next 4)       → playin_low  (9/10 seed; always 2 balls)
  All remaining (10 teams)           → lottery (2 or 3 balls by rank)

"Rank" here = within-conference rank by wins. Because the NBA is conference-based,
we rank within each conference then merge for the relegation/mid split.
"""
import random
from copy import deepcopy


# ── Default team list (wins from 2025-26 season) ───────────────────────────

ALL_TEAMS = [
    # Eastern Conference
    {"team": "Detroit Pistons",       "conf": "E", "wins": 60},
    {"team": "Boston Celtics",         "conf": "E", "wins": 56},
    {"team": "New York Knicks",        "conf": "E", "wins": 53},
    {"team": "Cleveland Cavaliers",    "conf": "E", "wins": 52},
    {"team": "Atlanta Hawks",          "conf": "E", "wins": 46},
    {"team": "Toronto Raptors",        "conf": "E", "wins": 46},
    {"team": "Orlando Magic",          "conf": "E", "wins": 45},
    {"team": "Philadelphia 76ers",     "conf": "E", "wins": 45},
    {"team": "Charlotte Hornets",      "conf": "E", "wins": 44},
    {"team": "Miami Heat",             "conf": "E", "wins": 43},
    {"team": "LA Clippers",           "conf": "E", "wins": 42},
    {"team": "Milwaukee Bucks",        "conf": "E", "wins": 32},
    {"team": "Chicago Bulls",          "conf": "E", "wins": 31},
    {"team": "Brooklyn Nets",          "conf": "E", "wins": 20},
    {"team": "Washington Wizards",     "conf": "E", "wins": 17},
    # Western Conference
    {"team": "Oklahoma City Thunder",  "conf": "W", "wins": 64},
    {"team": "San Antonio Spurs",      "conf": "W", "wins": 62},
    {"team": "Denver Nuggets",         "conf": "W", "wins": 54},
    {"team": "Los Angeles Lakers",     "conf": "W", "wins": 53},
    {"team": "Houston Rockets",        "conf": "W", "wins": 52},
    {"team": "Minnesota Timberwolves", "conf": "W", "wins": 49},
    {"team": "Portland Trail Blazers", "conf": "W", "wins": 42},
    {"team": "Phoenix Suns",           "conf": "W", "wins": 45},
    {"team": "Golden State Warriors",  "conf": "W", "wins": 37},
    {"team": "New Orleans Pelicans",   "conf": "W", "wins": 26},
    {"team": "Dallas Mavericks",       "conf": "W", "wins": 26},
    {"team": "Memphis Grizzlies",      "conf": "W", "wins": 25},
    {"team": "Sacramento Kings",       "conf": "W", "wins": 22},
    {"team": "Utah Jazz",              "conf": "W", "wins": 22},
    {"team": "Indiana Pacers",         "conf": "W", "wins": 19},
]

# For the default 7v8 play-in result (real 2025-26):
# East: Orlando beat Philly  → Philly = 7v8 loser
# West: Portland beat Suns   → Suns   = 7v8 loser
DEFAULT_7V8_LOSERS = {"E": "Philadelphia 76ers", "W": "Phoenix Suns"}


def get_default_teams():
    """Return a deep copy of ALL_TEAMS with tiebreaker orders assigned."""
    teams = deepcopy(ALL_TEAMS)
    # Assign initial order within each conf (index in the list = default order)
    conf_counts = {"E": 0, "W": 0}
    for t in teams:
        t["order"] = conf_counts[t["conf"]]
        conf_counts[t["conf"]] += 1
    return teams


def rank_teams_in_conf(teams: list, conf: str) -> list:
    """
    Sort one conference's teams: most wins first (seed 1 = best).
    Ties broken by .order (lower order = placed higher by user drag).
    Returns list sorted best → worst (seed 1 = index 0).
    """
    conf_teams = [t for t in teams if t["conf"] == conf]
    return sorted(conf_teams, key=lambda t: (-t["wins"], t["order"]))


def assign_statuses(teams: list, loser_7v8: dict) -> list:
    """
    Given flat team list + loser_7v8 = {"E": team_name, "W": team_name},
    assign each team's lottery status and conference seed.

    loser_7v8 identifies which of the two 7/8-seeded teams lost the play-in game.
    The winner is still in the playoffs; the loser enters lottery with 1 ball.

    Returns enriched team list.
    """
    result = []
    for conf in ("E", "W"):
        ranked = rank_teams_in_conf(teams, conf)
        for seed_1based, team in enumerate(ranked, start=1):
            t = deepcopy(team)
            t["seed"] = seed_1based

            if seed_1based <= 6:
                t["status"] = "playoff"
            elif seed_1based in (7, 8):
                # Was this team the 7v8 loser?
                if t["team"] == loser_7v8.get(conf):
                    t["status"] = "playin_7_8_loser"
                else:
                    t["status"] = "playin_winner"
            elif seed_1based in (9, 10):
                t["status"] = "playin_9_10"
            else:
                t["status"] = "lottery"

            result.append(t)

    return result


def build_lottery_pool(enriched_teams: list) -> list:
    """
    Build the 16-team lottery pool with ball counts and odds.
    Requires enriched_teams from assign_statuses().
    """
    # 10 non-playoff teams — rank by wins asc (fewest wins = worst)
    lottery_raw = [t for t in enriched_teams if t["status"] == "lottery"]
    lottery_sorted = sorted(lottery_raw, key=lambda t: (t["wins"], t["order"]))

    pool = []
    for i, team in enumerate(lottery_sorted):
        rank_from_worst = i + 1  # 1 = worst
        balls = 2 if rank_from_worst <= 3 else 3
        zone  = "relegation" if rank_from_worst <= 3 else "mid"
        pool.append({**team, "balls": balls, "zone": zone, "lottery_rank": rank_from_worst})

    # 9/10 play-in seeds — 2 balls each
    for t in enriched_teams:
        if t["status"] == "playin_9_10":
            pool.append({**t, "balls": 2, "zone": "playin"})

    # 7/8 play-in loser — 1 ball each
    for t in enriched_teams:
        if t["status"] == "playin_7_8_loser":
            pool.append({**t, "balls": 1, "zone": "playin"})

    total = sum(t["balls"] for t in pool)
    for t in pool:
        t["total_balls"] = total
        t["odds"]        = round((t["balls"] / total) * 100, 1) if total > 0 else 0

    return pool


# ── History constraint logic ────────────────────────────────────────────────

def check_history_constraints(team_name: str, history: list, pick_num: int) -> dict:
    """
    Check whether awarding `pick_num` to `team_name` violates the rules.

    history: list of past lottery results, newest-first:
      [
        {"year": 2026, "picks": {"Team A": 1, "Team B": 3, ...}},
        {"year": 2025, "picks": {...}},
        ...
      ]

    Returns:
      {
        "blocked": bool,
        "reason": str | None,
        "warning": str | None,   # not blocked but flagged
      }
    """
    if not history:
        return {"blocked": False, "reason": None, "warning": None}

    # Rule 1: No back-to-back #1 overall picks
    if pick_num == 1 and len(history) >= 1:
        last_year = history[0]
        if last_year["picks"].get(team_name) == 1:
            return {
                "blocked": True,
                "reason": f"{team_name} won Pick #1 last year and cannot win it again.",
                "warning": None,
            }

    # Rule 2: No top-5 picks in 3 consecutive years
    if pick_num <= 5 and len(history) >= 2:
        prev1 = history[0]["picks"].get(team_name, 99)
        prev2 = history[1]["picks"].get(team_name, 99)
        if prev1 <= 5 and prev2 <= 5:
            return {
                "blocked": True,
                "reason": f"{team_name} had a top-5 pick in each of the last 2 years "
                          f"(#{prev1} and #{prev2}) and cannot receive another.",
                "warning": None,
            }

    # Soft warning: already had a top-5 last year and is in top-5 again
    if pick_num <= 5 and len(history) >= 1:
        prev1 = history[0]["picks"].get(team_name, 99)
        if prev1 <= 5:
            return {
                "blocked": False,
                "reason": None,
                "warning": f"{team_name} also had a top-5 pick last year (#{prev1}). "
                           "One more consecutive year will trigger a block.",
            }

    return {"blocked": False, "reason": None, "warning": None}


def apply_history_constraints(results: list, history: list) -> list:
    """
    Scan lottery results and annotate each pick with constraint info.
    Blocked picks are flagged but NOT re-drawn here — the UI handles display.
    """
    annotated = []
    for r in results:
        constraint = check_history_constraints(r["team"], history, r["pick"])
        annotated.append({**r, "constraint": constraint})
    return annotated


def run_lottery(pool: list, history: list) -> list:
    """
    Draw all 16 picks with weighted lottery. Applies history constraints:
    - Blocked teams (back-to-back #1 or 3-consecutive top-5) are skipped for
      that position and the next eligible team is drawn instead. The blocked
      team is inserted at the end of the range it was blocked from.
    Returns annotated results.
    """
    weighted = []
    for team in pool:
        weighted.extend([team["team"]] * team["balls"])

    meta    = {t["team"]: t for t in pool}
    results = []
    picked  = set()
    deferred = []   # teams bumped down due to rule violations

    for pick_num in range(1, len(pool) + 1):
        # Try to draw; keep re-drawing if the winner is blocked
        eligible_pool = [n for n in weighted if n not in picked]
        if not eligible_pool:
            break

        winner = None
        attempts = 0
        while eligible_pool:
            candidate = random.choice(eligible_pool)
            constraint = check_history_constraints(candidate, history, pick_num)
            if not constraint["blocked"]:
                winner = candidate
                break
            else:
                # Remove this candidate from this draw and defer them
                eligible_pool = [n for n in eligible_pool if n != candidate]
                if candidate not in [d["team"] for d in deferred]:
                    deferred.append({**meta[candidate], "blocked_from": pick_num,
                                     "constraint": constraint})
                attempts += 1
                if attempts > 50:  # safety valve
                    winner = candidate  # accept it anyway
                    break

        if winner is None:
            # No eligible team left — take first deferred
            if deferred:
                winner = deferred[0]["team"]
                deferred = deferred[1:]
            else:
                break

        picked.add(winner)
        m = meta[winner]
        constraint = check_history_constraints(winner, history, pick_num)
        results.append({
            "pick":       pick_num,
            "team":       winner,
            "balls":      m["balls"],
            "wins":       m["wins"],
            "conf":       m["conf"],
            "seed":       m["seed"],
            "zone":       m["zone"],
            "constraint": constraint,
        })

    # Insert any remaining deferred teams at the end
    for d in deferred:
        if d["team"] not in picked:
            m = meta[d["team"]]
            results.append({
                "pick":       len(results) + 1,
                "team":       d["team"],
                "balls":      m["balls"],
                "wins":       m["wins"],
                "conf":       m["conf"],
                "seed":       m["seed"],
                "zone":       m["zone"],
                "constraint": d["constraint"],
            })
            picked.add(d["team"])

    return results
