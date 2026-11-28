import base64
import glob
import os

import cv2
import numpy as np
import pytest

from attendance import create_app, enrolment, recognition
from attendance.auth_db import create_user
from attendance.config import TestingConfig
from attendance.db import create_schema
from attendance.enrolment import EnrolmentError, encode_photo

# CSRF protection is left switched on for the tests rather than disabled by a config
# flag, so the real guard is what the tests run against. Seeding a known token into the
# session is what lets them post forms without scraping the token out of the HTML first.
CSRF_TOKEN = "test-csrf-token"


# a fixture is setup code pytest runs before a test that asks for it by name.
# living in conftest.py means every test file can use it without importing anything.
# this one points the app at a brand new database inside pytest's own temp folder:
# tmp_path    - a fresh empty directory pytest creates per test (and cleans up after)
# monkeypatch - sets the env var and automatically puts it back when the test ends
@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test_attendance.db"
    monkeypatch.setenv("ATTENDANCE_DB", str(db_path))
    create_schema()  # build the students/attendance/users tables in that throwaway file
    return db_path


# before create_app() existed, the application was built at import time, so the tests had
# to set FLASK_SECRET_KEY as a module-level side effect before importing app.py and hope
# the import order held. now each test just builds its own app with TestingConfig.
@pytest.fixture
def app(temp_db):
    return create_app(TestingConfig)


@pytest.fixture
def client(app):
    # requests made through this client hit the throwaway database, never attendance.db,
    # because the app fixture depends on temp_db
    client = app.test_client()
    # session_transaction opens the session the way a view would, so the token is stored
    # exactly as csrf_token() would have stored it
    with client.session_transaction() as session:
        session["_csrf_token"] = CSRF_TOKEN
    return client


@pytest.fixture
def csrf():
    """The token to include in any POST made by a test."""
    return CSRF_TOKEN


@pytest.fixture
def frame():
    """A real, decodable JPEG.

    It has to be genuine: /recognize runs the bytes through cv2.imdecode and returns 400
    on anything that is not an image, so a made-up string would be rejected long before
    reaching the logic most of these tests are about.
    """
    image = np.zeros((48, 64, 3), dtype=np.uint8)
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(buffer).decode()


@pytest.fixture
def recognises(monkeypatch):
    """Force the pipeline to 'see' a named person.

    Detection and encoding are stubbed because a generated black rectangle contains no
    face, and what these tests are about is what happens *after* someone is identified --
    the check-in rules, not the neural network. Recognition itself is covered by
    test_attendance.py::test_identify_face.
    """
    def _recognises(name, distance=0.3):
        import attendance.routes.recognition as route

        # one face: a box and 5 landmarks, then 512 numbers for it
        monkeypatch.setattr(
            route.arcface, "detect", lambda image: [((0, 10, 10, 0), np.zeros((5, 2)))]
        )
        monkeypatch.setattr(route.arcface, "encode", lambda image, landmarks: np.zeros(512))
        monkeypatch.setattr(route, "identify_face", lambda encoding, known: (name, distance))
        # personal mode asks "is this the signed-in person?" instead of "who is this?",
        # so the same pretend face answers yes only when it is the person being asked about
        monkeypatch.setattr(
            route, "verify_face", lambda encoding, claimed, known: (claimed == name, distance)
        )

    return _recognises


# Lives here rather than in test_enrolment.py because test_errors.py needs it too, and a
# fixture shared between test modules belongs in conftest. Importing it across modules
# instead (`from tests.test_enrolment import storage`) works only when the project root
# happens to be on sys.path -- true with one editable-install layout and not another, so
# it passed locally and failed on CI with "No module named 'tests'".
@pytest.fixture
def storage(tmp_path, monkeypatch):
    """Point the encoding cache and the photo directory at throwaway locations."""
    monkeypatch.setattr(recognition, "ENCODINGS_FILE", tmp_path / "encodings.npz")
    monkeypatch.setattr(enrolment, "KNOWN_FACES_DIR", tmp_path / "known_faces")
    monkeypatch.setattr(recognition, "_known_encodings", None)
    # the stamp too, or a test could inherit the previous test's view of a file that has
    # since been replaced at a different path
    monkeypatch.setattr(recognition, "_cache_stamp", None)
    return tmp_path


@pytest.fixture
def arcface_models():
    """Skip a test that needs the real ArcFace models when they are not downloaded.

    They are not in git (one is 166 MB); CI downloads them, and on a computer that has
    not run scripts/download_arcface.py these tests are skipped rather than failed.
    """
    from attendance import arcface

    if not (arcface.DETECTOR_FILE.exists() and arcface.RECOGNISER_FILE.exists()):
        pytest.skip("ArcFace models not downloaded (python scripts/download_arcface.py)")


@pytest.fixture
def face_photo():
    """A real JPEG containing exactly one detectable face.

    Taken from tests/fixtures/faces/ (committed, so CI has one: only photos whose owner
    agreed to them being public), else from a local enrolment photo, otherwise the tests
    that need a genuine face are skipped. Everything else is tested unconditionally.
    """
    here = os.path.dirname(__file__)
    candidates = sorted(glob.glob(os.path.join(here, "fixtures", "faces", "*.jpg")))
    for path in candidates + sorted(glob.glob("known_faces/*/*.jpg")):
        data = open(path, "rb").read()
        try:
            encode_photo(data, path)
        except EnrolmentError:
            continue
        return data
    pytest.skip("no usable face photo available (known_faces/ is gitignored)")


@pytest.fixture
def login(client):
    """Create an account and log in as it. Returns the login response.

    Defaults to an approved viewer, since that is what most tests want; pass
    approved=False to exercise the pending-account path.
    """
    def _login(username="viewer1", password="viewer-password", role="viewer", approved=True):
        create_user(username, password, role=role, is_approved=approved)
        response = client.post(
            "/login",
            data={"username": username, "password": password, "_csrf_token": CSRF_TOKEN},
        )

        # A successful login clears the session, token and all, so that nothing from
        # before the privilege change survives it. A real browser picks a fresh token up
        # from the next page it renders; a test client has to be handed one, and seeding
        # the same known value is what lets the tests below keep posting forms.
        with client.session_transaction() as session:
            session["_csrf_token"] = CSRF_TOKEN

        return response
    return _login
