"""Bugs found by an outside review, each pinned so it cannot come back."""

import io
import logging

import cv2
import numpy as np
from PIL import Image

from attendance import arcface
from attendance.audit import audit
from attendance.auth_db import create_user, validate_credentials


def test_a_stranger_cannot_upload_more_than_the_normal_limit_to_enrolment(client, csrf):
    big = b"x" * (20 * 1024 * 1024)

    response = client.post("/admin/enrol",
                           data={"_csrf_token": csrf, "photos": (io.BytesIO(big), "a.jpg")})

    assert response.status_code == 413


def test_a_newline_in_a_value_cannot_start_a_fake_audit_line(app, caplog):
    caplog.set_level(logging.INFO, logger=app.logger.name)

    with app.test_request_context():
        audit("login.failed", username="x\naudit action=account.approved by=admin")

    assert len(caplog.records) == 1
    assert "\n" not in caplog.records[0].getMessage()


def test_a_non_ascii_digit_is_refused_rather_than_crashing(client, login, csrf):
    login(role="admin")
    create_user("someone", "someone-password")

    response = client.post("/admin/users/2/link", data={"student_id": "²", "_csrf_token": csrf})

    assert response.status_code == 302


def test_a_username_with_a_trailing_newline_is_refused():
    assert validate_credentials("abc\n", "long-enough-password") is not None


def test_a_one_pixel_wide_image_is_refused():
    image = np.zeros((10000, 1, 3), np.uint8)
    ok, png = cv2.imencode(".png", image)

    assert arcface.decode(png.tobytes()) is None


def test_huge_dimensions_are_refused_before_decoding():
    buffer = io.BytesIO()
    Image.new("1", (8000, 8000)).save(buffer, "PNG")  # tiny file, 64 million pixels

    assert arcface.decode(buffer.getvalue()) is None


def test_a_normal_photo_still_decodes():
    ok, jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), np.uint8))

    assert arcface.decode(jpeg.tobytes()).shape == (480, 640, 3)


def test_the_export_keeps_formulas_as_text(client, login, monkeypatch):
    from attendance.routes import records

    monkeypatch.setattr(records, "get_all_attendance",
                        lambda: [("=HYPERLINK(1)", "2026-12-01", "09:00", None, 0.3, "+AI")])
    login(role="admin")

    data = client.get("/attendance/export").get_data(as_text=True)

    assert "'=HYPERLINK(1)" in data
    assert "'+AI" in data
