"""Adding a person to the system from the browser.

The alternative to this module is shell access -- drop photos into known_faces/, run
build_encodings.py, restart the server -- which is workable for whoever built the system
and useless for anyone running it.

Everything here treats its input as hostile, because it is: these names and photos arrive
over HTTP, so nothing about them can be assumed to come from someone with an account on
the machine.
"""

import re
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np

from . import arcface
from .attendance_db import register_student
from .config import env_path
from .db import connect
from .recognition import (
    PROJECT_ROOT,
    TOLERANCE,
    face_distance,
    load_known_encodings,
    reload_known_encodings,
    save_known_encodings,
)

# next to the source in a checkout, wherever KNOWN_FACES_DIR points in a deployment --
# see env_path() in config.py for why the photos need to be able to live elsewhere
KNOWN_FACES_DIR = env_path("KNOWN_FACES_DIR", PROJECT_ROOT / "known_faces")

# Deliberately strict, because this string becomes a directory name. Letters, digits,
# spaces, dots, apostrophes and hyphens cover ordinary names; anything else is refused
# rather than silently rewritten, so what an admin typed is what gets stored. Requiring
# the first character to be alphanumeric is what stops "..", "  ", ".hidden" and friends.
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'\-]{0,63}$")

# Windows refuses to create a directory with any of these names, whatever the extension.
# A person called Con is unlikely, but failing at mkdir with an OS error would be a
# baffling way to find out.
RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png"}
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTOS = 10

# How large the whole upload is allowed to be.
#
# This has to be derived from the two limits above rather than picked separately. The
# app-wide MAX_CONTENT_LENGTH is 8 MB, sized for a webcam frame, and enrolment invites
# ten photos of 5 MB -- so the form was promising 50 MB through an 8 MB door. Three
# ordinary phone photos were enough to hit it, and the rejection arrived as a bare 413
# with no explanation, from a page that had just said 5 MB each was fine.
#
# The extra megabyte is multipart overhead: boundaries, headers and the name field.
MAX_REQUEST_BYTES = MAX_PHOTOS * MAX_PHOTO_BYTES + 1024 * 1024


class EnrolmentError(ValueError):
    """Something about the submission was wrong, in a way worth telling the user."""


@contextmanager
def encoding_write_lock():
    """Hold off other writers while the encoding cache is read, changed and written back.

    Both writers below do those as three separate steps, and three steps are interruptible.
    Two admins acting at the same moment -- or, more likely, one admin and the other
    gunicorn worker -- can interleave them so the second save is built on a copy that was
    read before the first one landed, and the first person's enrolment silently vanishes.

    os.replace() in save_known_encodings() does not help with this, and it is worth being
    clear about why: it makes each individual *write* atomic, so no reader ever sees half a
    file. Here both writes completed and both files were perfectly valid. One of them was
    simply built from stale contents. Atomicity is not the same property as isolation.

    The lock is a SQLite transaction rather than a lock file. The database is already open
    in every worker, already has a busy timeout tuned for exactly this kind of contention,
    and -- the part that decides it -- its locks are released by the operating system when
    a process dies, where a lock file left behind by a crash sits there blocking enrolment
    until somebody who knows it exists goes and deletes it. BEGIN IMMEDIATE takes the write
    lock up front instead of on first write, which is what makes a transaction usable as a
    plain mutex.

    Nothing inside this block may touch the database. It would open a second connection,
    which would then wait for this one to finish, which is a deadlock that announces itself
    five seconds later as "database is locked". That is why register_student() is called
    outside it.
    """
    conn = connect()
    conn.isolation_level = None  # so BEGIN and COMMIT here mean exactly what they say
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield
        conn.execute("COMMIT")
    finally:
        # close() rolls back anything uncommitted, so an exception inside the block
        # releases the lock rather than holding it until the worker is restarted
        conn.close()


def validate_name(name):
    """Return the cleaned name, or raise EnrolmentError explaining what is wrong."""
    name = (name or "").strip()

    if not name:
        raise EnrolmentError("A name is required.")
    if not NAME_PATTERN.fullmatch(name):
        raise EnrolmentError(
            "Name must start with a letter or number and use only letters, numbers, "
            "spaces, dots, apostrophes and hyphens (up to 64 characters)."
        )
    if name.lower() in RESERVED_NAMES:
        raise EnrolmentError(f"{name!r} is a reserved name on Windows and cannot be used.")
    # a trailing dot or space is legal in the pattern but produces a directory Windows
    # cannot reliably address
    if name != name.rstrip(". "):
        raise EnrolmentError("Name cannot end with a dot or a space.")

    return name


# photo quality. A face smaller than this many pixels tall is refused: there is too little
# detail in it to learn from. The rest only warn, because an admin may have no better photo.
MIN_FACE_PIXELS = 60
MIN_SHARPNESS = 30        # variance of the Laplacian on the 112x112 aligned face; lower is blurrier
DARK, BRIGHT = 50, 210    # mean grey level of the aligned face, 0..255
MAX_TURN = 0.3            # how far the nose sits from between the eyes, in eye-widths


def quality_notes(label, aligned, landmarks):
    """Warnings about a photo that was usable but will make recognition weaker."""
    grey = cv2.cvtColor(aligned, cv2.COLOR_RGB2GRAY)
    notes = []
    if cv2.Laplacian(grey, cv2.CV_64F).var() < MIN_SHARPNESS:
        notes.append(f"{label} looks blurry.")
    brightness = grey.mean()
    if brightness < DARK:
        notes.append(f"{label} is too dark.")
    elif brightness > BRIGHT:
        notes.append(f"{label} is too bright.")
    left_eye, right_eye, nose = landmarks[0], landmarks[1], landmarks[2]
    eye_width = np.linalg.norm(right_eye - left_eye)
    if eye_width and abs(nose[0] - (left_eye[0] + right_eye[0]) / 2) / eye_width > MAX_TURN:
        notes.append(f"{label}: the head is turned to the side; a front-on photo works best.")
    return notes


def encode_photo(data, filename="", notes=None):
    """Turn one uploaded image into a single face encoding.

    Raises EnrolmentError if the bytes are not a decodable image, or do not contain
    exactly one face. Exactly one matters in both directions: zero means there is nothing
    to learn, and two or more means we cannot tell which face is the person being
    enrolled -- guessing would quietly teach the system the wrong face. A face too small to
    learn from is refused too. Pass a list as `notes` to collect quality warnings.
    """
    label = filename or "photo"

    if len(data) > MAX_PHOTO_BYTES:
        raise EnrolmentError(f"{label}: larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB.")
    if not data:
        raise EnrolmentError(f"{label}: file is empty.")

    # decoded rather than trusted by extension or content-type, both of which are just
    # claims made by whoever uploaded the file
    rgb = arcface.decode(data)
    if rgb is None:
        raise EnrolmentError(f"{label}: not a readable image of a sensible size.")
    try:
        faces = arcface.detect(rgb)  # each face's box and 5 landmarks
    except arcface.ArcFaceUnavailable as error:
        raise EnrolmentError(f"{label}: {error}") from error

    if len(faces) == 0:
        raise EnrolmentError(f"{label}: no face found.")
    if len(faces) > 1:
        raise EnrolmentError(f"{label}: {len(faces)} faces found, need exactly one.")

    (top, _, bottom, _), landmarks = faces[0]
    if bottom - top < MIN_FACE_PIXELS:
        raise EnrolmentError(
            f"{label}: the face is too small ({bottom - top} pixels tall); use a closer photo."
        )

    aligned = arcface.align(rgb, landmarks)
    if notes is not None:
        notes.extend(quality_notes(label, aligned, landmarks))
    return arcface.embed(aligned)  # 512 numbers


def person_directory(name):
    """Where a person's photos live, checked to be inside known_faces/.

    validate_name() already refuses anything with a separator in it, so this cannot
    normally escape. It is checked again anyway because the caller of this is about to
    delete a directory tree, and a path bug there is unrecoverable rather than merely
    wrong. Two cheap checks are worth it when the cost of being wrong is somebody's
    photos, or worse, something else entirely.
    """
    # Rejected explicitly rather than left to path resolution, because what counts as a
    # separator is not the same everywhere: "a\b" is two path segments on Windows and a
    # single legal filename on Linux. Leaving it to resolve() meant this guard behaved
    # differently depending on the operating system, which for something guarding a
    # recursive delete is not acceptable even when both behaviours happen to be safe.
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise EnrolmentError(f"Refusing to touch a path outside known_faces: {name!r}")

    root = KNOWN_FACES_DIR.resolve()
    target = (KNOWN_FACES_DIR / name).resolve()

    # and a DIRECT child, not merely somewhere underneath: a person's directory is always
    # exactly one level down, so anything deeper is not a person and must never be deleted
    # by this
    if target.parent != root:
        raise EnrolmentError(f"Refusing to touch a path outside known_faces: {name!r}")

    return target


def remove_person(name):
    """Delete a person's photos and encodings. Returns how many photos went.

    Their attendance history is deliberately kept. Un-enrolling somebody means the system
    should stop recognising them; it does not mean they were never here. Deleting the
    record of days they attended would be falsifying it, and that is a different action
    that nothing here offers.
    """
    name = validate_name(name)

    directory = person_directory(name)
    photo_count = len(list(directory.iterdir())) if directory.is_dir() else 0

    # The check and the delete are one step, not two. Between them, an enrolment running
    # in the other worker can add photos to this person -- and without the lock those
    # would be written into a copy of the cache read before this removal, so the removal
    # would be undone by a save that had no idea it was happening.
    #
    # Encodings first: if this succeeds and the rmtree below then fails, the result is
    # orphaned photos on disk, which is untidy. The other order risks deleted photos with
    # live encodings, which means a person who cannot be re-enrolled but is still
    # recognised -- which is the failure that matters, because un-enrolling somebody is
    # supposed to be the thing that stops them being recognised.
    with encoding_write_lock():
        known = load_known_encodings()
        if name not in known and not directory.is_dir():
            raise EnrolmentError(f"{name!r} is not enrolled.")
        # photos with no encodings (left by an enrolment that failed part-way) are removed
        # too, so the admin page can clear them up rather than them staying on disk forever
        if name in known:
            del known[name]
            save_known_encodings(known)

    if directory.is_dir():
        shutil.rmtree(directory)

    reload_known_encodings()
    return photo_count


# How far apart two of a person's photos have to be, in face-distance, before the set is
# teaching the recogniser more than one appearance.
#
# The scale is the same one identify_face() matches on (1 minus cosine similarity), where
# TOLERANCE (0.65) is the line between "this person" and "somebody else". The same photo
# saved twice, or two frames grabbed a second apart, sit within a few hundredths; two
# different photos of the same person on LFW are past 0.18 for 95% of pairs. 0.1 is
# therefore well clear of "genuinely varied" and only fires on what is effectively the
# same photograph submitted repeatedly.
#
# It warns rather than refuses. Five near-identical photos are worse than five varied ones
# and still better than nothing, and an admin enrolling somebody from the only images they
# have should not be blocked by a heuristic.
MIN_USEFUL_SPREAD = 0.1


def spread(encodings):
    """The widest face-distance between any two encodings in a set."""
    if len(encodings) < 2:
        return 0.0

    stack = np.array(encodings)
    # every pair at once: the embeddings have length 1, so stack @ stack.T holds the cosine
    # similarity of each pair. The sets are at most a few dozen encodings, so the square
    # matrix costs nothing and saves a hand-written double loop.
    distances = 1 - stack @ stack.T
    return float(distances.max())


def variety_warning(name, encodings):
    """A note when somebody's photos are too alike to be worth having, or None.

    Enrolment quality is the single biggest lever on whether recognition works, and it is
    invisible: a set of near-duplicates uploads without complaint, reports "5 photos
    added", and then fails to recognise the person the moment they wear a different jumper
    or stand nearer the window. Saying so at upload time is the only moment anybody is in a
    position to do something about it.
    """
    if len(encodings) < 3:
        count = "one photo" if len(encodings) == 1 else "two photos"
        return (
            f"{name} has only {count} on file. Recognition gets much more reliable "
            "with three or more, taken at different angles and in different lighting."
        )

    if spread(encodings) < MIN_USEFUL_SPREAD:
        return (
            f"{name}'s photos are nearly identical to each other, so they teach the "
            "system one appearance rather than several. Add shots from different angles, "
            "distances and lighting."
        )

    return None


def lookalike_warning(name, new_encodings, known):
    """A note when these photos match somebody already enrolled under another name, or None.

    The same person enrolled twice -- "Ali" and "Ali Khan", say -- is checked in under
    whichever name happens to be the closer match, so their attendance ends up split
    between two people. The check is the same one recognition makes: a distance within
    TOLERANCE would be accepted as that person at the camera, so it is worth asking now.

    It warns rather than refuses: twins and close relatives can genuinely match, and the
    admin is the one who knows whether this is the same person.
    """
    matches = sorted(
        other for other, encodings in known.items()
        if other != name and encodings
        and min(float(np.min(face_distance(encodings, new))) for new in new_encodings) <= TOLERANCE
    )
    if not matches:
        return None
    return (
        f"These photos look like {', '.join(matches)}, who is already enrolled. If it is the "
        "same person, remove one of the two names, or their attendance will be split "
        "between them."
    )


def enrolled_names():
    """Everyone with encodings or a photo folder, so leftover photos show up to be removed."""
    names = set(load_known_encodings())
    if KNOWN_FACES_DIR.is_dir():
        names |= {path.name for path in KNOWN_FACES_DIR.iterdir() if path.is_dir()}
    return sorted(names)


def case_twin(name):
    """An enrolled name equal to this one except for capitals ("Alice" for "alice"), or None."""
    return next((other for other in enrolled_names()
                 if other != name and other.lower() == name.lower()), None)


def enrol(name, photos):
    """Add or extend a person. photos is a list of (filename, bytes).

    Returns (name, added_count, problems, advice). Photos that fail are reported rather
    than aborting the whole submission: one bad photo out of five should not throw away
    the four good ones, and the admin needs to know which one to replace. `advice` is a
    separate channel from `problems` because nothing was rejected -- the upload worked and
    the result is merely weak, and counting it as a rejection would misreport both.

    Enrolling an existing person appends to their photos rather than replacing them --
    more angles and lighting make recognition better, so this is almost always what is
    wanted.
    """
    name = validate_name(name)

    if not photos:
        raise EnrolmentError("At least one photo is required.")
    if len(photos) > MAX_PHOTOS:
        raise EnrolmentError(f"At most {MAX_PHOTOS} photos at a time.")

    accepted = []
    problems = []
    quality = []  # usable photos that will still make recognition weaker

    for filename, data in photos:
        suffix = Path(filename or "").suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            problems.append(f"{filename or 'photo'}: must be .jpg, .jpeg or .png.")
            continue
        try:
            accepted.append((suffix, data, encode_photo(data, filename, notes=quality)))
        except EnrolmentError as error:
            problems.append(str(error))

    if not accepted:
        raise EnrolmentError(
            "No usable photos. " + " ".join(problems)
        )

    # "alice" and "Alice" share one folder on Windows and macOS but would be two people in
    # the encodings and the register, so a name differing only in capitals is refused
    same_name = case_twin(name)
    if same_name:
        raise EnrolmentError(
            f"Already enrolled as {same_name!r}: use exactly that name to add photos."
        )

    person_dir = KNOWN_FACES_DIR / name
    person_dir.mkdir(parents=True, exist_ok=True)

    # the uploaded filename is never used on disk. it is attacker-controlled, and a
    # random name also means two uploads called photo.jpg cannot overwrite each other.
    written = []
    for suffix, data, _ in accepted:
        path = person_dir / f"{uuid.uuid4().hex}{suffix}"
        path.write_bytes(data)
        written.append(path)

    # read, change, write -- one writer at a time, or two overlapping enrolments lose
    # one of themselves. Only the three steps that touch the cache are inside: encoding
    # the photos above is the slow part and holding the lock through it would make every
    # other writer wait out somebody else's upload.
    try:
        with encoding_write_lock():
            known = load_known_encodings()
            new_encodings = [encoding for _, _, encoding in accepted]
            lookalike = lookalike_warning(name, new_encodings, known)
            known.setdefault(name, []).extend(new_encodings)
            save_known_encodings(known)
            on_file = known[name]
    except Exception:
        # the encodings were not saved, so the photos just written would sit on disk with
        # nothing pointing at them: take them back out, and the folder if it is now empty
        for path in written:
            path.unlink(missing_ok=True)
        if not any(person_dir.iterdir()):
            person_dir.rmdir()
        raise

    # judged on everything on file for this person, not just this upload: adding one more
    # angle to an already varied set is fine, and adding a fifth copy of the same shot is
    # not, and only the whole set can tell those apart
    advice = " ".join(note for note in (lookalike, variety_warning(name, on_file), *quality)
                      if note) or None

    # so the person appears in the admin link dropdown straight away, rather than only
    # after they have been recognised once. Outside the lock deliberately -- this writes to
    # the database, and doing it inside would be waiting on a lock this thread already has.
    register_student(name)

    # and so the running server sees them without a restart, which was the other half of
    # what made enrolment a shell job
    reload_known_encodings()

    return name, len(accepted), problems, advice
