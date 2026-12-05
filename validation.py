"""Request validation — nothing from the client reaches the lottery logic unchecked."""
import re
from datetime import date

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


def parse_year(raw, history):
    if raw is None:
        return history[0]["year"] + 1 if history else date.today().year + 1
    year = _to_int(raw)
    if year is None or not 1947 <= year <= 2200:
        raise ValidationError("year is invalid")
    return year
