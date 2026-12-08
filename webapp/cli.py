"""Command-line user management.

    python -m webapp.cli create-user --email you@example.com --name "Your Name" --role admin
    python -m webapp.cli list-users
    python -m webapp.cli reset-password --email you@example.com

Passwords are read interactively (never from the command line, so they do
not end up in shell history).
"""
from __future__ import annotations

import argparse
import getpass
import sys

from .config import load_settings
from .db import Database
from .security import ROLES, hash_password


def _ask_password() -> str:
    p1 = getpass.getpass("Password (min 12 characters): ")
    p2 = getpass.getpass("Repeat password: ")
    if p1 != p2:
        sys.exit("Passwords do not match.")
    return p1


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m webapp.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("--email", required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--role", choices=ROLES, default="viewer")
    sub.add_parser("list-users")
    r = sub.add_parser("reset-password")
    r.add_argument("--email", required=True)
    args = ap.parse_args(argv)

    db = Database(load_settings().database_path)
    if args.cmd == "create-user":
        if db.get_user_by_email(args.email):
            sys.exit("A user with that e-mail already exists.")
        try:
            uid = db.create_user(args.email, args.name, hash_password(_ask_password()), args.role)
        except ValueError as e:
            sys.exit(str(e))
        print(f"Created user {uid} ({args.email}, {args.role}).")
    elif args.cmd == "list-users":
        for u in db.list_users():
            print(f"{u['id']:>3}  {u['email']:<35} {u['role']:<8} {'active' if u['active'] else 'disabled'}")
    elif args.cmd == "reset-password":
        row = db.get_user_by_email(args.email)
        if row is None:
            sys.exit("No such user.")
        try:
            db.update_user(row["id"], password_hash=hash_password(_ask_password()))
        except ValueError as e:
            sys.exit(str(e))
        print("Password updated; existing sessions for this user are signed out.")


if __name__ == "__main__":
    main()
