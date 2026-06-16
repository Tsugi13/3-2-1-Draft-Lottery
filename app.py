from flask import Flask, render_template, request, jsonify
from functions import (
    get_default_teams,
    assign_statuses,
    build_lottery_pool,
    run_lottery,
    DEFAULT_7V8_LOSERS,
)

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/defaults")
def api_defaults():
    """Return the default team list and 7v8 loser map."""
    return jsonify({
        "teams":       get_default_teams(),
        "loser_7v8":   DEFAULT_7V8_LOSERS,
    })


@app.route("/api/pool", methods=["POST"])
def api_pool():
    """
    Given teams + loser_7v8, return the enriched lottery pool with odds.
    Body: { teams: [...], loser_7v8: {E: name, W: name} }
    """
    body       = request.get_json(force=True)
    teams      = body["teams"]
    loser_7v8  = body.get("loser_7v8", DEFAULT_7V8_LOSERS)

    enriched = assign_statuses(teams, loser_7v8)
    pool     = build_lottery_pool(enriched)
    total    = pool[0]["total_balls"] if pool else 0

    return jsonify({"pool": pool, "total_balls": total, "enriched": enriched})


@app.route("/api/lottery", methods=["POST"])
def api_lottery():
    """
    Run the lottery simulation.
    Body: { teams: [...], loser_7v8: {...}, history: [...] }
    """
    body      = request.get_json(force=True)
    teams     = body["teams"]
    loser_7v8 = body.get("loser_7v8", DEFAULT_7V8_LOSERS)
    history   = body.get("history", [])

    enriched = assign_statuses(teams, loser_7v8)
    pool     = build_lottery_pool(enriched)
    results  = run_lottery(pool, history)

    return jsonify({"results": results, "pool": pool})


if __name__ == "__main__":
    app.run(debug=True, port=5000)
