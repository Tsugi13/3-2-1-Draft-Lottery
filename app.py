import os

from flask import Flask, jsonify, render_template, request
from flask_compress import Compress
from werkzeug.exceptions import HTTPException

import functions as fn
from validation import (ValidationError, parse_history, parse_losers,
                        parse_teams, parse_year)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024          # requests are tiny; reject anything bigger
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600 if os.environ.get("FLASK_ENV") == "production" else 0
app.json.sort_keys = False
Compress(app)

_STATIC = os.path.join(app.root_path, "static")


@app.context_processor
def _asset_version():
    """Cache-busting ?v=<mtime> so browsers pick up edited CSS/JS immediately."""
    def asset_v(name):
        try:
            return int(os.path.getmtime(os.path.join(_STATIC, name)))
        except OSError:
            return 0
    return {"asset_v": asset_v}


def _json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValidationError("Request body must be a JSON object")
    return body


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/defaults")
def api_defaults():
    resp = jsonify({"teams": fn.get_default_teams(), "loser_7v8": fn.DEFAULT_7V8_LOSERS})
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.post("/api/pool")
def api_pool():
    body = _json_body()
    teams = parse_teams(body.get("teams"))
    return jsonify(fn.analyze(teams, parse_losers(body.get("loser_7v8"))))


@app.post("/api/lottery")
def api_lottery():
    body = _json_body()
    teams = parse_teams(body.get("teams"))
    history = parse_history(body.get("history"))
    year = parse_year(body.get("year"), history)
    analysis = fn.analyze(teams, parse_losers(body.get("loser_7v8")))
    return jsonify({
        "results": fn.run_lottery(analysis["pool"], history, year),
        "pool": analysis["pool"],
        "loser_7v8": analysis["loser_7v8"],
        "year": year,
    })


@app.post("/api/history")
def api_history():
    """Validates saved history and flags each top-6 pick (blocked / watch) by the same rules the draw uses."""
    history = parse_history(_json_body().get("history"))
    entries = []
    for entry in history:
        top = sorted(entry["picks"].items(), key=lambda kv: kv[1])[:6]
        rows = []
        for team, pick in top:
            c = fn.check_history_constraints(team, history, pick, entry["year"])
            rows.append({"team": team, "pick": pick, "flag": "blocked" if c["blocked"] else "watch" if c["warning"] else None})
        entries.append({"year": entry["year"], "picks": entry["picks"], "top": rows})
    return jsonify({"history": entries})


@app.errorhandler(ValidationError)
def _validation_error(err):
    return jsonify({"error": err.message}), 400


@app.errorhandler(HTTPException)
def _http_error(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Request too large" if err.code == 413 else err.description}), err.code
    return err


@app.errorhandler(Exception)
def _unexpected(err):
    app.logger.exception(err)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error"}), 500
    return "Internal server error", 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="127.0.0.1", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
