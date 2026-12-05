# NBA 3-2-1 Draft Lottery

Simulator for the NBA's new 3-2-1 draft lottery. Python/Flask backend, vanilla JS front-end.
Design: black & white with NBA red (`#C8102E`) and blue (`#1D428A`).

## Setup

**macOS / Linux**
```bash
./setup.sh
source .venv/bin/activate
python app.py
```

**Windows**
```bat
setup.bat
.venv\Scripts\activate
python app.py
```

Open http://localhost:5000 (change with `PORT=8000 python app.py`; `FLASK_DEBUG=1` for auto-reload).

Manual equivalent:
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Tests
```bash
python -m unittest discover -s tests -t .
```

## Structure
```
app.py            Flask app + API routes
functions.py      3-2-1 rules and the draw (single source of truth)
validation.py     request validation (bad input → JSON 400)
templates/        index.html
static/           css/style.css, js/app.js
tests/            unittest suite
```

API: `GET /api/defaults`, `POST /api/pool`, `POST /api/lottery`, `POST /api/history`.

## Notes
- The browser holds no lottery logic; it renders what the API returns.
- Protection rules (no back-to-back #1, no three straight top-5s) are judged by calendar year, so a gap in history is never treated as consecutive seasons.
- The draw uses OS-level randomness (`random.SystemRandom`).
