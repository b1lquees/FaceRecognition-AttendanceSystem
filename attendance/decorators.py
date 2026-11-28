"""Route guards, written once and reused instead of repeating the check in every view."""

from functools import wraps

from flask import redirect, session, url_for

from .auth_db import current_account

# @wraps copies the wrapped function's __name__ and __doc__ onto the inner function.
# Without it every decorated route would appear to Flask as a function literally named
# "decorated_function", and registering more than one would collide -- Flask uses the
# function name as the endpoint name, which is what url_for() looks up.

def signed_in_role():
    """The signed-in account's role, read from the database rather than the cookie.

    The cookie lasts 7 days and cannot be taken back, so an account that has since been
    disabled or removed, or whose password has changed, is signed out here, and a changed
    role counts straight away.
    """
    if "username" not in session:
        return None
    account = current_account(session["username"])
    if account is None or account[1] != session.get("password_stamp"):
        session.clear()
        return None
    session["role"] = account[0]  # keeps the menus in step with the database
    return account[0]


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):  # *args/**kwargs so it works with any route signature
        if signed_in_role() is None:
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        role = signed_in_role()
        if role is None:
            return redirect(url_for("auth.login"))
        if role != "admin":
            return "Access denied: Admins only", 403
        return f(*args, **kwargs)
    return decorated_function
