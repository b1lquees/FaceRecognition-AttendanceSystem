"""Enrolment never leaves photos behind, and never splits one person across capitals."""

import numpy as np
import pytest

from attendance import enrolment
from attendance.enrolment import EnrolmentError, enrol, remove_person


@pytest.fixture
def fake_faces(monkeypatch):
    """Every photo is 'a face', so these run without the models or real photos."""
    vector = np.ones(512) / np.sqrt(512)
    monkeypatch.setattr(enrolment, "encode_photo", lambda data, filename="", notes=None: vector)


def photo_files(storage):
    return sorted(p.name for p in (storage / "known_faces").rglob("*.jpg"))


def test_a_name_differing_only_in_capitals_is_refused(storage, temp_db, fake_faces):
    enrol("Alice", [("a.jpg", b"x")])

    with pytest.raises(EnrolmentError, match="Already enrolled as 'Alice'"):
        enrol("alice", [("b.jpg", b"x")])

    assert len(photo_files(storage)) == 1


def test_the_exact_name_still_adds_photos(storage, temp_db, fake_faces):
    enrol("Alice", [("a.jpg", b"x")])
    enrol("Alice", [("b.jpg", b"x")])

    assert len(photo_files(storage)) == 2


def test_photos_are_taken_back_out_if_the_encodings_cannot_be_saved(
        storage, temp_db, fake_faces, monkeypatch):
    def broken(_):
        raise OSError("disk full")
    monkeypatch.setattr(enrolment, "save_known_encodings", broken)

    with pytest.raises(OSError):
        enrol("Bob", [("a.jpg", b"x")])

    assert photo_files(storage) == []
    assert not (storage / "known_faces" / "Bob").exists()


def test_removal_clears_photos_that_have_no_encodings(storage, temp_db):
    folder = storage / "known_faces" / "Carol"
    folder.mkdir(parents=True)
    (folder / "left-behind.jpg").write_bytes(b"x")

    assert remove_person("Carol") == 1
    assert not folder.exists()


def test_leftover_photos_can_be_removed_from_the_admin_page(client, login, storage, temp_db):
    folder = storage / "known_faces" / "Carol"
    folder.mkdir(parents=True)
    (folder / "left-behind.jpg").write_bytes(b"x")
    login(role="admin")

    assert b"Carol" in client.get("/admin/enrol").data
    assert client.get("/admin/enrol/remove?name=Carol").status_code == 200


# --- photo quality ---------------------------------------------------------------------

FRONT_ON = np.array([[38, 52], [74, 52], [56, 72], [42, 92], [70, 92]], dtype=np.float32)


def textured(level):
    """A sharp 112x112 'face' of the given average brightness."""
    rng = np.random.default_rng(0)
    grey = np.clip(level + rng.normal(0, 25, (112, 112)), 0, 255).astype(np.uint8)
    return np.dstack([grey] * 3)


def test_a_good_photo_draws_no_comment():
    assert enrolment.quality_notes("a.jpg", textured(128), FRONT_ON) == []


def test_a_blurry_photo_is_called_out():
    blurry = np.full((112, 112, 3), 128, np.uint8)

    assert any("blurry" in note for note in enrolment.quality_notes("a.jpg", blurry, FRONT_ON))


def test_dark_and_bright_photos_are_called_out():
    assert any("dark" in n for n in enrolment.quality_notes("a.jpg", textured(20), FRONT_ON))
    assert any("bright" in n for n in enrolment.quality_notes("a.jpg", textured(235), FRONT_ON))


def test_a_head_turned_to_the_side_is_called_out():
    turned = FRONT_ON.copy()
    turned[2, 0] = 72  # the nose far towards one eye

    assert any("turned" in n for n in enrolment.quality_notes("a.jpg", textured(128), turned))
