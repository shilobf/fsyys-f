"""Project budget control system - FastAPI backend.

Everything is organized by project (not by year): each project has a budget per department,
actual costs (purchases from the BOM + Meckano hours), overhead, forecast to completion and profit.
"""
import os
import sqlite3
from typing import Optional

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import (
    ROLES, SESSION_COOKIE, SESSION_HOURS, check_lock, clear_failures, create_session, current_user, dept_scope,
    hash_password, load_user, record_failure, require, user_count, verify_password,
)
from .db import connect, get_settings, init_db, rows
from .fileimport import router as files_router
from .projects import router as projects_router
from .purchases import router as purchases_router

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
SECURE_COOKIE = os.environ.get("BUDGET_SECURE_COOKIE") == "1"  # set to 1 when served over HTTPS

app = FastAPI(title="מערכת בקרה תקציבית לפרויקטים")
init_db()
app.include_router(purchases_router)
app.include_router(projects_router)
app.include_router(files_router)

ANY = require(*ROLES)
ADMIN = require("admin")


# ---------------------------------------------------------------- models
class DepartmentIn(BaseModel):
    name: str = Field(min_length=1)
    manager: str = ""


class SettingsIn(BaseModel):
    """Partial update: only the fields sent are changed."""
    warn_threshold: Optional[float] = Field(None, gt=0, le=1000)
    over_threshold: Optional[float] = Field(None, gt=0, le=1000)
    currency: Optional[str] = Field(None, max_length=4)
    overhead_pct: Optional[float] = Field(None, ge=0, le=100)
    default_labor_rate: Optional[float] = Field(None, ge=0)


class LoginIn(BaseModel):
    username: str
    password: str


class SetupIn(BaseModel):
    username: str = Field(min_length=2, max_length=50)
    full_name: str = ""
    password: str = Field(min_length=8)


class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=50)
    full_name: str = ""
    role: str
    active: bool = True
    department_ids: list[int] = []
    password: Optional[str] = Field(None, min_length=8)  # required on create, optional on update


# ---------------------------------------------------------------- helpers
def _integrity(e: sqlite3.IntegrityError):
    msg = str(e)
    if "UNIQUE" in msg:
        raise HTTPException(409, "השם כבר קיים")
    if "FOREIGN KEY" in msg:
        raise HTTPException(400, "מחלקה לא קיימת")
    raise HTTPException(400, msg)


def _set_session_cookie(resp: Response, token: str):
    resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
                    samesite="strict", secure=SECURE_COOKIE, path="/")


# ---------------------------------------------------------------- auth
@app.get("/api/auth/status")
def auth_status(bc_session: Optional[str] = Cookie(None)):
    with connect() as con:
        if user_count(con) == 0:
            return {"needs_setup": True, "user": None}
    try:
        return {"needs_setup": False, "user": current_user(bc_session)}
    except HTTPException:
        return {"needs_setup": False, "user": None}


@app.post("/api/auth/setup")
def auth_setup(body: SetupIn, response: Response):
    """Create the first administrator. Only allowed while there are no users."""
    with connect() as con:
        if user_count(con) > 0:
            raise HTTPException(403, "המערכת כבר הוגדרה")
        cur = con.execute("INSERT INTO users(username, full_name, password_hash, role) VALUES (?,?,?, 'admin')",
                          (body.username.strip(), body.full_name.strip(), hash_password(body.password)))
        _set_session_cookie(response, create_session(con, cur.lastrowid))
        return load_user(con, cur.lastrowid)


@app.post("/api/auth/login")
def auth_login(body: LoginIn, response: Response):
    check_lock(body.username)
    with connect() as con:
        r = con.execute("SELECT id, password_hash, active FROM users WHERE username=?",
                        (body.username.strip(),)).fetchone()
        if not r or not verify_password(body.password, r["password_hash"]):
            record_failure(body.username)
            raise HTTPException(401, "שם משתמש או סיסמה שגויים")
        if not r["active"]:
            raise HTTPException(403, "המשתמש מושבת. פנה למנהל המערכת")
        clear_failures(body.username)
        _set_session_cookie(response, create_session(con, r["id"]))
        return load_user(con, r["id"])


@app.post("/api/auth/logout")
def auth_logout(response: Response, bc_session: Optional[str] = Cookie(None)):
    if bc_session:
        with connect() as con:
            con.execute("DELETE FROM sessions WHERE token=?", (bc_session,))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/password")
def change_password(body: PasswordIn, user: dict = Depends(ANY), bc_session: Optional[str] = Cookie(None)):
    with connect() as con:
        r = con.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
        if not verify_password(body.current_password, r["password_hash"]):
            raise HTTPException(400, "הסיסמה הנוכחית שגויה")
        con.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new_password), user["id"]))
        # Sign out every other session of this user.
        con.execute("DELETE FROM sessions WHERE user_id=? AND token<>?", (user["id"], bc_session))
    return {"ok": True}


# ---------------------------------------------------------------- users (admin)
@app.get("/api/users")
def list_users(_: dict = Depends(ADMIN)):
    with connect() as con:
        users = rows(con.execute("SELECT id, username, full_name, role, active, created_at FROM users ORDER BY username"))
        links: dict[int, list[int]] = {}
        for r in con.execute("SELECT user_id, department_id FROM user_departments"):
            links.setdefault(r[0], []).append(r[1])
        for u in users:
            u["department_ids"] = links.get(u["id"], [])
        return users


def _validate_user(con, body: UserIn, user_id: Optional[int], me: dict):
    if body.role not in ROLES:
        raise HTTPException(400, "תפקיד לא חוקי")
    if body.role == "manager" and not body.department_ids:
        raise HTTPException(400, "מנהל מחלקה חייב להיות משויך לפחות למחלקה אחת")
    if user_id == me["id"] and (body.role != "admin" or not body.active):
        raise HTTPException(400, "אי אפשר להסיר הרשאת מנהל מעצמך או להשבית את עצמך")
    if user_id:
        was_admin = con.execute("SELECT role='admin' AND active=1 FROM users WHERE id=?", (user_id,)).fetchone()
        if was_admin and was_admin[0] and (body.role != "admin" or not body.active):
            if con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0] <= 1:
                raise HTTPException(400, "חייב להישאר לפחות מנהל מערכת פעיל אחד")


def _save_user_departments(con, user_id: int, body: UserIn):
    con.execute("DELETE FROM user_departments WHERE user_id=?", (user_id,))
    if body.role == "manager":
        con.executemany("INSERT INTO user_departments(user_id, department_id) VALUES (?,?)",
                        [(user_id, d) for d in set(body.department_ids)])


@app.post("/api/users", status_code=201)
def create_user(body: UserIn, me: dict = Depends(ADMIN)):
    if not body.password:
        raise HTTPException(400, "יש להגדיר סיסמה ראשונית (לפחות 8 תווים)")
    try:
        with connect() as con:
            _validate_user(con, body, None, me)
            cur = con.execute(
                "INSERT INTO users(username, full_name, password_hash, role, active) VALUES (?,?,?,?,?)",
                (body.username.strip(), body.full_name.strip(), hash_password(body.password), body.role, int(body.active)))
            _save_user_departments(con, cur.lastrowid, body)
            return load_user(con, cur.lastrowid)
    except sqlite3.IntegrityError as e:
        if "UNIQUE" in str(e):
            raise HTTPException(409, "שם המשתמש כבר קיים")
        _integrity(e)


@app.put("/api/users/{uid}")
def update_user(uid: int, body: UserIn, me: dict = Depends(ADMIN)):
    try:
        with connect() as con:
            if not con.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                raise HTTPException(404, "משתמש לא נמצא")
            _validate_user(con, body, uid, me)
            con.execute("UPDATE users SET username=?, full_name=?, role=?, active=? WHERE id=?",
                        (body.username.strip(), body.full_name.strip(), body.role, int(body.active), uid))
            if body.password:
                con.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.password), uid))
            if body.password or not body.active:
                con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            _save_user_departments(con, uid, body)
            return load_user(con, uid)
    except sqlite3.IntegrityError as e:
        if "UNIQUE" in str(e):
            raise HTTPException(409, "שם המשתמש כבר קיים")
        _integrity(e)


@app.delete("/api/users/{uid}")
def delete_user(uid: int, me: dict = Depends(ADMIN)):
    if uid == me["id"]:
        raise HTTPException(400, "אי אפשר למחוק את המשתמש שלך")
    with connect() as con:
        r = con.execute("SELECT role, active FROM users WHERE id=?", (uid,)).fetchone()
        if r and r["role"] == "admin" and r["active"] and \
           con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0] <= 1:
            raise HTTPException(400, "חייב להישאר לפחות מנהל מערכת פעיל אחד")
        con.execute("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True}


# ---------------------------------------------------------------- departments
@app.get("/api/departments")
def list_departments(user: dict = Depends(ANY)):
    scope = dept_scope(user)
    with connect() as con:
        out = rows(con.execute("SELECT * FROM departments ORDER BY name"))
    return out if scope is None else [d for d in out if d["id"] in scope]


@app.post("/api/departments", status_code=201)
def create_department(d: DepartmentIn, _: dict = Depends(ADMIN)):
    try:
        with connect() as con:
            cur = con.execute("INSERT INTO departments(name, manager) VALUES (?,?)", (d.name.strip(), d.manager))
            return {"id": cur.lastrowid, **d.model_dump()}
    except sqlite3.IntegrityError as e:
        _integrity(e)


@app.put("/api/departments/{did}")
def update_department(did: int, d: DepartmentIn, _: dict = Depends(ADMIN)):
    try:
        with connect() as con:
            con.execute("UPDATE departments SET name=?, manager=? WHERE id=?", (d.name.strip(), d.manager, did))
            return {"id": did, **d.model_dump()}
    except sqlite3.IntegrityError as e:
        _integrity(e)


@app.delete("/api/departments/{did}")
def delete_department(did: int, _: dict = Depends(ADMIN)):
    with connect() as con:
        if con.execute("SELECT 1 FROM budget_lines WHERE department_id=?", (did,)).fetchone():
            raise HTTPException(400, "למחלקה הזו יש שורות תקציב בכל פרויקט, ולכן אי אפשר למחוק אותה. אפשר לשנות לה שם")
        con.execute("DELETE FROM departments WHERE id=?", (did,))
    return {"ok": True}


# ---------------------------------------------------------------- settings
@app.get("/api/settings")
def read_settings(_: dict = Depends(ANY)):
    with connect() as con:
        return get_settings(con)


@app.put("/api/settings")
def write_settings(s: SettingsIn, _: dict = Depends(ADMIN)):
    changes = {k: v for k, v in s.model_dump(exclude_unset=True).items() if v is not None}
    with connect() as con:
        merged = {**get_settings(con), **changes}
        if merged["warn_threshold"] > merged["over_threshold"]:
            raise HTTPException(400, "סף האזהרה חייב להיות קטן או שווה לסף החריגה")
        for k, v in changes.items():
            con.execute("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, str(v)))
        return get_settings(con)


# ---------------------------------------------------------------- static frontend
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))
