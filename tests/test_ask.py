"""Ask the register: whatever the model writes, it can only read the allowed columns."""

import pytest

from attendance import ask
from attendance.attendance_db import check_in
from attendance.auth_db import create_user


@pytest.fixture
def register(temp_db):
    check_in("Alice", 0.3)
    create_user("teacher", "teacher-password", role="admin")


def test_a_plain_select_runs(register):
    columns, rows = ask.run_query(
        "SELECT s.name AS student FROM attendance a JOIN students s ON s.id = a.student_id")

    assert columns == ["student"]
    assert rows == [("Alice",)]


@pytest.mark.parametrize("sql", [
    "SELECT password_hash FROM users",                        # passwords
    "SELECT secret FROM sessions",                            # class secrets
    "SELECT * FROM sessions",                                 # * includes the secret
    "SELECT name FROM sqlite_master",                         # the schema itself
    "DELETE FROM attendance",                                 # not a SELECT
    "WITH x AS (SELECT 1) DELETE FROM attendance",            # a write behind WITH
    "SELECT 1; DELETE FROM attendance",                       # two statements
    "ATTACH DATABASE 'other.db' AS other",
    "PRAGMA table_info(users)",
])
def test_anything_else_is_refused(register, sql):
    with pytest.raises(ask.AskError):
        ask.run_query(sql)

    assert ask.run_query("SELECT count(*) FROM attendance")[1] == [(1,)]  # nothing changed


def test_the_page_answers_with_a_faked_gemini(client, login, csrf, register, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(ask, "ask_gemini", lambda question, today=None: (
        "SELECT name AS student FROM students", "Everyone enrolled"))
    login(role="admin")

    page = client.post("/attendance/ask",
                       data={"question": "who is enrolled?", "_csrf_token": csrf}).data

    assert b"Everyone enrolled" in page and b"Alice" in page


def test_the_page_says_how_to_set_it_up_without_a_key(client, login, monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ask, "KEY_FILE", tmp_path / "no-key-here")  # ignore a real .gemini_key
    login(role="admin")

    assert b"GEMINI_API_KEY" in client.get("/attendance/ask").data


def test_viewers_cannot_ask(client, login):
    login()

    assert client.get("/attendance/ask").status_code == 403


def test_the_key_can_come_from_the_key_file(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(ask, "KEY_FILE", tmp_path / ".gemini_key")
    (tmp_path / ".gemini_key").write_text("from-the-file\n")

    assert ask.api_key() == "from-the-file"


def test_a_busy_model_falls_back_to_the_next(monkeypatch):
    import io
    import json
    import urllib.error

    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(ask.time, "sleep", lambda seconds: None)
    tried = []

    def fake_call(model, body):
        tried.append(model)
        if len(tried) == 1:
            raise urllib.error.HTTPError("url", 503, "busy", {}, io.BytesIO())
        text = json.dumps({"sql": "SELECT 1", "explanation": "ok"})
        return {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    monkeypatch.setattr(ask, "call", fake_call)

    assert ask.ask_gemini("anything") == ("SELECT 1", "ok")
    assert tried == ask.FALLBACK_MODELS[:2]


def test_every_model_busy_says_so(monkeypatch):
    import io
    import urllib.error

    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(ask.time, "sleep", lambda seconds: None)

    def busy(model, body):
        raise urllib.error.HTTPError("url", 503, "busy", {}, io.BytesIO())
    monkeypatch.setattr(ask, "call", busy)

    with pytest.raises(ask.AskError, match="busy"):
        ask.ask_gemini("anything")
