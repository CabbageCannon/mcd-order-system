"""Safely diagnose the administrator authentication configuration.

The script never prints, saves, or transmits a password, bcrypt hash, or JWT
secret. Add ``--check-password`` only when a developer is ready to enter a
password interactively at the local terminal.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import BACKEND_ENV_PATH, DEFAULT_JWT_SECRET, admin_password_hash_issue, settings
from app.core.security import verify_admin_password


def yes_no(value: bool) -> str:
    return "YES" if value else "NO"


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose admin authentication without exposing secrets.")
    parser.add_argument("--check-password", action="store_true", help="Prompt securely for one password verification attempt.")
    args = parser.parse_args()

    hash_issue = admin_password_hash_issue(settings.admin_password_hash)
    print(f"Backend env path: {BACKEND_ENV_PATH}")
    print(f"Env exists: {yes_no(BACKEND_ENV_PATH.exists())}")
    print(f"ADMIN_USERNAME loaded: {yes_no(bool(settings.admin_username))}")
    print(f"ADMIN_PASSWORD configured: {yes_no(bool(settings.admin_password))}")
    print(f"ADMIN_PASSWORD_HASH configured: {yes_no(bool(settings.admin_password_hash))}")
    print(f"Authentication source: {settings.admin_password_source}")
    if settings.admin_password_hash:
        prefix = settings.admin_password_hash[:4]
        print(f"bcrypt hash format: {'VALID' if not hash_issue else 'INVALID'} (prefix {prefix}, length {len(settings.admin_password_hash)})")
    else:
        print("bcrypt hash format: NOT CONFIGURED")
    print(f"JWT secret configured: {yes_no(bool(settings.jwt_secret))}")
    print(f"JWT secret using default: {yes_no(settings.jwt_secret == DEFAULT_JWT_SECRET)}")

    if not args.check_password:
        return 2 if hash_issue else 0
    if not sys.stdin.isatty():
        print("PASSWORD CHECK: SKIPPED (interactive terminal required)")
        return 2
    password = getpass.getpass("Enter admin password: ")
    try:
        passed = verify_admin_password(password)
    except Exception:
        print("PASSWORD CHECK: CONFIGURATION ERROR")
        return 2
    print(f"PASSWORD CHECK: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
