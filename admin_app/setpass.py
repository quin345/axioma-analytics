"""CLI: python -m admin_app.setpass --user NAME  (password read with getpass, never an argument)."""
from __future__ import annotations

import argparse
import getpass
import grp
import json
import os
import sys

from . import auth
from .token_store import atomic_write


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", required=True)
    ap.add_argument("--file", default=auth.USERS_PATH)
    a = ap.parse_args(argv)
    pw = getpass.getpass("Password: ")
    if len(pw) < 12:
        print("password must be at least 12 characters", file=sys.stderr)
        return 2
    if getpass.getpass("Repeat: ") != pw:
        print("passwords differ", file=sys.stderr)
        return 2
    users = auth.load_users(a.file)
    users[a.user] = auth.make_record(pw)
    atomic_write(a.file, json.dumps(users, indent=2), mode=0o640)
    try:
        os.chown(a.file, -1, grp.getgrnam("axioma").gr_gid)
    except (KeyError, PermissionError):
        print("warning: could not set group axioma", file=sys.stderr)
    print(f"saved {a.user}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
