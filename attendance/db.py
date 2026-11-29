"""Where the database lives, and what shape it has."""

import logging
import os
import sqlite3
from pathlib import Path

# db.py lives in attendance/, so the project root is one level up
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# absolute not relative
DEFAULT_DB = str(PROJECT_ROOT / "attendance.db")

def get_db_path():
    # read the env var on every call rather than once at import time, so a test can set it after
    # this module has already been imported and still be respected
    return os.environ.get("ATTENDANCE_DB", DEFAULT_DB)

# How long a connection waits for another one to finish writing before giving up. SQLite's default
# is zero: the moment two writes overlap, the loser raises "database is locked" immediately. With a
# camera posting a frame every 1.5 seconds and an admin clicking around at the same time,
# overlapping writes are ordinary rather than exceptional, and the failure surfaces as a 500 on
# somebody's check-in. Five seconds is far longer than any write here takes -- they are single-row
# inserts -- so in practice this converts a crash into a wait nobody notices.
BUSY_TIMEOUT_SECONDS = 5

def connect():
    # one place that opens the database, so nothing below has to know the path at all
    connection = sqlite3.connect(get_db_path(), timeout=BUSY_TIMEOUT_SECONDS)

    # Write-Ahead Logging, which is what lets a read run while a write is in progress. The default
    # rollback journal takes an exclusive lock over the whole database for the duration of a write,
    # so loading the register could fail simply because somebody was being marked present at that
    # instant.
    #
    # It is a property of the database file, not of the connection -- setting it here is a no-op on
    # every connection after the first, and it survives restarts. Kept here anyway so that a fresh
    # database created by any route gets it, rather than only the ones that happen to go through
    # create_schema().
    #
    # The one caveat worth knowing: WAL needs real shared memory, so it does not work on a database
    # file sitting on a network share. That is already outside what this deployment supports -- see
    # the SQLite note in the README's limitations. Asked for only when it is not already set, which
    # on any database that has been through create_schema() is always. That skip is the point:
    # *changing* journal_mode takes an exclusive lock and does not wait on the busy timeout, so a
    # connection opening at the same instant as another one converting the file gets "database is
    # locked" thrown out of connect() before it has run a single query of its own. Reading the mode
    # takes no such lock.
    if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        connection.execute("PRAGMA journal_mode=WAL")

    # With WAL, a crash can lose the most recent transactions but cannot corrupt the database. For
    # an attendance record that trade is worth taking: the alternative is an fsync on every single
    # check-in.
    connection.execute("PRAGMA synchronous=NORMAL")

    # SQLite ignores REFERENCES clauses unless this is switched on, and it is off by default for
    # backwards compatibility. Every foreign key in create_schema() below was therefore decorative:
    # attendance.student_id could name a person who does not exist, and users.student_id could link
    # an account to nothing at all, with no complaint from the database at any point.
    #
    # Per connection, not per database -- unlike journal_mode above, this does NOT persist in the
    # file, so it has to be set on every connection or it is set on none of them. That is the whole
    # reason it belongs here rather than in create_schema().
    connection.execute("PRAGMA foreign_keys=ON")

    return connection


def create_schema(db_path=None):
    db_path = db_path or get_db_path()  # default to the configured path, but allow an explicit one

    conn = sqlite3.connect(db_path)  # opening the database

    # Put the file into WAL here, once, while setup has it to itself. connect() asks for it too, but
    # a database created without this starts in the default rollback journal, which leaves the
    # conversion to be done lazily by whichever request happens to open it first -- under an
    # exclusive lock, in the middle of serving traffic. Two requests arriving together on a fresh
    # database was enough for one of them to fail.
    conn.execute("PRAGMA journal_mode=WAL")
    # after the connection opens the database, the cursor sends commands to it
    cursor = conn.cursor()

    # date_registered is when they were enrolled
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS students (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        date_registered TEXT NOT NULL
    )
    """)

    # confidence is how sure the system is that it recognised the correct person. REAL means a
    # decimal number. one row per person per day: time_in is set when they first check in, time_out
    # when they check out. time_out is nullable because "here but not gone yet" is the normal state
    # for most of the day.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL,
        date TEXT NOT NULL,
        time_in TEXT NOT NULL,
        time_out TEXT,
        confidence REAL,
        FOREIGN KEY (student_id) REFERENCES students(id)
    )
    """)

    # one row per class. A teacher starts a class and attendance taken during it is recorded
    # against that class rather than against the day, so a student can attend two classes in one
    # day. secret is a random value kept per class; the rotating check-in code is derived from it
    # and the clock, so the code itself never needs storing.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course TEXT NOT NULL,
        starts_at TEXT NOT NULL,
        ends_at TEXT NOT NULL,
        secret TEXT NOT NULL,
        created_by TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL
    )
    """)

    # the uniqueness rules for attendance live in run_migrations(), because they depend on the
    # session_id column, which an existing database only gets there
    run_migrations(cursor)

    conn.commit()  # saving the changes
    conn.close()  # closing the connection
    return db_path


def column_exists(cursor, table, column):
    # PRAGMA table_info returns one row per column: (cid, name, type, notnull, default, pk)
    return any(row[1] == column for row in cursor.execute(f"PRAGMA table_info({table})"))


def upgrade_existing(db_path=None):
    """Run the migrations on a database that already has its tables, at app start.

    So updating the code without re-running scripts/init_db.py cannot leave every page
    failing on a missing column. A database with no tables is left alone: creating one is
    still init_db.py's job, and /healthz reports it as not ready until then.
    """
    db_path = db_path or get_db_path()
    if not Path(db_path).exists():
        return
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS)
    try:
        cursor = conn.cursor()
        if column_exists(cursor, "users", "id"):
            run_migrations(cursor)
            conn.commit()
    except sqlite3.OperationalError as error:
        # another server process adding the same column at the same moment is expected and
        # harmless; anything else (locked, read-only, damaged) is logged, and /healthz then
        # reports the database as out of date rather than the app refusing to start
        if "duplicate column" not in str(error):
            logging.getLogger(__name__).warning("could not upgrade the database: %s", error)
    finally:
        conn.close()


def run_migrations(cursor):
    """Bring an existing database up to date.

    CREATE TABLE IF NOT EXISTS silently does nothing when the table is already there,
    so it cannot add a column to a database that predates it. Anything that changes an
    existing table has to go here instead.
    """
    # class-code scans that have already been used for a check-in. The scan itself lives in
    # the signed session cookie, which the server cannot take back: a phone that kept an old
    # copy of the cookie could otherwise send it again within its 15 seconds. Recording each
    # scan's random id when it is used makes "one scan, one check-in" true on the server.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS used_scans (
        nonce TEXT PRIMARY KEY,
        used_at TEXT NOT NULL
    )
    """)
    # signup from the web creates accounts that an admin has to approve before they can log in, so
    # users needs a flag saying whether that has happened.
    if not column_exists(cursor, "users", "is_approved"):
        cursor.execute(
            "ALTER TABLE users ADD COLUMN is_approved INTEGER NOT NULL DEFAULT 0"
        )
        # the DEFAULT 0 above applies to every existing row, which would lock the current admin out
        # of their own system the moment this migration ran. accounts that predate the approval
        # feature were all created deliberately from the command line, so they are approved
        # retroactively.
        cursor.execute("UPDATE users SET is_approved = 1")

    # which enrolled person an account belongs to, for personal check-in mode. nullable on purpose:
    # an admin account does not have to be an enrolled face, and in kiosk mode nothing uses this at
    # all. no backfill is needed here -- unlike is_approved, a NULL is the correct value for every
    # existing row, because nobody has been linked to anyone yet.
    if not column_exists(cursor, "users", "student_id"):
        cursor.execute(
            "ALTER TABLE users ADD COLUMN student_id INTEGER REFERENCES students(id)"
        )

    # an admin can switch an approved account off without deleting it (its attendance stays)
    if not column_exists(cursor, "users", "is_disabled"):
        cursor.execute("ALTER TABLE users ADD COLUMN is_disabled INTEGER NOT NULL DEFAULT 0")

    # attendance.time became attendance.time_in when check-out was added. renaming rather than
    # leaving a column called "time" that silently means "one of the two times" -- RENAME COLUMN
    # needs sqlite 3.25+ (2018), and it keeps the existing values, so no data moves and the unique
    # index on (date, student_id) is untouched.
    if column_exists(cursor, "attendance", "time") and not column_exists(
        cursor, "attendance", "time_in"
    ):
        cursor.execute("ALTER TABLE attendance RENAME COLUMN time TO time_in")

    # nullable with no backfill: every existing row is someone who checked in before check-out
    # existed, and NULL correctly says "no check-out recorded" rather than inventing a time they
    # left
    if not column_exists(cursor, "attendance", "time_out"):
        cursor.execute("ALTER TABLE attendance ADD COLUMN time_out TEXT")

    # which class a check-in belongs to. NULL means no class was running -- a kiosk check-in --
    # which is also the right value for every existing row, so there is no backfill.
    if not column_exists(cursor, "attendance", "session_id"):
        cursor.execute(
            "ALTER TABLE attendance ADD COLUMN session_id INTEGER REFERENCES sessions(id)"
        )

    # The uniqueness rule used to be one index over the whole table: one record per person per
    # day. With classes that is wrong -- two classes in a day are two records -- so it becomes two
    # PARTIAL indexes, each covering only the rows its WHERE clause matches:
    #
    #   no class  (session_id IS NULL)     -> one record per person per day, exactly as before
    #   a class   (session_id IS NOT NULL) -> one record per person per class
    #
    # check_in() relies on these: INSERT OR IGNORE skips a row that would break either rule, which
    # is how "already checked in" stays a single atomic statement even with frames arriving
    # together. date stays first in the kiosk index so it still speeds up "today's register".
    cursor.execute("DROP INDEX IF EXISTS idx_attendance_day_student")
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_day_student_kiosk
        ON attendance (date, student_id) WHERE session_id IS NULL
    """)
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_session_student
        ON attendance (session_id, student_id) WHERE session_id IS NOT NULL
    """)

    give_old_timestamps_an_offset(cursor)


def give_old_timestamps_an_offset(cursor):
    """Rewrite "09:15:42" as "2026-08-12T09:15:42+05:00".
    """
    from .clock import combine, get_timezone, stamp

    # a converted value contains a date and a "T"; an unconverted one is just "HH:MM:SS"
    rows = cursor.execute("""
        SELECT id, date, time_in, time_out FROM attendance
        WHERE time_in IS NOT NULL AND instr(time_in, 'T') = 0
    """).fetchall()

    if not rows:
        return

    zone = get_timezone()
    for row_id, date_text, time_in, time_out in rows:
        moment_in = combine(date_text, time_in, zone)
        if moment_in is None:
            continue  # unreadable: leave it rather than replace it with a guess

        moment_out = combine(date_text, time_out, zone) if time_out else None
        cursor.execute(
            "UPDATE attendance SET time_in = ?, time_out = ? WHERE id = ?",
            (stamp(moment_in), stamp(moment_out) if moment_out else None, row_id),
        )
