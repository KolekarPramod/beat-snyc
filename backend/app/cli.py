"""Admin CLI: ``python -m app.cli <command>``.

Commands:
  create-admin [--username U] [--password-stdin]   create the first/another admin
  reset-password --username U [--password-stdin]   reset any account's password
  list-users                                       list accounts
  urls                                             print local + LAN access URLs
  has-admin                                        exit 0 if an admin exists, 1 otherwise
"""
from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import select

from app.core.db import init_engine, session_scope
from app.core.lan import access_urls
from app.core.security import hash_password
from app.models import User
from app.services import storage


def _password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    while True:
        p1 = getpass.getpass("Password (min 6 chars): ")
        p2 = getpass.getpass("Repeat password: ")
        if p1 != p2:
            print("Passwords do not match.")
            continue
        if len(p1) < 6:
            print("Too short.")
            continue
        return p1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin")
    c.add_argument("--username")
    c.add_argument("--password-stdin", action="store_true")
    r = sub.add_parser("reset-password")
    r.add_argument("--username", required=True)
    r.add_argument("--password-stdin", action="store_true")
    sub.add_parser("list-users")
    sub.add_parser("urls")
    sub.add_parser("has-admin")
    args = ap.parse_args(argv)

    if args.cmd == "urls":
        u = access_urls()
        print(f"Local: {u['local']}")
        for x in u["lan"]:
            print(f"LAN:   {x}")
        return 0

    init_engine()
    storage.ensure_dirs()
    if args.cmd == "has-admin":
        with session_scope() as db:
            return 0 if db.scalars(select(User).where(User.role == "admin")).first() else 1
    if args.cmd == "create-admin":
        username = (args.username or input("Admin username: ")).strip().lower()
        if not username:
            print("Username required", file=sys.stderr)
            return 2
        pw = _password(args.password_stdin)
        with session_scope() as db:
            if db.scalars(select(User).where(User.username == username)).first():
                print(f"User '{username}' already exists", file=sys.stderr)
                return 1
            db.add(User(username=username, password_hash=hash_password(pw), role="admin", storage_quota_bytes=500 * 1024**3))
        print(f"Admin '{username}' created.")
        return 0
    if args.cmd == "reset-password":
        pw = _password(args.password_stdin)
        with session_scope() as db:
            u = db.scalars(select(User).where(User.username == args.username.lower())).first()
            if not u:
                print("No such user", file=sys.stderr)
                return 1
            u.password_hash = hash_password(pw)
        print("Password updated.")
        return 0
    if args.cmd == "list-users":
        with session_scope() as db:
            for u in db.scalars(select(User).order_by(User.username)).all():
                print(f"{u.username:24} {u.role:7} {'active' if u.is_active else 'disabled'}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
