"""An admin can switch an account off; it is signed out at once and cannot sign in."""

from attendance.auth_db import create_user, get_user_id, set_disabled


def test_a_disabled_account_cannot_sign_in(client, csrf):
    create_user("alice", "alice-password")
    set_disabled(get_user_id("alice"), True)

    response = client.post("/login", data={"username": "alice", "password": "alice-password",
                                           "_csrf_token": csrf})

    assert response.status_code == 403
    assert b"disabled" in response.data


def test_disabling_signs_out_an_account_that_is_already_in(client, login):
    login("alice", "alice-password")
    assert client.get("/attendance/today").status_code == 200

    set_disabled(get_user_id("alice"), True)

    assert client.get("/attendance/today").status_code == 302


def test_a_removed_admin_loses_admin_pages_at_once(client, login):
    login("boss", "boss-password", role="admin")
    from attendance.db import connect
    conn = connect()
    conn.execute("UPDATE users SET role = 'viewer' WHERE username = 'boss'")
    conn.commit()
    conn.close()

    assert client.get("/admin/users").status_code == 403


def test_an_admin_can_disable_and_enable_from_the_accounts_page(client, login, csrf):
    login("boss", "boss-password", role="admin")
    create_user("alice", "alice-password")
    alice = get_user_id("alice")

    client.post(f"/admin/users/{alice}/disable", data={"_csrf_token": csrf})
    assert b"disabled" in client.get("/admin/users").data

    client.post(f"/admin/users/{alice}/enable", data={"_csrf_token": csrf})
    assert set_disabled(alice, True)  # it was enabled again, so this changes it


def test_an_admin_cannot_disable_themselves(client, login, csrf):
    login("boss", "boss-password", role="admin")

    client.post(f"/admin/users/{get_user_id('boss')}/disable", data={"_csrf_token": csrf})

    assert client.get("/admin/users").status_code == 200


def test_changing_the_password_signs_out_other_sessions(app, client, login, csrf):
    login("alice", "alice-password")
    other = app.test_client()  # the same account, signed in on a second device
    with other.session_transaction() as session:
        session["_csrf_token"] = csrf
    other.post("/login", data={"username": "alice", "password": "alice-password",
                               "_csrf_token": csrf})
    with other.session_transaction() as session:  # signing in clears the token
        session["_csrf_token"] = csrf

    other.post("/account/password", data={
        "current_password": "alice-password", "new_password": "new-alice-password",
        "confirm_password": "new-alice-password", "_csrf_token": csrf})

    assert other.get("/attendance/today").status_code == 200   # the one that changed it stays
    assert client.get("/attendance/today").status_code == 302  # the other one is signed out


def test_an_old_database_is_upgraded_when_the_app_starts(temp_db):
    import sqlite3

    from attendance import create_app
    from attendance.config import TestingConfig
    from attendance.db import get_db_path

    conn = sqlite3.connect(get_db_path())
    conn.execute("ALTER TABLE users DROP COLUMN is_disabled")
    conn.commit()
    conn.close()

    create_app(TestingConfig)

    conn = sqlite3.connect(get_db_path())
    columns = [row[1] for row in conn.execute("PRAGMA table_info(users)")]
    conn.close()
    assert "is_disabled" in columns
