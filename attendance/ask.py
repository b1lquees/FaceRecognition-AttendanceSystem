"""Ask the register a question in plain English.

A teacher types "who missed more than 2 classes this week?". Gemini turns the question into
one SQL query; this module checks it and runs it on a read-only connection.

Only the question and the table layout are sent to Gemini, never names or attendance data:
the query runs here, on this machine. And whatever Gemini writes, it can only read, and only
the tables and columns listed in COLUMNS: SQLite's authorizer refuses everything else
(passwords, class secrets, any change to the data) before the query runs.

Needs a Gemini API key (free from https://aistudio.google.com/apikey), either in the
GEMINI_API_KEY environment variable or in a file called .gemini_key in the project folder
(gitignored, so it never reaches GitHub). GEMINI_MODEL picks the model; by default the
latest Flash model is used, falling back to others when it is busy.
"""

import datetime
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

from .db import get_db_path

KEY_FILE = Path(__file__).resolve().parent.parent / ".gemini_key"

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# tried in order when GEMINI_MODEL is not set; the next is used if one is busy or gone
FALLBACK_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
MAX_ROWS = 200
MAX_STEPS = 5_000_000  # SQLite steps before a query is stopped: seconds, not minutes

# what a query may read. Not here, so refused: users (password hashes), sessions.secret
# (makes every class code), used_scans
COLUMNS = {
    "students": {"id", "name", "date_registered"},
    "attendance": {"id", "student_id", "date", "time_in", "time_out", "confidence",
                   "session_id"},
    "sessions": {"id", "course", "starts_at", "ends_at", "created_by"},
}

SCHEMA = """SQLite tables (read only):
students(id, name, date_registered)                    -- everyone enrolled
attendance(id, student_id -> students.id, date 'YYYY-MM-DD', time_in, time_out,
           confidence, session_id -> sessions.id)      -- one row per check-in
sessions(id, course, starts_at, ends_at, created_by)    -- one row per class held
Notes:
- time_in, time_out, starts_at, ends_at are ISO timestamps like '2026-12-01T09:05:12-05:00';
  date(starts_at) gives the day of a class. time_out is NULL until the student checks out.
- session_id is NULL for check-ins made when no class was running.
- Every enrolled student is expected at every class. A student missed a class when there is
  no attendance row with that student_id and that session_id.
- confidence is the face distance: lower means a closer match.
- Weeks start on Monday."""

INSTRUCTIONS = """You turn a teacher's question about attendance into ONE SQLite SELECT query.
Reply with JSON only: {"sql": "...", "explanation": "one short sentence"}.
If the question cannot be answered from these tables, reply {"sql": null, "explanation": "why"}.
Only SELECT (WITH is allowed). Use only the tables and columns listed. Give columns readable
names with AS. Order the rows sensibly."""


class AskError(Exception):
    """Something the teacher should be told in plain words."""


def api_key():
    """The key from GEMINI_API_KEY, or else from the .gemini_key file; "" if neither."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and KEY_FILE.is_file():
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    return key


def enabled():
    return bool(api_key())


def call(model, body):
    """One request to one Gemini model; returns its JSON reply."""
    request = urllib.request.Request(
        API_URL.format(model=model),
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key()},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def ask_gemini(question, today=None):
    """The question as (sql, explanation). sql is None when it cannot be answered."""
    today = today or datetime.date.today()
    prompt = (f"{SCHEMA}\n\nToday is {today.isoformat()} ({today:%A}).\n\n"
              f"Question: {question}")
    body = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }
    chosen = os.environ.get("GEMINI_MODEL", "").strip()
    # a busy model (503) is common on the free tier: try the next one rather than giving up
    models = [chosen] if chosen else FALLBACK_MODELS
    for attempt, model in enumerate(models):
        try:
            reply = call(model, body)
            break
        except urllib.error.HTTPError as error:
            busy = error.code in (500, 503)
            if (busy or error.code == 404) and attempt < len(models) - 1:
                time.sleep(1)
                continue
            if busy:
                raise AskError("Gemini is busy right now: wait a few seconds and ask again.")
            if error.code == 429:
                raise AskError("Gemini's free limit was reached: wait a minute and try again.")
            if error.code == 404:
                raise AskError(f"Gemini has no model called {model!r}: set GEMINI_MODEL.")
            if error.code in (400, 401, 403):
                raise AskError(f"Gemini did not accept the API key (HTTP {error.code}).")
            raise AskError(f"Gemini refused the request (HTTP {error.code}).")
        except (urllib.error.URLError, TimeoutError):
            raise AskError("Could not reach Gemini: check the internet connection.")

    try:
        answer = json.loads(reply["candidates"][0]["content"]["parts"][0]["text"])
        return answer.get("sql"), answer.get("explanation", "")
    except (KeyError, IndexError, TypeError, ValueError):
        raise AskError("Gemini's answer could not be read: try rewording the question.")


def authorizer(action, arg1, arg2, _database, _trigger):
    """SQLite asks this about every part of a query before running it."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        # arg1 is the table, arg2 the column ("" for things like count(*))
        allowed = COLUMNS.get(arg1)
        if allowed is not None and (arg2 in allowed or arg2 == ""):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY  # writes, PRAGMA, ATTACH and everything else


def run_query(sql):
    """Run a checked SELECT on a read-only connection. Returns (column names, rows)."""
    if not sql or not sql.strip().lower().startswith(("select", "with")):
        raise AskError("Only questions that read the register can be answered.")
    connection = sqlite3.connect(f"file:{get_db_path()}?mode=ro", uri=True)
    try:
        connection.set_authorizer(authorizer)
        steps = {"count": 0}

        def too_long():
            steps["count"] += 1000
            return steps["count"] > MAX_STEPS  # non-zero stops the query
        connection.set_progress_handler(too_long, 1000)
        try:
            cursor = connection.execute(sql)
            rows = cursor.fetchmany(MAX_ROWS)
        except sqlite3.DatabaseError as error:
            raise AskError(f"That query could not be run safely ({error}).") from error
        return [column[0] for column in cursor.description], rows
    finally:
        connection.close()
