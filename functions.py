"""
functions.py — NBA 3-2-1 Draft Lottery logic.

Team model (dict): {"team": str, "wins": int 0-82, "conf": "E"|"W", "order": int}
`order` is the tiebreaker (lower = placed higher when wins are equal).

3-2-1 balls (37 total, 16 teams):
    relegation (3 worst non-playoff teams) -> 2 balls each
    mid (next 7 worst non-playoff teams)   -> 3 balls each
    play-in 9/10 seeds (both conferences)  -> 2 balls each
    7v8 play-in losers (both conferences)  -> 1 ball each
"""
import math
import random
from datetime import date

CONFS = ("E", "W")

ALL_TEAMS = [
    # Eastern Conference
    {"team": "Detroit Pistons",        "conf": "E", "wins": 60},
    {"team": "Boston Celtics",         "conf": "E", "wins": 56},
    {"team": "New York Knicks",        "conf": "E", "wins": 53},
    {"team": "Cleveland Cavaliers",    "conf": "E", "wins": 52},
    {"team": "Atlanta Hawks",          "conf": "E", "wins": 46},
    {"team": "Toronto Raptors",        "conf": "E", "wins": 46},
    {"team": "Orlando Magic",          "conf": "E", "wins": 45},
    {"team": "Philadelphia 76ers",     "conf": "E", "wins": 45},
    {"team": "Charlotte Hornets",      "conf": "E", "wins": 44},
    {"team": "Miami Heat",             "conf": "E", "wins": 43},
    {"team": "Milwaukee Bucks",        "conf": "E", "wins": 32},
    {"team": "Chicago Bulls",          "conf": "E", "wins": 31},
    {"team": "Brooklyn Nets",          "conf": "E", "wins": 20},
    {"team": "Indiana Pacers",         "conf": "E", "wins": 19},
    {"team": "Washington Wizards",     "conf": "E", "wins": 17},
    # Western Conference
    {"team": "Oklahoma City Thunder",  "conf": "W", "wins": 64},
    {"team": "San Antonio Spurs",      "conf": "W", "wins": 62},
    {"team": "Denver Nuggets",         "conf": "W", "wins": 54},
    {"team": "Los Angeles Lakers",     "conf": "W", "wins": 53},
    {"team": "Houston Rockets",        "conf": "W", "wins": 52},
    {"team": "Minnesota Timberwolves", "conf": "W", "wins": 49},
    {"team": "Phoenix Suns",           "conf": "W", "wins": 45},
    {"team": "Portland Trail Blazers", "conf": "W", "wins": 42},
    {"team": "LA Clippers",            "conf": "W", "wins": 42},
    {"team": "Golden State Warriors",  "conf": "W", "wins": 37},
    {"team": "New Orleans Pelicans",   "conf": "W", "wins": 26},
    {"team": "Dallas Mavericks",       "conf": "W", "wins": 26},
    {"team": "Memphis Grizzlies",      "conf": "W", "wins": 25},
    {"team": "Sacramento Kings",       "conf": "W", "wins": 22},
    {"team": "Utah Jazz",              "conf": "W", "wins": 22},
]

DEFAULT_7V8_LOSERS = {"E": "Philadelphia 76ers", "W": "Phoenix Suns"}

# OS-level randomness: unpredictable and unbiased, plenty fast for 16 draws.
_SYSTEM_RANDOM = random.SystemRandom()


def default_draft_year(today=None):
    """The draft a new profile starts on: this year's until June, next year's after."""
    today = today or date.today()
    return today.year + (1 if today.month > 6 else 0)


def get_default_teams():
    counts = {"E": 0, "W": 0}
    teams = []
    for t in ALL_TEAMS:
        teams.append({**t, "order": counts[t["conf"]]})
        counts[t["conf"]] += 1
    return teams


def rank_teams_in_conf(teams, conf):
    """One conference, best -> worst (index 0 = seed 1). Ties: lower `order` first."""
    return sorted((t for t in teams if t["conf"] == conf), key=lambda t: (-t["wins"], t["order"]))


def resolve_losers(ranked, requested=None):
    """
    The 7v8 loser must be the seed-7 or seed-8 team. If the requested team is no
    longer there (wins were edited), fall back to seed 8 rather than silently
    dropping the ball from the pool.
    """
    requested = requested or {}
    out = {}
    for conf in CONFS:
        cands = [t["team"] for t in ranked[conf][6:8]]
        out[conf] = requested.get(conf) if requested.get(conf) in cands else (cands[-1] if cands else None)
    return out


def _status_for(seed, team, loser):
    if seed <= 6:
        return "playoff"
    if seed <= 8:
        return "playin_7_8_loser" if team == loser else "playin_winner"
    if seed <= 10:
        return "playin_9_10"
    return "lottery"


def _rank_all(teams):
    return {conf: rank_teams_in_conf(teams, conf) for conf in CONFS}


def _statuses_from(ranked, losers):
    out = []
    for conf in CONFS:
        for i, t in enumerate(ranked[conf]):
            seed = i + 1
            out.append({**t, "seed": seed, "status": _status_for(seed, t["team"], losers[conf])})
    return out


def assign_statuses(teams, requested_losers=None):
    ranked = _rank_all(teams)
    return _statuses_from(ranked, resolve_losers(ranked, requested_losers))


def build_lottery_pool(enriched):
    lottery = sorted((t for t in enriched if t["status"] == "lottery"), key=lambda t: (t["wins"], t["order"]))
    pool = [
        {**t, "balls": 2 if i < 3 else 3, "zone": "relegation" if i < 3 else "mid", "lottery_rank": i + 1}
        for i, t in enumerate(lottery)
    ]
    pool += [{**t, "balls": 2, "zone": "playin"} for t in enriched if t["status"] == "playin_9_10"]
    pool += [{**t, "balls": 1, "zone": "playin"} for t in enriched if t["status"] == "playin_7_8_loser"]

    total = sum(t["balls"] for t in pool)
    for t in pool:
        t["total_balls"] = total
        # floor(x + .5) rounds half up (Python's round() is banker's rounding)
        t["odds"] = math.floor(t["balls"] / total * 1000 + 0.5) / 10 if total else 0
    return pool


def analyze(teams, requested_losers=None):
    """Everything the UI needs from a single pass over the standings."""
    ranked = _rank_all(teams)
    losers = resolve_losers(ranked, requested_losers)
    enriched = _statuses_from(ranked, losers)
    pool = build_lottery_pool(enriched)
    by_team = {p["team"]: p for p in pool}
    for e in enriched:
        p = by_team.get(e["team"])
        if p:
            e["zone"], e["balls"] = p["zone"], p["balls"]
    return {
        "loser_7v8": losers,
        "enriched": enriched,
        "pool": pool,
        "total_balls": pool[0]["total_balls"] if pool else 0,
    }


# ── Protection rules ─────────────────────────────────────────────────────────
def _by_year(history):
    return {h["year"]: h["picks"] for h in (history or [])}


def _check(team, by_year, pick, year):
    none = {"blocked": False, "reason": None, "warning": None}
    if not by_year or year is None:
        return none
    p1 = by_year.get(year - 1, {}).get(team, 99)
    p2 = by_year.get(year - 2, {}).get(team, 99)

    if pick == 1 and p1 == 1:
        return {"blocked": True, "reason": f"{team} won Pick #1 last year and cannot win it again.", "warning": None}
    if pick <= 5 and p1 <= 5 and p2 <= 5:
        return {
            "blocked": True,
            "reason": f"{team} had a top-5 pick in each of the last 2 years (#{p1} and #{p2}) and cannot receive another.",
            "warning": None,
        }
    if pick <= 5 and p1 <= 5:
        return {
            "blocked": False,
            "reason": None,
            "warning": f"{team} also had a top-5 pick last year (#{p1}). One more consecutive year will trigger a block.",
        }
    return none


def check_history_constraints(team, history, pick, year):
    """
    Protection rules, judged by calendar year (not list position), so a gap in
    history is never mistaken for consecutive seasons.
      1. No #1 pick in back-to-back years.
      2. No top-5 pick in three consecutive years.
    history: [{"year": int, "picks": {team: pick}}] in any order.
    Returns {"blocked": bool, "reason": str|None, "warning": str|None}.
    """
    return _check(team, _by_year(history), pick, year)


# ── The draw ─────────────────────────────────────────────────────────────────
def draw_weighted(cands, rng):
    """Weighted choice by ball count: one random number, no ball list."""
    r = rng() * sum(c["balls"] for c in cands)
    for c in cands:
        r -= c["balls"]
        if r < 0:
            return c
    return cands[-1]


def run_lottery(pool, history, year, rng=_SYSTEM_RANDOM.random):
    """
    Draws every pick in order. For each pick, teams blocked by the protection
    rules are excluded and the winner is drawn by ball weight from the rest —
    the same distribution as "redraw until legal", with no retry loop.
    Blocked teams stay in the pool for later picks.
    """
    by_year = _by_year(history)
    remaining = list(pool)
    results = []
    pick = 0
    while remaining:
        pick += 1
        cands = [t for t in remaining if not _check(t["team"], by_year, pick, year)["blocked"]] or remaining
        winner = draw_weighted(cands, rng)
        remaining = [t for t in remaining if t is not winner]
        results.append({
            "pick": pick,
            "team": winner["team"],
            "balls": winner["balls"],
            "wins": winner["wins"],
            "conf": winner["conf"],
            "seed": winner["seed"],
            "zone": winner["zone"],
            "constraint": _check(winner["team"], by_year, pick, year),
        })
    return results


# ── History presentation ─────────────────────────────────────────────────────
def annotate_history(history, top_n=6):
    """
    History entries (newest first) with each top-N pick flagged by the same
    rules the draw uses: "blocked" (rule hit), "watch" (one more year blocks) or None.
    """
    entries = []
    for entry in sorted(history, key=lambda h: -h["year"]):
        top = sorted(entry["picks"].items(), key=lambda kv: kv[1])[:top_n]
        rows = []
        for team, pick in top:
            c = check_history_constraints(team, history, pick, entry["year"])
            rows.append({"team": team, "pick": pick, "flag": "blocked" if c["blocked"] else "watch" if c["warning"] else None})
        entries.append({"year": entry["year"], "picks": entry["picks"], "top": rows})
    return entries
