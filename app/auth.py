"""Authentication, sessions and role-based access control.

Roles:
  admin    - everything
  manager  - department manager: read-only, only assigned departments, hours and percentages (no money)
"""
import hashlib
import hmac
import secrets
import time
from typing import Optional

from fastapi import Cookie, Depends, HTTPException

from .db import connect

ROLES = ("admin", "manager")
SESSION_COOKIE = "bc_session"
SESSION_HOURS = 12
_PBKDF2_ITER = 240_000

# Simple in-memory brute-force protection: username -> (failures, locked_until)
_failures: dict[str, tuple[int, float]] = {}
MAX_FAILURES, LOCK_SECONDS = 5, 300


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITER)
    return f"pbkdf2_sha256${_PBKDF2_ITER}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


def check_lock(username: str) -> None:
    n, until = _failures.get(username.lower(), (0, 0))
    if until > time.time():
        raise HTTPException(429, f"יותר מדי ניסיונות כושלים. נסה שוב בעוד {int(until - time.time()) // 60 + 1} דקות")


def record_failure(username: str) -> None:
    key = username.lower()
    n, _ = _failures.get(key, (0, 0))
    n += 1
    _failures[key] = (0, time.time() + LOCK_SECONDS) if n >= MAX_FAILURES else (n, 0)


def clear_failures(username: str) -> None:
    _failures.pop(username.lower(), None)


def create_session(con, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    con.execute(
        "INSERT INTO sessions(token, user_id, expires_at) VALUES (?, ?, datetime('now', ?))",
        (token, user_id, f"+{SESSION_HOURS} hours"),
    )
    return token


def user_count(con) -> int:
    return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def load_user(con, user_id: int) -> dict:
    u = dict(con.execute(
        "SELECT id, username, full_name, role, active FROM users WHERE id=?", (user_id,)).fetchone())
    u["department_ids"] = [r[0] for r in con.execute(
        "SELECT department_id FROM user_departments WHERE user_id=?", (user_id,))]
    return u


def current_user(bc_session: Optional[str] = Cookie(None)) -> dict:
    if not bc_session:
        raise HTTPException(401, "נדרשת התחברות")
    with connect() as con:
        r = con.execute(
            "SELECT u.id FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token=? AND s.expires_at > datetime('now') AND u.active=1",
            (bc_session,),
        ).fetchone()
        if not r:
            raise HTTPException(401, "פג תוקף ההתחברות, יש להתחבר מחדש")
        return load_user(con, r[0])


def require(*roles: str):
    """Dependency factory: the current user must have one of the given roles."""
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "אין לך הרשאה לפעולה זו")
        return user
    return dep


def dept_scope(user: dict) -> Optional[list[int]]:
    """Departments the user may see. None = all departments."""
    return user["department_ids"] if user["role"] == "manager" else None


def effective_depts(user: dict, department_id: Optional[int]) -> Optional[list[int]]:
    """Combine an optional requested department filter with the user's scope."""
    scope = dept_scope(user)
    if department_id:
        if scope is not None and department_id not in scope:
            raise HTTPException(403, "אין לך הרשאה למחלקה זו")
        return [department_id]
    return scope


def assert_dept(user: dict, department_id: int) -> None:
    scope = dept_scope(user)
    if scope is not None and department_id not in scope:
        raise HTTPException(403, "אין לך הרשאה למחלקה זו")
