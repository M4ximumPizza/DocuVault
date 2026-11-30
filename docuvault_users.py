#!/usr/bin/env python3
"""Manage DocuVault user accounts from the command line (run inside the app container, next to app.py).

  python docuvault_users.py add admin --role admin        create the first administrator (asks for a password)
  python docuvault_users.py add alex                      create a read-only user (role defaults to reader)
  python docuvault_users.py list
  python docuvault_users.py passwd alex                   set a new password (signs that user out everywhere)
  python docuvault_users.py disable alex | enable alex
  python docuvault_users.py role alex reader|admin
  python docuvault_users.py delete alex

Passwords are always typed at a hidden prompt, never given on the command line, so they stay out of shell history.
"""
import argparse
import getpass
import sys

import app as dv   # same database and settings as the web app (honours PDF_LIBRARY_BASE)


def ask_password(username: str) -> str:
    while True:
        first = getpass.getpass(f"New password for {username}: ")
        if first != getpass.getpass("Repeat password: "):
            print("The two passwords did not match. Try again.")
            continue
        try:
            dv.check_password_rules(first, username)
        except ValueError as exc:
            print(exc)
            continue
        return first


def find(db, username):
    row = db.execute("SELECT id, username, role, disabled FROM users WHERE username = ?", (username,)).fetchone()
    if not row:
        sys.exit(f"No such user: {username}")
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add"); add.add_argument("username"); add.add_argument("--role", choices=dv.ROLES, default="reader")
    sub.add_parser("list")
    for name in ("passwd", "disable", "enable", "delete"):
        sub.add_parser(name).add_argument("username")
    role = sub.add_parser("role"); role.add_argument("username"); role.add_argument("role", choices=dv.ROLES)
    args = parser.parse_args()

    dv.initialize()
    with dv.connect() as db:
        try:
            if args.cmd == "add":
                dv.add_user(db, args.username, ask_password(args.username), args.role)
                print(f"Created {args.role} '{args.username}'.")
            elif args.cmd == "list":
                for r in db.execute("SELECT username, role, disabled, last_login_at FROM users ORDER BY username COLLATE NOCASE"):
                    print(f"{r['username']:<24} {r['role']:<7} {'DISABLED' if r['disabled'] else 'active':<9} "
                          f"last sign-in: {dv.datetime.fromtimestamp(r['last_login_at'] / 1000).isoformat(' ', 'seconds') if r['last_login_at'] else 'never'}")
            else:
                user = find(db, args.username)
                if args.cmd == "passwd":
                    dv.set_user_password(db, user["id"], ask_password(user["username"]))
                    print("Password changed; that user was signed out everywhere.")
                elif args.cmd in ("disable", "delete", "role") and user["role"] == "admin" and not user["disabled"] \
                        and (args.cmd != "role" or args.role != "admin") and dv.other_active_admins(db, user["id"]) == 0:
                    sys.exit("Refusing: that would leave no active administrator.")
                elif args.cmd == "disable":
                    db.execute("UPDATE users SET disabled = 1 WHERE id = ?", (user["id"],)); db.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],)); print("Disabled.")
                elif args.cmd == "enable":
                    db.execute("UPDATE users SET disabled = 0 WHERE id = ?", (user["id"],)); print("Enabled.")
                elif args.cmd == "role":
                    db.execute("UPDATE users SET role = ? WHERE id = ?", (args.role, user["id"])); db.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],)); print("Role updated.")
                elif args.cmd == "delete":
                    db.execute("DELETE FROM users WHERE id = ?", (user["id"],)); print("Deleted.")
        except ValueError as exc:
            sys.exit(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
