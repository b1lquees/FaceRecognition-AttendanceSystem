"""Active liveness: with ACTIVE_LIVENESS on, a phone check-in needs a head turn as well."""

import numpy as np

from attendance import arcface
from attendance.attendance_db import register_student
from attendance.auth_db import link_user_to_student, list_approved_users
from attendance.sessions_db import current_code, get_session, start_session

# the same small helpers as test_class_checkin.py, repeated rather than imported: tests
# importing from each other breaks depending on how the package is installed


def sign_in_as(login, username, student_name):
    login(username=username, password="a-good-password", role="viewer")
    user_id = next(row[0] for row in list_approved_users() if row[1] == username)
    link_user_to_student(user_id, register_student(student_name))


def scan(client, csrf, text):
    return client.post("/checkin/code", json={"code": text}, headers={"X-CSRF-Token": csrf})


def post_frame(client, csrf, frame):
    return client.post("/recognize", json={"image": frame}, headers={"X-CSRF-Token": csrf})


def qr_text(session_id):
    return f"FA:{session_id}:{current_code(get_session(session_id))}"

FRONT = np.array([[38, 52], [74, 52], [56, 72], [42, 92], [70, 92]], dtype=np.float32)
TURNED = FRONT.copy()
TURNED[2, 0] = 70  # nose well towards one eye: the head turned to one side


def test_head_turn_is_measured_from_the_landmarks():
    assert arcface.head_turn(FRONT) == 0
    assert arcface.head_turn(TURNED) > 0.3


def setup(app, login, recognises, monkeypatch, client, csrf):
    app.config.update(KIOSK_MODE=False, ACTIVE_LIVENESS=True)
    sign_in_as(login, "alice", "Alice")
    recognises("Alice")
    class_id = start_session("AI 301", minutes=60)
    answer = scan(client, csrf, qr_text(class_id)).get_json()
    assert answer["turn_head"] is True

    import attendance.routes.recognition as route

    def show(landmarks):
        monkeypatch.setattr(route.arcface, "detect", lambda image: [((0, 10, 10, 0), landmarks)])
    return show


def test_a_still_face_is_asked_to_turn(app, login, recognises, monkeypatch, client, csrf, frame):
    show = setup(app, login, recognises, monkeypatch, client, csrf)

    show(FRONT)
    assert post_frame(client, csrf, frame).get_json()["status"] == "turn_head"
    assert post_frame(client, csrf, frame).get_json()["status"] == "turn_head"  # a photo


def test_front_then_turned_checks_in(app, login, recognises, monkeypatch, client, csrf, frame):
    show = setup(app, login, recognises, monkeypatch, client, csrf)

    show(FRONT)
    assert post_frame(client, csrf, frame).get_json()["status"] == "turn_head"
    show(TURNED)
    assert post_frame(client, csrf, frame).get_json()["status"] == "checked_in"


def test_turned_then_front_checks_in(app, login, recognises, monkeypatch, client, csrf, frame):
    show = setup(app, login, recognises, monkeypatch, client, csrf)

    show(TURNED)
    assert post_frame(client, csrf, frame).get_json()["status"] == "turn_head"
    show(FRONT)
    assert post_frame(client, csrf, frame).get_json()["status"] == "checked_in"


def test_off_by_default_one_look_is_enough(app, login, recognises, client, csrf, frame):
    app.config["KIOSK_MODE"] = False
    sign_in_as(login, "alice", "Alice")
    recognises("Alice")
    class_id = start_session("AI 301", minutes=60)
    scan(client, csrf, qr_text(class_id))

    assert post_frame(client, csrf, frame).get_json()["status"] == "checked_in"
