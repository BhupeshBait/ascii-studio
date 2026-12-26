"""Account tools:   python -m app.manage create-admin <username>"""
import getpass
import sys

from fastapi import HTTPException
from sqlalchemy import delete, select

from .auth import check_new_account
from .db import SessionLocal, init_db
from .models import AuthSession, User
from .security import hash_password


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] != "create-admin":
        sys.exit("Usage: python -m app.manage create-admin <username>")
    name = sys.argv[2].strip().lower()
    password = getpass.getpass("Password (10+ characters): ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match")
    try:
        check_new_account(name, password)
    except HTTPException as e:
        sys.exit(e.detail)
    init_db()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == name))
        if user:
            db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        else:
            user = User(username=name, password_hash="")
            db.add(user)
        user.password_hash, user.role, user.is_active = hash_password(password), "admin", True
        db.commit()
    print(f"Admin '{name}' is ready.")


if __name__ == "__main__":
    main()
