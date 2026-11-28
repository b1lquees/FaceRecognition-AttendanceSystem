"""Switch an account off, or back on, from the command line.

    python scripts/disable_user.py alice           # signed out at once, cannot sign in
    python scripts/disable_user.py alice --enable  # back on

The account and its attendance are kept. The admin Accounts page has the same buttons;
this is for when no other admin is available.
"""

import argparse
import sys

from attendance import db
from attendance.auth_db import get_user_id, set_disabled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--enable", action="store_true", help="switch the account back on")
    args = parser.parse_args()

    db.create_schema()  # brings an older database up to date
    user_id = get_user_id(args.username)
    if user_id is None:
        sys.exit(f"No account named {args.username!r}.")
    if not set_disabled(user_id, not args.enable):
        sys.exit(f"{args.username!r} is already {'enabled' if args.enable else 'disabled'}, "
                 "or not yet approved.")
    print(f"{args.username!r} {'enabled' if args.enable else 'disabled'}.")


if __name__ == "__main__":
    main()
