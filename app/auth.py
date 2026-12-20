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

# In-memory brute-force protection: key -> (failures, locked_until). Run a single worker process,
# or the counters are per process. Three keys per attempt:
#   user+IP - the usual case: 5 failures lock this user from this address only, so nobody can lock
#             the admin out from somewhere else just by typing wrong passwords;
#   IP      - one address guessing many users;
#   user    - a wide limit for guessing one user from many addresses.
_failures: dict[str, tuple[int, float]] = {}
_LIMITS = {"pair": (5, 300), "ip": (20, 900), "user": (50, 900)}  # kind -> (max failures, lock seconds)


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


def _keys(username: str, ip: str) -> dict[str, str]:
    u = username.strip().lower()
    return {"pair": f"p:{u}|{ip}", "ip": f"i:{ip}", "user": f"u:{u}"}


def check_lock(username: str, ip: str) -> None:
    now = time.time()
    until = max(_failures.get(k, (0, 0))[1] for k in _keys(username, ip).values())
    if until > now:
        raise HTTPException(429, f"יותר מדי ניסיונות כושלים. נסה שוב בעוד {int(until - now) // 60 + 1} דקות")


def record_failure(username: str, ip: str) -> None:
    now = time.time()
    if len(_failures) > 10_000:  # forget stale counters so the table cannot grow without bound
        for k in [k for k, (n, until) in _failures.items() if until < now]:
            del _failures[k]
    for kind, key in _keys(username, ip).items():
        limit, seconds = _LIMITS[kind]
        n = _failures.get(key, (0, 0))[0] + 1
        _failures[key] = (0, now + seconds) if n >= limit else (n, 0)


def clear_failures(username: str, ip: str) -> None:
    keys = _keys(username, ip)
    _failures.pop(keys["pair"], None)
    _failures.pop(keys["user"], None)


def token_hash(token: str) -> str:
    """Sessions are stored by the SHA-256 of their token, so a copy of the database cannot be used to sign in."""
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(con, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    con.execute(
        "INSERT INTO sessions(token, user_id, expires_at) VALUES (?, ?, datetime('now', ?))",
        (token_hash(token), user_id, f"+{SESSION_HOURS} hours"),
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
            (token_hash(bc_session),),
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
