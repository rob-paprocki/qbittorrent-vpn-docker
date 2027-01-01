"""The launchpad's login: what a password may be, and the file that holds its hash.

app.py imports this, and native/install.sh runs it. Passwords come in on stdin,
never as an argument, which every user of a machine can see:

  login.py check       say why the password on stdin can't be used, if so
  login.py save FILE   write FILE with the login, for the password on stdin
  login.py ask         ask for a new password and print it; nothing means
                       a random one
"""
from __future__ import annotations

import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

USER = "admin"
# bcrypt reads 72 bytes. FileBrowser wants 5 or more, and gets this password too
# on a native install without a qBittorrent login.
SHORTEST, LONGEST = 8, 72


def problem(password: str) -> str | None:
    """Why this can't be the password, or None.

    platforms/proxmox/install.sh and platforms/incus/install.sh have the same
    rules (login_password_problem), to refuse one before the container exists.
    """
    if not SHORTEST <= len(password) <= LONGEST:
        return f"The password needs {SHORTEST} to {LONGEST} characters."
    # Others arrive differently from one browser or terminal to the next.
    if not re.fullmatch(r"[!-~][ -~]*[!-~]", password):
        return ("The password can only have the letters A to Z, digits, the usual symbols and "
                "spaces, and no space at the start or the end.")
    return None


def save(path: Path, password: str, user: str = USER) -> bytes:
    """Write the login and return the hash. The old one stays if this fails."""
    import bcrypt       # here, because `check` runs before the venv exists
    hashed = bcrypt.hashpw(password.encode("ascii"), bcrypt.gensalt())
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".login.", dir=path.parent)     # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            json.dump({"username": user, "password_hash": hashed.decode("ascii")}, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return hashed


def ask() -> str:
    """Ask on the terminal until two answers match; "" for a random one."""
    try:
        while True:
            password = getpass.getpass("New password for the launchpad (Enter for a random one): ")
            if not password:
                return ""
            why = problem(password)
            if why is None and getpass.getpass("The same password again: ") != password:
                why = "Those were not the same."
            if why is None:
                return password
            print(why, file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped, no new password was set.")


def main(args: list[str]) -> str | None:
    if args == ["ask"]:
        print(ask())
        return None
    if args == ["check"] or (len(args) == 2 and args[0] == "save"):
        password = sys.stdin.read()
        why = problem(password)
        if why is None and args[0] == "save":
            save(Path(args[1]), password)
        return why
    return __doc__


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
