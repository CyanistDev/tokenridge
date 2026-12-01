"""Set a local account's password straight in the database, for a lost admin password.

Run inside the app's container:
    docker exec -it tokenridge python -m app.set_password admin
It asks for the new password twice (nothing shows while typing). Sessions of that account end, as
when the password is changed on the Access page.
"""

import getpass
import sys

from sqlalchemy import select

from .api import PASSWORD_MIN
from .auth import set_password_of
from .db import SessionLocal, User


def main() -> int:
    # 1. Which account.
    if len(sys.argv) != 2:
        print("Usage: python -m app.set_password <username>")
        return 2
    username = sys.argv[1]
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == username, User.source == "local"))
        if not user:
            print(f"No local account named '{username}'.")
            return 1

        # 2. The new password, typed twice.
        password = getpass.getpass("New password: ")
        if len(password) < PASSWORD_MIN:
            print(f"The password needs at least {PASSWORD_MIN} characters; nothing changed.")
            return 1
        if getpass.getpass("Again: ") != password:
            print("The two passwords differ; nothing changed.")
            return 1

        # 3. Save it.
        set_password_of(user, password)  # also signs the account's sessions out
        db.commit()
    print(f"Password of '{username}' set.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
