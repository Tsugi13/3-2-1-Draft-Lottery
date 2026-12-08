"""Request validation — nothing from the client reaches the lottery logic unchecked."""
import re

APP_NAME = "nba-3-2-1-draft-lottery"
MAX_DRAFT_YEARS = 20
ZONES = ("relegation", "mid", "playin")

_INT_RE = re.compile(r"^-?\d+$")


class ValidationError(Exception):
    status = 400

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _to_int(v):
    """Whole numbers only. Accepts 55, 55.0 and "55"; rejects bools, NaN, "abc"."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and _INT_RE.match(v.strip()):
        return int(v)
    return None


def parse_teams(raw):
    if not isinstance(raw, list):
        raise ValidationError("teams must be an array")
    if len(raw) != 30:
        raise ValidationError("teams must contain exactly 30 teams")

    seen, counts, teams = set(), {"E": 0, "W": 0}, []
    for i, t in enumerate(raw):
        if not isinstance(t, dict):
            raise ValidationError(f"teams[{i}] must be an object")
        name = t.get("team")
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > 60:
            raise ValidationError(f"teams[{i}].team must be a name up to 60 characters")
        if name in seen:
            raise ValidationError(f"duplicate team: {name}")
        seen.add(name)

        conf = t.get("conf")
        if conf not in ("E", "W"):
            raise ValidationError(f'{name}: conf must be "E" or "W"')

        wins = _to_int(t.get("wins"))
        if wins is None or not 0 <= wins <= 82:
            raise ValidationError(f"{name}: wins must be a whole number from 0 to 82")

        order = i if t.get("order") is None else _to_int(t.get("order"))
        if order is None or not 0 <= order <= 999:
            raise ValidationError(f"{name}: invalid order")

        counts[conf] += 1
        teams.append({"team": name, "conf": conf, "wins": wins, "order": order})

    if counts["E"] != 15 or counts["W"] != 15:
        raise ValidationError("each conference needs exactly 15 teams")
    return teams


def parse_losers(raw):
    raw = raw if isinstance(raw, dict) else {}
    return {c: raw[c] if isinstance(raw.get(c), str) else None for c in ("E", "W")}


def parse_picks(raw, label="picks"):
    """{team: pick} with picks as whole numbers 1-30."""
    if not isinstance(raw, dict):
        raise ValidationError(f"{label}.picks must be an object")
    if not 0 < len(raw) <= 30:
        raise ValidationError(f"{label}.picks must have between 1 and 30 entries")
    picks = {}
    for team, p in raw.items():
        n = _to_int(p)
        if n is None or not 1 <= n <= 30:
            raise ValidationError(f"{label}: pick for {team} must be 1-30")
        picks[str(team)[:60]] = n
    return picks


def parse_year_value(raw):
    year = _to_int(raw)
    if year is None or not 1947 <= year <= 2200:
        raise ValidationError("year is invalid")
    return year


def parse_history(raw):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 50:
        raise ValidationError("history must be an array of up to 50 years")

    years, history = set(), []
    for i, h in enumerate(raw):
        year = _to_int(h.get("year")) if isinstance(h, dict) else None
        if year is None or not 1947 <= year <= 2200:
            raise ValidationError(f"history[{i}].year is invalid")
        if year in years:
            raise ValidationError(f"history has duplicate year {year}")
        years.add(year)

        picks = parse_picks(h.get("picks"), f"history[{i}]")
        history.append({"year": year, "picks": picks})

    return sorted(history, key=lambda h: -h["year"])


# ── Import / export ──────────────────────────────────────────────────────────
# A file picked by the user is untrusted: every field is checked and re-built from known keys,
# so nothing unexpected is stored (and later shown in the page).
def _name(v, label, max_len=60):
    v = v.strip() if isinstance(v, str) else ""
    if not v or len(v) > max_len:
        raise ValidationError(f"{label} must be text up to {max_len} characters")
    return v


def _int_in(v, lo, hi, label):
    n = _to_int(v)
    if n is None or not lo <= n <= hi:
        raise ValidationError(f"{label} must be a whole number from {lo} to {hi}")
    return n


def _note(v, label):
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > 300:
        raise ValidationError(f"{label} must be text up to 300 characters")
    return v


def parse_standings(raw):
    if not isinstance(raw, dict):
        raise ValidationError("standings must be an object")
    return {"teams": parse_teams(raw.get("teams")), "loser_7v8": parse_losers(raw.get("loser_7v8"))}


def parse_last_draw(raw):
    if not isinstance(raw, dict):
        raise ValidationError("last_draw must be an object")
    year = parse_year_value(raw.get("year"))
    drawn_at = raw.get("drawn_at")
    results_raw = raw.get("results")
    if not isinstance(results_raw, list) or not 1 <= len(results_raw) <= 30:
        raise ValidationError("last_draw.results must be a list of 1 to 30 picks")

    results, teams, picks = [], set(), set()
    for i, r in enumerate(results_raw):
        label = f"last_draw.results[{i}]"
        if not isinstance(r, dict):
            raise ValidationError(f"{label} must be an object")
        team = _name(r.get("team"), f"{label}.team")
        pick = _int_in(r.get("pick"), 1, 30, f"{label}.pick")
        if team in teams or pick in picks:
            raise ValidationError(f"{label}: duplicate team or pick")
        teams.add(team)
        picks.add(pick)
        if r.get("conf") not in ("E", "W"):
            raise ValidationError(f'{label}.conf must be "E" or "W"')
        if r.get("zone") not in ZONES:
            raise ValidationError(f"{label}.zone is invalid")
        c = r.get("constraint") or {}
        if not isinstance(c, dict) or not isinstance(c.get("blocked", False), bool):
            raise ValidationError(f"{label}.constraint is invalid")
        results.append({
            "pick": pick,
            "team": team,
            "balls": _int_in(r.get("balls"), 1, 3, f"{label}.balls"),
            "wins": _int_in(r.get("wins"), 0, 82, f"{label}.wins"),
            "conf": r["conf"],
            "seed": _int_in(r.get("seed"), 1, 15, f"{label}.seed"),
            "zone": r["zone"],
            "constraint": {
                "blocked": c.get("blocked", False),
                "reason": _note(c.get("reason"), f"{label}.constraint.reason"),
                "warning": _note(c.get("warning"), f"{label}.constraint.warning"),
            },
        })
    return {"year": year, "drawn_at": drawn_at[:40] if isinstance(drawn_at, str) else None, "results": results}


def parse_drafts(raw):
    """{"2027": {"standings": ..., "last_draw": ...}} -> {2027: {...}} with everything validated."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError("drafts must be an object keyed by year")
    if len(raw) > MAX_DRAFT_YEARS:
        raise ValidationError(f"A profile can keep up to {MAX_DRAFT_YEARS} draft years (this file has {len(raw)}).")
    out = {}
    for key, d in raw.items():
        try:
            year = parse_year_value(key)
            if year in out:
                raise ValidationError("duplicate draft year")
            if not isinstance(d, dict):
                raise ValidationError("must be an object")
            standings, last = d.get("standings"), d.get("last_draw")
            out[year] = {
                "standings": parse_standings(standings) if standings else None,
                "last_draw": parse_last_draw(last) if last else None,
            }
        except ValidationError as err:
            raise ValidationError(f"drafts[{key}]: {err.message}") from None
    return out


def parse_import(raw, default_year):
    """
    Accepts an export from this app, the raw per-user file the server keeps, or a file from the
    older single-year format. Returns {"drafts": {year: {...}}, "history": [...], "active_year": int|None}.
    """
    if not isinstance(raw, dict):
        raise ValidationError("The file must contain a JSON object.")
    if raw.get("app") not in (None, APP_NAME):
        raise ValidationError("This file wasn't exported from this app.")
    if not any(k in raw for k in ("drafts", "history", "standings", "last_draw")):
        raise ValidationError("This doesn't look like a Draft Lottery export.")

    if "drafts" in raw:
        drafts_raw = raw["drafts"]
    elif raw.get("standings") or raw.get("last_draw"):          # older single-year file
        last = raw.get("last_draw")
        year = _to_int(last.get("year")) if isinstance(last, dict) else None
        drafts_raw = {str(year or default_year): {"standings": raw.get("standings"), "last_draw": last}}
    else:
        drafts_raw = None

    drafts = parse_drafts(drafts_raw)
    active = _to_int(raw.get("active_year"))
    return {"drafts": drafts, "history": parse_history(raw.get("history")), "active_year": active if active in drafts else None}
