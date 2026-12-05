import os
from datetime import datetime, timezone

from flask import Flask, g, jsonify, render_template, request
from flask_compress import Compress
from werkzeug.exceptions import HTTPException

import functions as fn
from storage import StoreFullError, UserStore, is_valid_key, new_key, short_id
from validation import (ValidationError, parse_history, parse_losers, parse_picks,
                        parse_teams, parse_year, parse_year_value)

COOKIE_NAME = "lottery_key"
COOKIE_MAX_AGE = 365 * 24 * 3600
MAX_HISTORY_YEARS = 50
ROOT = os.path.dirname(os.path.abspath(__file__))


class AtCapacity(HTTPException):
    code = 503
    description = "The server cannot store more profiles right now."


def create_app(data_dir=None, max_users=None, retention_days=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024          # requests are tiny; reject anything bigger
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

    def saved_standings(record):
        """The user's saved standings, or the defaults. A hand-damaged file falls back to defaults."""
        s = record.get("standings")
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

    def write(mutate):
        try:
            return store.update(g.user_key, mutate)
        except StoreFullError:
            raise AtCapacity()

    # ── pages ────────────────────────────────────────────────────────────────
    @app.get("/")
    def index():
        return render_template("index.html")

    # ── API ──────────────────────────────────────────────────────────────────
    @app.get("/api/state")
    def api_state():
        """Everything the page needs in one call. Reads only — never creates a file."""
        record = store.load(g.user_key)
        teams, losers = saved_standings(record)
        history = saved_history(record)
        resp = jsonify({
            "user": {"id": short_id(g.user_key), "returning": not g.key_is_new and store.exists(g.user_key)},
            "standings": standings_payload(teams, losers),
            **history_payload(history),
            "last_draw": record.get("last_draw"),
        })
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.put("/api/standings")
    def api_put_standings():
        require_cookie()
        body = json_body()
        teams = parse_teams(body.get("teams"))
        payload = standings_payload(teams, parse_losers(body.get("loser_7v8")))
        write(lambda r: r.update(standings={"teams": teams, "loser_7v8": payload["loser_7v8"]}))
        return jsonify(payload)

    @app.delete("/api/standings")
    def api_reset_standings():
        require_cookie()
        try:
            store.update(g.user_key, lambda r: r.update(standings=None), create=False)
        except StoreFullError:
            pass
        return jsonify(standings_payload(fn.get_default_teams(), dict(fn.DEFAULT_7V8_LOSERS)))

    @app.post("/api/lottery")
    def api_lottery():
        """Draws using the user's own saved standings and history, and keeps the result."""
        require_cookie()
        body = request.get_json(silent=True) or {}
        record = store.load(g.user_key)
        teams, losers = saved_standings(record)
        history = saved_history(record)
        year = parse_year(body.get("year") if isinstance(body, dict) else None, history)
        analysis = fn.analyze(teams, losers)
        results = fn.run_lottery(analysis["pool"], history, year)
        last_draw = {"year": year, "drawn_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "results": results}
        write(lambda r: r.update(last_draw=last_draw))
        return jsonify({"results": results, "pool": analysis["pool"], "loser_7v8": analysis["loser_7v8"], "year": year})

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

    @app.post("/api/history/save-draw")
    def api_save_draw():
        """Moves the user's last draw into their history (taken from the server's copy, not the client's)."""
        require_cookie()
        draw = store.load(g.user_key).get("last_draw")
        if not draw:
            raise ValidationError("There is no draw to save yet.")
        entry = {"year": draw["year"], "picks": {r["team"]: r["pick"] for r in draw["results"]}}
        record = write(lambda r: put_history_entry(r, entry))
        return jsonify(history_payload(saved_history(record)))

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
