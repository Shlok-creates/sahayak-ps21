"""One-time manual CLI to create a user (admin or super_admin).

DEVIATION NOTE: The architecture does not specify how the initial Super Admin
account is bootstrapped while keeping zero seed data in migrations. This script
is NEVER run automatically; a developer runs it manually when provisioning an
environment.
"""

from getpass import getpass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from app.db import SessionLocal
from app.models import User, UserRole
from app.security.hashing import hash_secret


def main() -> int:
    username = input("Username: ").strip()
    if not username:
        print("Error: username cannot be empty.", file=sys.stderr)
        return 1

    password = getpass("Password: ")
    if not password:
        print("Error: password cannot be empty.", file=sys.stderr)
        return 1

    role_input = input("Role (admin / super_admin): ").strip().lower()
    try:
        role = UserRole(role_input)
    except ValueError:
        print("Error: role must be 'admin' or 'super_admin'.", file=sys.stderr)
        return 1

    institution = input("Institution name [PS21 Institution]: ").strip() or "PS21 Institution"
    login_code = getpass("Login code: ")
    if not login_code:
        print("Error: login code cannot be empty.", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.username == username))
        if existing is not None:
            print(f"Error: username '{username}' already exists.", file=sys.stderr)
            return 1

        user = User(
            username=username,
            password_hash=hash_secret(password),
            login_code_hash=hash_secret(login_code),
            role=role,
            is_active=True,
            failed_login_count=0,
            token_version=0,
            institution_name=institution,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        print(f"Created {user.role.value} user '{user.username}' (id={user.id}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
