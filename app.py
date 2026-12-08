import copy
import json
import os
from datetime import datetime, timezone

from flask import Flask, Response, abort, g, jsonify, render_template, request
from flask_compress import Compress
from werkzeug.exceptions import HTTPException, NotFound

import functions as fn
from storage import SCHEMA_VERSION, StoreFullError, UserStore, is_valid_key, new_key, short_id
from validation import (APP_NAME, MAX_DRAFT_YEARS, ValidationError, parse_history, parse_import,
                        parse_last_draw, parse_losers, parse_picks, parse_standings, parse_teams,
                        parse_year_value)

COOKIE_NAME = "lottery_key"
COOKIE_MAX_AGE = 365 * 24 * 3600
MAX_HISTORY_YEARS = 50
SMALL_BODY_LIMIT = 64 * 1024          # every endpoint except /api/import
IMPORT_MAX_BYTES = 1024 * 1024        # a full 20-year profile is roughly 200 KB
ROOT = os.path.dirname(os.path.abspath(__file__))


class AtCapacity(HTTPException):
    code = 503
    description = "The server cannot store more profiles right now."


def create_app(data_dir=None, max_users=None, retention_days=None):
    app = Flask(__name__)
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)
    app.config["MAX_CONTENT_LENGTH"] = IMPORT_MAX_BYTES
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600 if os.environ.get("FLASK_ENV") == "production" else 0
    app.json.sort_keys = False
    Compress(app)

    store = UserStore(
        data_dir or os.environ.get("DRAFT_LOTTERY_DATA_DIR") or os.path.join(ROOT, "data", "users"),
        max_users=max_users or int(os.environ.get("DRAFT_LOTTERY_MAX_USERS", 50_000)),
    )
    store.prune(retention_days or int(os.environ.get("DRAFT_LOTTERY_RETENTION_DAYS", 365)))
    app.extensions["store"] = store

    static_dir = os.path.join(app.root_path, "static")

    # ── identity: a random key in an HttpOnly cookie ─────────────────────────
    @app.before_request
    def identify():
        if request.endpoint == "static":
            return
        key = request.cookies.get(COOKIE_NAME)
        g.key_is_new = not is_valid_key(key)       # missing, malformed or forged-looking → issue a fresh one
        g.user_key = new_key() if g.key_is_new else key
        if request.path.startswith("/api/") and request.path != "/api/import" \
                and (request.content_length or 0) > SMALL_BODY_LIMIT:
            abort(413)

    @app.after_request
    def set_key_cookie(resp):
        # issue on first contact; keep it alive (sliding expiry) whenever the app loads its state
        if "user_key" in g and (g.key_is_new or request.path == "/api/state"):
            resp.set_cookie(COOKIE_NAME, g.user_key, max_age=COOKIE_MAX_AGE, path="/",
                            httponly=True, samesite="Lax", secure=request.is_secure)
        return resp

    def require_cookie():
        """State-changing calls need a key the browser already holds, so a client that
        refuses cookies can't spawn a new profile on every request."""
        if g.key_is_new:
            raise ValidationError("Cookies must be enabled to save your data.")

    @app.context_processor
    def asset_version():
        """Cache-busting ?v=<mtime> so browsers pick up edited CSS/JS immediately."""
        def asset_v(name):
            try:
                return int(os.path.getmtime(os.path.join(static_dir, name)))
            except OSError:
                return 0
        return {"asset_v": asset_v}

    # ── helpers ──────────────────────────────────────────────────────────────
    def json_body():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValidationError("Request body must be a JSON object")
        return body

    # ── per-user data model ──────────────────────────────────────────────────
    # record["drafts"]["2027"] = {"standings": ..., "last_draw": ...}: each draft year has its own
    # standings and draw. record["history"] is shared, so the protection rules carry across years.
    def drafts_of(record):
        d = record.get("drafts")
        return d if isinstance(d, dict) else {}

    def years_of(record):
        years = sorted(int(k) for k in drafts_of(record) if str(k).isdigit())
        return years or [fn.default_draft_year()]       # a user with no saved draft still has one open

    def active_year_of(record, years):
        y = record.get("active_year")
        default = fn.default_draft_year()
        return y if y in years else default if default in years else years[-1]

    def draft_of(record, year):
        d = drafts_of(record).get(str(year))
        return d if isinstance(d, dict) else {}

    def saved_standings(record, year):
        """This year's saved standings, or the defaults. A hand-damaged file falls back to defaults."""
        s = draft_of(record, year).get("standings")
        if s:
            try:
                return parse_teams(s.get("teams")), parse_losers(s.get("loser_7v8"))
            except (ValidationError, AttributeError):
                pass
        return fn.get_default_teams(), dict(fn.DEFAULT_7V8_LOSERS)

    def saved_history(record):
        try:
            return parse_history(record.get("history"))
        except ValidationError:
            return []

    def standings_payload(teams, losers):
        return {"teams": teams, **fn.analyze(teams, losers)}

    def history_payload(history):
        return {"history": fn.annotate_history(history)}

    def state_payload(record, year):
        teams, losers = saved_standings(record, year)
        return {
            "user": {"id": short_id(g.user_key), "returning": not g.key_is_new and store.exists(g.user_key)},
            "years": years_of(record),
            "active_year": year,
            "standings": standings_payload(teams, losers),
            **history_payload(saved_history(record)),
            "last_draw": draft_of(record, year).get("last_draw"),
        }

    def materialize(record):
        """Make the implicit default year a real entry before the set of years changes. Returns the years."""
        if not isinstance(record.get("drafts"), dict):
            record["drafts"] = {}
        years = years_of(record)
        for y in years:
            record["drafts"].setdefault(str(y), {"standings": None, "last_draw": None})
        return years

    def draft_entry(record, year):
        if year not in materialize(record):
            raise NotFound("That draft year doesn't exist.")
        return record["drafts"][str(year)]

    def write(mutate):
        try:
            return store.update(g.user_key, mutate)
        except StoreFullError:
            raise AtCapacity()

    # ── pages ────────────────────────────────────────────────────────────────
    @app.get("/")
    def index():
        return render_template("index.html")

    # ── API: state ───────────────────────────────────────────────────────────
    @app.get("/api/state")
    def api_state():
        """Everything the page needs for one draft year, in one call. Reads only — never creates a file."""
        record = store.load(g.user_key)
        years = years_of(record)
        asked = request.args.get("year")
        year = parse_year_value(asked) if asked else active_year_of(record, years)
        if year not in years:
            raise NotFound("That draft year doesn't exist.")
        resp = jsonify(state_payload(record, year))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── API: draft years ─────────────────────────────────────────────────────
    @app.put("/api/active-year")
    def api_active_year():
        """Open a draft year — creating it first if it's new — and remember it as the user's current one."""
        require_cookie()
        year = parse_year_value(json_body().get("year"))

        def mutate(record):
            years = materialize(record)
            if year not in years:
                if len(years) >= MAX_DRAFT_YEARS:
                    raise ValidationError(f"You can keep up to {MAX_DRAFT_YEARS} draft years.")
                record["drafts"][str(year)] = {"standings": None, "last_draw": None}
            record["active_year"] = year

        return jsonify(state_payload(write(mutate), year))

    @app.delete("/api/years/<int:year>")
    def api_delete_year(year):
        """Removes a draft year with its standings and draw. History is kept."""
        require_cookie()
        parse_year_value(year)

        def mutate(record):
            years = materialize(record)
            if year not in years:
                return
            if len(years) == 1:
                raise ValidationError("At least one draft year is required.")
            del record["drafts"][str(year)]
            rest = [y for y in years if y != year]
            if record.get("active_year") not in rest:
                record["active_year"] = next((y for y in rest if y > year), rest[-1])

        record = write(mutate)
        return jsonify(state_payload(record, active_year_of(record, years_of(record))))

    # ── API: one draft year's standings, draw ────────────────────────────────
    @app.put("/api/years/<int:year>/standings")
    def api_put_standings(year):
        require_cookie()
        parse_year_value(year)
        body = json_body()
        teams = parse_teams(body.get("teams"))
        payload = standings_payload(teams, parse_losers(body.get("loser_7v8")))
        write(lambda r: draft_entry(r, year).update(
            standings={"teams": teams, "loser_7v8": payload["loser_7v8"]}))
        return jsonify(payload)

    @app.delete("/api/years/<int:year>/standings")
    def api_reset_standings(year):
        require_cookie()
        parse_year_value(year)
        record = store.load(g.user_key)
        if year not in years_of(record):
            raise NotFound("That draft year doesn't exist.")
        if year in {int(k) for k in drafts_of(record) if str(k).isdigit()}:
            try:
                store.update(g.user_key, lambda r: draft_entry(r, year).update(standings=None), create=False)
            except StoreFullError:
                pass
        return jsonify(standings_payload(fn.get_default_teams(), dict(fn.DEFAULT_7V8_LOSERS)))

    @app.post("/api/years/<int:year>/lottery")
    def api_lottery(year):
        """Draws that year using the user's saved standings for it and their history; stores the result."""
        require_cookie()
        parse_year_value(year)
        record = store.load(g.user_key)
        if year not in years_of(record):
            raise NotFound("That draft year doesn't exist.")
        teams, losers = saved_standings(record, year)
        history = saved_history(record)
        analysis = fn.analyze(teams, losers)
        results = fn.run_lottery(analysis["pool"], history, year)
        last_draw = {"year": year, "drawn_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "results": results}
        write(lambda r: draft_entry(r, year).update(last_draw=last_draw))
        return jsonify({"results": results, "pool": analysis["pool"], "loser_7v8": analysis["loser_7v8"], "year": year})

    @app.post("/api/years/<int:year>/save-draw")
    def api_save_draw(year):
        """Moves that year's last draw into history (taken from the server's copy, not the client's)."""
        require_cookie()
        parse_year_value(year)
        draw = draft_of(store.load(g.user_key), year).get("last_draw")
        if not draw:
            raise ValidationError("There is no draw to save for that year yet.")
        entry = {"year": year, "picks": {r["team"]: r["pick"] for r in draw["results"]}}
        record = write(lambda r: put_history_entry(r, entry))
        return jsonify(history_payload(saved_history(record)))

    # ── API: history (completed drafts; the protection rules read it) ────────
    def put_history_entry(record, entry):
        history = [h for h in saved_history(record) if h["year"] != entry["year"]] + [entry]
        history.sort(key=lambda h: -h["year"])
        if len(history) > MAX_HISTORY_YEARS:
            raise ValidationError(f"History is limited to {MAX_HISTORY_YEARS} years.")
        record["history"] = history

    @app.put("/api/history/<int:year>")
    def api_put_history(year):
        require_cookie()
        entry = {"year": parse_year_value(year), "picks": parse_picks(json_body().get("picks"))}
        record = write(lambda r: put_history_entry(r, entry))
        return jsonify(history_payload(saved_history(record)))

    @app.delete("/api/history/<int:year>")
    def api_delete_history(year):
        require_cookie()
        record = store.update(g.user_key, lambda r: r.update(
            history=[h for h in saved_history(r) if h["year"] != year]), create=False)
        return jsonify(history_payload(saved_history(record)))

    # ── API: export / import the profile as a .json file ─────────────────────
    def export_payload(record):
        """The user's data as a portable file: no key, no internal timestamps, damaged pieces dropped."""
        drafts = {}
        for key, d in sorted(drafts_of(record).items()):
            if not str(key).isdigit() or not isinstance(d, dict):
                continue
            entry = {"standings": None, "last_draw": None}
            for field, parse in (("standings", parse_standings), ("last_draw", parse_last_draw)):
                try:
                    entry[field] = parse(d[field]) if d.get(field) else None
                except ValidationError:
                    pass
            drafts[str(int(key))] = entry
        active = record.get("active_year")
        return {
            "app": APP_NAME,
            "schema": SCHEMA_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "active_year": active if isinstance(active, int) else None,
            "drafts": drafts,
            "history": saved_history(record),
        }

    @app.get("/api/export")
    def api_export():
        body = json.dumps(export_payload(store.load(g.user_key)), indent=2, ensure_ascii=False)
        return Response(body, mimetype="application/json", headers={
            "Content-Disposition": f'attachment; filename="draft-lottery-{datetime.now(timezone.utc):%Y-%m-%d}.json"',
            "Cache-Control": "no-store",
        })

    def prepare_import(raw):
        imported = parse_import(raw, fn.default_draft_year())
        for d in imported["drafts"].values():                   # settle a 7v8 loser that no longer fits the standings
            if d["standings"]:
                d["standings"]["loser_7v8"] = fn.analyze(d["standings"]["teams"], d["standings"]["loser_7v8"])["loser_7v8"]
        return imported

    def stored_draft_years(record):
        return sorted(int(k) for k in drafts_of(record) if str(k).isdigit())

    def apply_import(record, imported, mode):
        if mode == "replace":
            drafts = dict(imported["drafts"])
            history = list(imported["history"])
            record["active_year"] = imported["active_year"]
        else:                                                    # merge: the file wins for years in both
            materialize(record)                                  # keep the implicit default year the user may be on
            drafts = {int(k): v for k, v in drafts_of(record).items() if str(k).isdigit()}
            drafts.update(imported["drafts"])
            by_year = {h["year"]: h for h in saved_history(record)}
            by_year.update({h["year"]: h for h in imported["history"]})
            history = list(by_year.values())
            if len(drafts) > MAX_DRAFT_YEARS:
                raise ValidationError(f"Merging would give you {len(drafts)} draft years; the limit is "
                                      f"{MAX_DRAFT_YEARS}. Remove some first, or use Replace.")
            if len(history) > MAX_HISTORY_YEARS:
                raise ValidationError(f"Merging would give you {len(history)} history years; the limit is "
                                      f"{MAX_HISTORY_YEARS}. Remove some first, or use Replace.")
        record["drafts"] = {str(y): drafts[y] for y in sorted(drafts)}
        record["history"] = sorted(history, key=lambda h: -h["year"])

    def import_summary(record, imported, mode):
        have_drafts = stored_draft_years(record)
        have_history = sorted(h["year"] for h in saved_history(record))
        in_drafts = sorted(imported["drafts"])
        in_history = sorted(h["year"] for h in imported["history"])
        replace = mode == "replace"
        return {
            "draft_years": in_drafts,
            "history_years": in_history,
            "draws": [y for y in in_drafts if imported["drafts"][y]["last_draw"]],
            # what the import overwrites (merge) or throws away (replace)
            "affects": {
                "draft_years": have_drafts if replace else [y for y in in_drafts if y in have_drafts],
                "history_years": have_history if replace else [y for y in in_history if y in have_history],
            },
        }

    @app.post("/api/import")
    def api_import():
        """
        {"mode": "merge"|"replace", "data": <file contents>, "dry_run": bool}
        dry_run validates the file and reports what would change without writing anything.
        """
        require_cookie()
        body = json_body()
        mode = body.get("mode", "merge")
        if mode not in ("merge", "replace"):
            raise ValidationError('mode must be "merge" or "replace"')
        imported = prepare_import(body.get("data"))
        record = store.load(g.user_key)
        summary = import_summary(record, imported, mode)
        if body.get("dry_run") is True:
            apply_import(copy.deepcopy(record), imported, mode)      # surfaces limit errors, writes nothing
            return jsonify({"dry_run": True, "mode": mode, "summary": summary})
        record = write(lambda r: apply_import(r, imported, mode))
        return jsonify({**state_payload(record, active_year_of(record, years_of(record))), "imported": summary})

    # ── errors ───────────────────────────────────────────────────────────────
    @app.errorhandler(ValidationError)
    def validation_error(err):
        return jsonify({"error": err.message}), 400

    @app.errorhandler(HTTPException)
    def http_error(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Request too large" if err.code == 413 else err.description}), err.code
        return err

    @app.errorhandler(Exception)
    def unexpected(err):
        app.logger.exception(err)
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal server error"}), 500
        return "Internal server error", 500

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="127.0.0.1", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
