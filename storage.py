"""
storage.py — one JSON file per user.

Identity
    Every visitor gets a random 256-bit key, kept in an HttpOnly cookie. The
    key is the only way to reach that visitor's data. On disk the file is named
    after sha256(key), so the key itself never appears in the file system and
    nothing a client sends can be used as a path.

Layout
    <data_dir>/<sha256(key)>.json      {"version", "created_at", "updated_at", "active_year",
                                         "drafts": {"2027": {"standings", "last_draw"}, ...},
                                         "history": [...]}

Safety
    * Writes are atomic (temp file + os.replace): a crash never leaves a half-written file.
    * Read-modify-write cycles are serialised per user (striped locks, bounded memory).
      Locks are per process; run a single worker process, or put a file lock around update().
    * A corrupt file is moved aside (*.corrupt) and the user starts clean instead of erroring forever.
    * A cap on the number of users and a retention window bound disk usage.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import functions as fn

SCHEMA_VERSION = 2
KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}")        # token_urlsafe(32) is always exactly 43 chars
_LOCK_STRIPES = 64

log = logging.getLogger(__name__)


class StoreFullError(Exception):
    """The configured maximum number of users has been reached."""


def new_key():
    return secrets.token_urlsafe(32)


def is_valid_key(key):
    return isinstance(key, str) and KEY_RE.fullmatch(key) is not None


def user_id(key):
    """Stable, non-reversible id for a key — also the file name."""
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def short_id(key):
    """Non-secret label that is safe to show in the UI."""
    return user_id(key)[:8]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def empty_record():
    return {
        "version": SCHEMA_VERSION,
        "created_at": None,
        "updated_at": None,
        "active_year": None,   # the draft year the user last had open
        "drafts": {},          # {"2027": {"standings": {...}|None, "last_draw": {...}|None}} — one entry per draft year
        "history": [],         # [{"year": int, "picks": {team: pick}}], newest first — shared by every draft year
    }


def migrate(raw):
    """Fill missing fields and upgrade older files (v1 kept one set of standings and one draw per user)."""
    record = {**empty_record(), **raw}
    if raw.get("version", 1) < 2:
        standings, last_draw = raw.get("standings"), raw.get("last_draw")
        record.pop("standings", None)
        record.pop("last_draw", None)
        if standings or last_draw:
            year = last_draw.get("year") if isinstance(last_draw, dict) else None
            year = year if isinstance(year, int) else fn.default_draft_year()
            record["drafts"] = {str(year): {"standings": standings, "last_draw": last_draw}}
            record["active_year"] = year
    record["version"] = SCHEMA_VERSION
    return record


class UserStore:
    def __init__(self, directory, max_users=50_000):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_users = max_users
        self._locks = [threading.Lock() for _ in range(_LOCK_STRIPES)]

    # ── paths / locks ────────────────────────────────────────────────────────
    def _path(self, key):
        if not is_valid_key(key):
            raise ValueError("invalid user key")
        return self.dir / f"{user_id(key)}.json"

    def _lock(self, key):
        return self._locks[int(user_id(key)[:8], 16) % _LOCK_STRIPES]

    # ── read ─────────────────────────────────────────────────────────────────
    def exists(self, key):
        return self._path(key).is_file()

    def _read(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("record is not an object")
        except FileNotFoundError:
            return empty_record()
        except (ValueError, OSError) as err:       # JSONDecodeError is a ValueError
            log.error("Unreadable user file %s (%s); moving it aside", path.name, err)
            try:
                os.replace(path, path.with_suffix(".corrupt"))
            except OSError:
                pass
            return empty_record()
        return migrate(data)                       # fills any key an older/hand-edited file lacks

    def load(self, key):
        """The user's record (an empty one if they have no file yet). Never creates a file."""
        return self._read(self._path(key))

    # ── write ────────────────────────────────────────────────────────────────
    def update(self, key, mutate, create=True):
        """
        Load -> mutate(record) -> save, under the user's lock. Returns the saved record.
        With create=False nothing is written for a user who has no file yet.
        """
        path = self._path(key)
        with self._lock(key):
            is_new = not path.is_file()
            if is_new and not create:
                return empty_record()
            if is_new and self.count() >= self.max_users:
                raise StoreFullError()
            record = self._read(path)
            mutate(record)
            now = _now()
            record["version"] = SCHEMA_VERSION
            record["created_at"] = record["created_at"] or now
            record["updated_at"] = now
            self._write_atomic(path, record)
            return record

    def _write_atomic(self, path, record):
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".write-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ── housekeeping ─────────────────────────────────────────────────────────
    def count(self):
        return sum(1 for _ in self.dir.glob("*.json"))

    def prune(self, max_age_days):
        """Delete profiles untouched for max_age_days, plus stray temp files. Returns how many profiles went."""
        removed, now = 0, time.time()
        cutoff = now - max_age_days * 86400
        for p in self.dir.glob("*.json"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                pass
        for p in self.dir.glob(".write-*.tmp"):
            try:
                if p.stat().st_mtime < now - 3600:
                    p.unlink()
            except OSError:
                pass
        return removed
