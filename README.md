# NBA 3-2-1 Draft Lottery

Simulator for the NBA's new 3-2-1 draft lottery. Python/Flask backend, vanilla JS front-end.
Design: black & white with NBA red (`#C8102E`) and blue (`#1D428A`).

Every visitor gets their own private profile, saved to a JSON file on the server and found again through a
cookie. A profile can hold **several draft years** (switch, add and remove them from the header); each year
keeps its own standings and draw, while the draft history is shared so the protection rules carry from one
draft to the next.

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

Open http://localhost:5000 (`PORT=8000 python app.py` to change the port, `FLASK_DEBUG=1` for auto-reload).

## Tests
```bash
python -m unittest discover -s tests -t .
```

## How users and data work

```
browser ── cookie "lottery_key" = random 256-bit token ──▶ server
                                                           data/users/<sha256(token)>.json
```

- **The key.** The first time someone opens the page the server issues a random token and stores it in an
  `HttpOnly`, `SameSite=Lax` cookie (1 year, renewed each visit; `Secure` when served over HTTPS). JavaScript
  cannot read it. The page only shows a short, non-secret label derived from it (e.g. `57b437b8`).
- **The database.** One JSON file per user in `data/users/`. The file is named after the **SHA-256 of the key**, so
  the key never appears on disk and nothing a client sends is ever used as a path. Visiting creates no file; it is
  written the first time the user saves something.
- **What a file holds:**
  ```json
  { "version": 2, "created_at": "…", "updated_at": "…", "active_year": 2027,
    "drafts": {
      "2027": { "standings": { "teams": [ … ], "loser_7v8": { "E": "…", "W": "…" } },
                "last_draw": { "year": 2027, "drawn_at": "…", "results": [ … ] } },
      "2028": { "standings": null, "last_draw": null }
    },
    "history": [ { "year": 2026, "picks": { "Team": 1 } } ] }
  ```
  `standings: null` means "the default standings". Files from the first (single-year) version are upgraded
  automatically the next time they're read.
- **Draft years.** A new profile opens on the current draft (this year's until June, next year's after). Adding a
  year gives it fresh default standings; removing one deletes its standings and draw but keeps history. A profile
  keeps up to 20 draft years and always at least one.
- **Writes are atomic** (temp file + rename), so a crash can't leave a half-written file; a corrupt file is moved
  aside to `*.corrupt` and that user simply starts clean.
- **Losing the cookie = losing the profile.** Clearing cookies or switching browser/device starts a new profile.
  That's the trade-off of cookie-based identity (there are no accounts or passwords).
- **No cookies, no saving.** If the browser blocks cookies the page shows an error instead of silently creating
  a profile per request.

### Export and import
The **↓ Export** and **↑ Import** buttons (bottom of the History pane) let anyone back up their profile, move it to
another browser or device, or share it. Export downloads one `.json` file with all draft years (standings and
draws) and the history. It never contains the cookie key.

Import shows a preview of the file first, then offers:
- **Merge**: adds the file to what you have; years that exist in both are overwritten by the file.
- **Replace everything**: your current data is discarded (asks to confirm).

The import accepts exports from this app, the raw `data/users/<hash>.json` file the server keeps, and files from the
older single-year version. A file is untrusted input: it is validated field by field (types, ranges, sizes, limits)
and rebuilt from known keys only, so unknown fields are dropped and a rejected file changes nothing. Files up to
1 MB are accepted; every other endpoint keeps a 64 KB limit.

### Settings (environment variables)
| Variable | Default | Meaning |
|---|---|---|
| `DRAFT_LOTTERY_DATA_DIR` | `./data/users` | Where the JSON files live |
| `DRAFT_LOTTERY_MAX_USERS` | `50000` | Cap on stored profiles (new ones get a 503 past this) |
| `DRAFT_LOTTERY_RETENTION_DAYS` | `365` | Profiles untouched this long are deleted at startup |

### Notes for deployment
- Locks are per process: run **one** worker process (threads are fine). For several workers, add a file lock
  around `UserStore.update`.
- Behind a reverse proxy that terminates HTTPS, wrap the app with `werkzeug.middleware.proxy_fix.ProxyFix` so the
  cookie gets the `Secure` flag.
- Back up `data/users/` to back up everyone. It is git-ignored.
- Cross-site request forgery: the cookie is `SameSite=Lax` and every state-changing endpoint needs a JSON body, so
  other sites can't trigger writes.

## API
| Method | Path | |
|---|---|---|
| GET | `/api/export` | download the profile as a `.json` attachment |
| POST | `/api/import` | `{"mode": "merge"\|"replace", "data": <file contents>, "dry_run": bool}`; `dry_run` validates and previews without saving |
| GET | `/api/state[?year=Y]` | one draft year: standings + pool, last draw, plus the year list, history and profile label (read-only) |
| PUT | `/api/active-year` | `{"year": Y}` open a draft year, creating it if new; remembered across visits |
| DELETE | `/api/years/<year>` | remove a draft year (history is kept; the last one can't be removed) |
| PUT | `/api/years/<year>/standings` | save that year's standings, returns the new pool |
| DELETE | `/api/years/<year>/standings` | back to the default standings |
| POST | `/api/years/<year>/lottery` | draw that year with the user's saved standings and history; stores the result |
| POST | `/api/years/<year>/save-draw` | move that year's draw into history |
| PUT | `/api/history/<year>` | add/replace a history year (`{"picks": {team: pick}}`) |
| DELETE | `/api/history/<year>` | remove a history year |

## Structure
```
app.py          Flask app, cookie identity, routes
storage.py      one-JSON-file-per-user store (keys, hashing, atomic writes, pruning)
functions.py    3-2-1 rules and the draw
validation.py   request validation (bad input → JSON 400)
templates/      index.html
static/         css/style.css, js/app.js
tests/          unittest suite (89 tests)
data/users/     created at runtime, git-ignored
```
