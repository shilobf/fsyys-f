"""Projects: fixed budget lines per project, actual costs, overhead, forecast and profit.

Budget lines (db.BUDGET_LINES), each belonging to a department:
  - purchases lines (רכש הנדסה / מכאניקה / חשמל): budget in money, actual = the project's BOM file of that line;
  - hours lines (שעות הנדסה / הרכבות / כבילה): budget = planned hours x price per hour,
    actual = Meckano hours of the department's employees x the same price per hour.
Forecast to completion: an active project is expected to cost at least its budget (max(budget, actual));
a closed project costs what it actually cost.
Overhead (default 12%) is added on top of the budget (plan) and of the forecast.
Departments are measured by saving / overrun (see measures()): engineering, assembly and cabling
in hours, purchasing in money (all 3 BOMs). Hours of employees without a department are not counted.
"""
import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from .auth import ROLES, dept_scope, require
from .db import connect, get_settings

router = APIRouter(prefix="/api")
ADMIN = require("admin")
ANY = require(*ROLES)
DETAILS = ("code", "customer", "manager", "start_date", "end_date")  # free-text project details
HOURS_ORDER = ("hours_eng", "hours_assembly", "hours_cabling")
PURCHASING = "רכש"


def status_of(budget: float, actual: float, s: dict) -> tuple[Optional[float], str]:
    if budget <= 0:
        return None, ("over" if actual > 0 else "none")
    pct = round(actual / budget * 100, 1)
    if pct > s["over_threshold"]:
        return pct, "over"
    if pct >= s["warn_threshold"]:
        return pct, "warn"
    return pct, "ok"


def _pct(a: float, b: float) -> Optional[float]:
    return round(a / b * 100, 1) if b else None


def budget_lines(con) -> list[dict]:
    return [dict(r) for r in con.execute("""
        SELECT l.id, l.code, l.name, l.kind, l.source, l.department_id, d.name department, l.rate
        FROM budget_lines l JOIN departments d ON d.id = l.department_id ORDER BY l.sort, l.id""")]


def _finish_measure(m: dict, s: dict) -> dict:
    for k in ("budget", "actual", "forecast"):
        m[k] = round(m[k], 2)
    m["saving"] = round(m["budget"] - m["forecast"], 2)   # >0 saved, <0 overrun
    m["saving_pct"] = _pct(m["saving"], m["budget"])
    m["pct"], m["status"] = status_of(m["budget"], m["actual"], s)
    for part in m.get("parts", []):
        _finish_measure(part, s)
    return m


def measures(rows: list[dict], closed: bool, s: dict) -> list[dict]:
    """Department measures of one project.

    הנדסה / ייצור הרכבות / ייצור כבילה are measured in hours: planned vs actual hours.
    רכש is measured in money: the budget of the 3 BOMs vs what was actually bought.
    Forecast: an active project is expected to use at least its budget; a closed one used what it used.
    """
    out = []
    by_code = {r["code"]: r for r in rows}
    for code in HOURS_ORDER:
        r = by_code.get(code)
        if r:
            out.append({"key": code, "department": r["department"], "unit": "hours", "budget": r["hours_budget"],
                        "actual": r["hours"], "forecast": r["hours"] if closed else max(r["hours_budget"], r["hours"])})
    parts = [{"key": r["code"], "department": r["name"], "unit": "money", "budget": r["budget"],
              "actual": r["cost"], "forecast": r["forecast"]} for r in rows if r["kind"] == "purchases"]
    out.append({"key": "purchasing", "department": PURCHASING, "unit": "money", "parts": parts,
                **{k: sum(x[k] for x in parts) for k in ("budget", "actual", "forecast")}})
    return [_finish_measure(m, s) for m in out]


def sum_measures(per_project: list[list[dict]], s: dict) -> list[dict]:
    """The same measures added up across projects."""
    acc: dict[str, dict] = {}
    for ms in per_project:
        for m in ms:
            a = acc.setdefault(m["key"], {"key": m["key"], "department": m["department"], "unit": m["unit"],
                                          "budget": 0.0, "actual": 0.0, "forecast": 0.0, "projects": 0,
                                          **({"parts": {}} if "parts" in m else {})})
            if m["budget"] or m["actual"]:
                a["projects"] += 1
            for k in ("budget", "actual", "forecast"):
                a[k] += m[k]
            for part in m.get("parts", []):
                b = a["parts"].setdefault(part["key"], {"key": part["key"], "department": part["department"],
                                                        "unit": "money", "budget": 0.0, "actual": 0.0, "forecast": 0.0})
                for k in ("budget", "actual", "forecast"):
                    b[k] += part[k]
    out = []
    for a in acc.values():
        if "parts" in a:
            a["parts"] = list(a["parts"].values())
        out.append(_finish_measure(a, s))
    return out


def compute(con) -> dict:
    s = get_settings(con)
    oh = s["overhead_pct"] / 100
    lines = budget_lines(con)
    hours_line = {l["department_id"]: l for l in lines if l["kind"] == "hours"}
    projects = [dict(r) for r in con.execute(
        f"SELECT id, name, revenue, status, {', '.join(DETAILS)} FROM projects ORDER BY name")]
    plan = {(r["project_id"], r["line_id"]): dict(r) for r in con.execute("SELECT * FROM project_lines")}
    bought = {(r[0], r[1]): r[2] for r in con.execute(
        "SELECT project_id, line_id, SUM(amount) FROM purchases GROUP BY project_id, line_id")}
    worked: dict[tuple, float] = {}
    for r in con.execute("""SELECT l.project_id, e.department_id, SUM(l.hours) h FROM labor_entries l
                            JOIN employees e ON e.name = l.employee GROUP BY l.project_id, e.department_id"""):
        if r["department_id"] in hours_line:  # hours of employees without a department are not counted
            worked[(r["project_id"], r["department_id"])] = r["h"]
    last_bom = {(r[0], r[1]): {"filename": r[2], "imported_at": r[3]} for r in con.execute(
        "SELECT project_id, line_id, filename, imported_at FROM file_imports WHERE kind='purchases'"
        " AND project_id IS NOT NULL ORDER BY id")}

    out = []
    for p in projects:
        pid, closed = p["id"], p["status"] == "closed"
        rows = []
        for l in lines:
            x = plan.get((pid, l["id"]), {})
            row = {"line_id": l["id"], "code": l["code"], "name": l["name"], "kind": l["kind"],
                   "department_id": l["department_id"], "department": l["department"]}
            if l["kind"] == "purchases":
                manual = l["source"] == "manual"  # actual typed in by hand, no BOM file
                row.update(budget=x.get("budget", 0.0),
                           cost=x.get("actual", 0.0) if manual else bought.get((pid, l["id"]), 0.0),
                           manual=manual, hours_budget=None, hours=None, rate=None,
                           last_file=None if manual else last_bom.get((pid, l["id"])))
            else:
                own = x.get("rate")
                rate = own if own is not None else (l["rate"] if l["rate"] is not None else s["default_labor_rate"])
                hb, h = x.get("hours", 0.0), worked.get((pid, l["department_id"]), 0.0)
                row.update(budget=hb * rate, cost=h * rate, hours_budget=hb, hours=h, rate=rate,
                           own_rate=own, default_rate=l["rate"])
            rows.append(row)
        for r in rows:
            r["forecast"] = r["cost"] if closed else max(r["budget"], r["cost"])
            r["cost_pct"], r["cost_status"] = status_of(r["budget"], r["cost"], s)
            if r["kind"] == "hours":
                r["hours_pct"], r["hours_status"] = status_of(r["hours_budget"], r["hours"], s)
            else:
                r["hours_pct"], r["hours_status"] = None, "none"
            r["remaining"] = r["budget"] - r["cost"]
            for k in ("budget", "cost", "forecast", "remaining", "hours", "hours_budget"):
                if r.get(k) is not None:
                    r[k] = round(r[k], 2)

        rev = p["revenue"]
        hrs = [r for r in rows if r["kind"] == "hours"]
        pur = [r for r in rows if r["kind"] == "purchases"]
        t = {"budget": sum(r["budget"] for r in rows), "cost": sum(r["cost"] for r in rows),
             "forecast": sum(r["forecast"] for r in rows),
             "hours_budget": sum(r["hours_budget"] for r in hrs), "hours": sum(r["hours"] for r in hrs),
             "purchases": sum(r["cost"] for r in pur), "labor_cost": sum(r["cost"] for r in hrs)}
        t = {k: round(v, 2) for k, v in t.items()}
        cost_pct, cost_status = status_of(t["budget"], t["cost"], s)
        hours_pct, hours_status = status_of(t["hours_budget"], t["hours"], s)
        plan_total, fc_total = t["budget"] * (1 + oh), t["forecast"] * (1 + oh)
        out.append({
            "id": pid, "name": p["name"], "status": p["status"], "revenue": rev, "has_revenue": rev > 0,
            **{k: p[k] for k in DETAILS},
            "lines": rows, "measures": measures(rows, closed, s), **t,
            "plan_overhead": round(t["budget"] * oh, 2), "plan_total": round(plan_total, 2),
            "plan_profit": round(rev - plan_total, 2), "plan_margin": _pct(rev - plan_total, rev),
            "actual_overhead": round(t["cost"] * oh, 2), "actual_total": round(t["cost"] * (1 + oh), 2),
            "forecast_overhead": round(t["forecast"] * oh, 2), "forecast_total": round(fc_total, 2),
            "forecast_profit": round(rev - fc_total, 2), "forecast_margin": _pct(rev - fc_total, rev),
            "cost_pct": cost_pct, "cost_status": cost_status, "hours_pct": hours_pct, "hours_status": hours_status,
            "remaining": round(t["budget"] - t["cost"], 2),
        })
    return {"settings": s, "lines": lines, "projects": out}


def overview(con) -> dict:
    data = compute(con)
    s, projects = data["settings"], data["projects"]
    with_rev = [p for p in projects if p["has_revenue"]]
    keys = ("budget", "plan_overhead", "plan_total", "cost", "actual_overhead", "forecast", "forecast_overhead",
            "forecast_total", "hours", "hours_budget")
    tot = {k: round(sum(p[k] for p in projects), 2) for k in keys}
    tot["revenue"] = round(sum(p["revenue"] for p in with_rev), 2)
    tot["plan_profit"] = round(sum(p["plan_profit"] for p in with_rev), 2)
    tot["forecast_profit"] = round(sum(p["forecast_profit"] for p in with_rev), 2)
    tot["plan_margin"] = _pct(tot["plan_profit"], tot["revenue"])
    tot["forecast_margin"] = _pct(tot["forecast_profit"], tot["revenue"])
    tot["cost_pct"], tot["cost_status"] = status_of(tot["budget"], tot["cost"], s)
    tot["projects"] = len(projects)
    tot["active"] = sum(1 for p in projects if p["status"] != "closed")
    tot["without_revenue"] = [p["name"] for p in projects if not p["has_revenue"] and (p["budget"] or p["cost"])]

    # Department measures across all projects together.
    by_dept = sum_measures([p["measures"] for p in projects], s)

    alerts = []
    for p in projects:
        if p["status"] == "closed":
            continue
        for r in p["lines"]:
            kind = "hours" if r["kind"] == "hours" else "cost"
            st = r[f"{kind}_status"]
            if st in ("warn", "over"):
                alerts.append({"project": p["name"], "project_id": p["id"], "line": r["name"], "kind": kind,
                               "status": st, "pct": r[f"{kind}_pct"],
                               "budget": r["budget" if kind == "cost" else "hours_budget"],
                               "actual": r["cost" if kind == "cost" else "hours"]})
    alerts.sort(key=lambda a: (a["status"] != "over", -(a["pct"] or 1e9)))
    return {"settings": s, "lines": data["lines"], "totals": tot, "by_department": by_dept, "projects": projects,
            "alerts": alerts}


# ---------------------------------------------------------------- admin: overview and projects
@router.get("/overview")
def get_overview(_: dict = Depends(ADMIN)):
    with connect() as con:
        return overview(con)


@router.get("/projects.csv")
def projects_csv(_: dict = Depends(ADMIN)):
    with connect() as con:
        d = overview(con)
    oh = d["settings"]["overhead_pct"]
    blank = lambda v: "" if v is None else v  # noqa: E731
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["פרויקט", "סטטוס", "שורת תקציב", "מחלקה", "שעות מתוכננות", "מחיר לשעה", "תקציב", "שעות בפועל",
                "עלות בפועל", "תחזית לסיום"])
    for p in d["projects"]:
        st = "הסתיים" if p["status"] == "closed" else "פעיל"
        for r in p["lines"]:
            w.writerow([p["name"], st, r["name"], r["department"], blank(r["hours_budget"]), blank(r["rate"]),
                        r["budget"], blank(r["hours"]), r["cost"], r["forecast"]])
    w.writerow([])
    w.writerow(["פרויקט", "הכנסה", "תקציב", f"תקורות {oh:g}% על התקציב", "רווח מתוכנן", "עלות בפועל",
                "תחזית לסיום", f"תקורות {oh:g}% על התחזית", "רווח צפוי", "% רווח צפוי"])
    for p in d["projects"]:
        w.writerow([p["name"], p["revenue"], p["budget"], p["plan_overhead"], p["plan_profit"], p["cost"],
                    p["forecast"], p["forecast_overhead"], p["forecast_profit"], blank(p["forecast_margin"])])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="projects.csv"'})


DATE_RX = r"^(\d{4}-\d\d-\d\d)?$"


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    revenue: float = Field(0, ge=0)
    code: str = Field("", max_length=50)
    customer: str = Field("", max_length=200)
    manager: str = Field("", max_length=200)
    start_date: str = Field("", pattern=DATE_RX)
    end_date: str = Field("", pattern=DATE_RX)


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    revenue: Optional[float] = Field(None, ge=0)
    status: Optional[str] = Field(None, pattern="^(active|closed)$")
    code: Optional[str] = Field(None, max_length=50)
    customer: Optional[str] = Field(None, max_length=200)
    manager: Optional[str] = Field(None, max_length=200)
    start_date: Optional[str] = Field(None, pattern=DATE_RX)
    end_date: Optional[str] = Field(None, pattern=DATE_RX)


def _check_code(con, code: str, pid: int = 0):
    if code and con.execute("SELECT 1 FROM projects WHERE code=? AND id<>?", (code, pid)).fetchone():
        raise HTTPException(409, f"מספר הפרויקט {code} כבר שייך לפרויקט אחר")


class LineBudgetIn(BaseModel):
    budget: Optional[float] = Field(None, ge=0)      # purchases lines
    actual: Optional[float] = Field(None, ge=0)      # purchases lines typed in by hand (no BOM): actual cost
    hours: Optional[float] = Field(None, ge=0)       # hours lines
    rate: Optional[float] = Field(None, ge=0)        # hours lines: price per hour in this project
    clear_rate: bool = False                         # use the line's default price


def _project_exists(con, pid: int):
    if not con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
        raise HTTPException(404, "פרויקט לא נמצא")


@router.post("/projects", status_code=201)
def create_project(p: ProjectIn, _: dict = Depends(ADMIN)):
    with connect() as con:
        if con.execute("SELECT 1 FROM projects WHERE name=?", (p.name.strip(),)).fetchone():
            raise HTTPException(409, "פרויקט בשם הזה כבר קיים")
        d = {k: getattr(p, k).strip() for k in DETAILS}
        _check_code(con, d["code"])
        cur = con.execute(f"INSERT INTO projects(name, revenue, {', '.join(DETAILS)}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (p.name.strip(), p.revenue, *d.values()))
        return {"id": cur.lastrowid}


@router.put("/projects/{pid}")
def update_project(pid: int, b: ProjectUpdate, _: dict = Depends(ADMIN)):
    with connect() as con:
        _project_exists(con, pid)
        if b.name is not None:
            if con.execute("SELECT 1 FROM projects WHERE name=? AND id<>?", (b.name.strip(), pid)).fetchone():
                raise HTTPException(409, "פרויקט בשם הזה כבר קיים")
            con.execute("UPDATE projects SET name=? WHERE id=?", (b.name.strip(), pid))
        if b.revenue is not None:
            con.execute("UPDATE projects SET revenue=? WHERE id=?", (b.revenue, pid))
        if b.status is not None:
            con.execute("UPDATE projects SET status=? WHERE id=?", (b.status, pid))
        for k in DETAILS:
            v = getattr(b, k)
            if v is not None:
                if k == "code":
                    _check_code(con, v.strip(), pid)
                con.execute(f"UPDATE projects SET {k}=? WHERE id=?", (v.strip(), pid))
    return {"ok": True}


@router.get("/projects/{pid}/weekly")
def project_weekly(pid: int, _: dict = Depends(ADMIN)):
    """Hours and labour cost of a project per week (weeks start on Sunday), for the cumulative cost chart.
    Only employees of a department with an hours line count, priced like the project's hours lines."""
    with connect() as con:
        _project_exists(con, pid)
        p = next(x for x in compute(con)["projects"] if x["id"] == pid)
        rate = {r["department_id"]: r["rate"] for r in p["lines"] if r["kind"] == "hours"}
        weeks: dict[str, dict] = {}
        for r in con.execute("""
                SELECT date(l.date, '-' || strftime('%w', l.date) || ' days') week, e.department_id, SUM(l.hours) h
                FROM labor_entries l JOIN employees e ON e.name = l.employee
                WHERE l.project_id=? AND l.date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                GROUP BY week, e.department_id ORDER BY week""", (pid,)):
            if r["department_id"] not in rate:
                continue
            w = weeks.setdefault(r["week"], {"week": r["week"], "hours": 0.0, "cost": 0.0})
            w["hours"] += r["h"]
            w["cost"] += r["h"] * rate[r["department_id"]]
    out, cum_h, cum_c = [], 0.0, 0.0
    for w in weeks.values():
        cum_h += w["hours"]
        cum_c += w["cost"]
        out.append({**{k: round(v, 2) if isinstance(v, float) else v for k, v in w.items()},
                    "cum_hours": round(cum_h, 2), "cum_cost": round(cum_c, 2)})
    return {"weeks": out, "labor_budget": round(sum(r["budget"] for r in p["lines"] if r["kind"] == "hours"), 2),
            "hours_budget": p["hours_budget"]}


@router.delete("/projects/{pid}")
def delete_project(pid: int, _: dict = Depends(ADMIN)):
    with connect() as con:
        _project_exists(con, pid)
        con.execute("DELETE FROM import_templates WHERE project_id=?", (pid,))
        con.execute("DELETE FROM projects WHERE id=?", (pid,))
    return {"ok": True}


@router.put("/projects/{pid}/lines/{lid}")
def set_line_budget(pid: int, lid: int, b: LineBudgetIn, _: dict = Depends(ADMIN)):
    with connect() as con:
        _project_exists(con, pid)
        line = con.execute("SELECT kind, source FROM budget_lines WHERE id=?", (lid,)).fetchone()
        if not line:
            raise HTTPException(404, "שורת תקציב לא נמצאה")
        if b.actual is not None and line["source"] != "manual":
            raise HTTPException(400, "בשורה הזו העלות בפועל מגיעה מקובץ BOM, ואי אפשר להקליד אותה")
        con.execute("INSERT OR IGNORE INTO project_lines(project_id, line_id) VALUES (?, ?)", (pid, lid))
        where = (pid, lid)
        if line["kind"] == "purchases":
            if b.budget is not None:
                con.execute("UPDATE project_lines SET budget=? WHERE project_id=? AND line_id=?", (b.budget, *where))
            if b.actual is not None:
                con.execute("UPDATE project_lines SET actual=? WHERE project_id=? AND line_id=?", (b.actual, *where))
        else:
            if b.hours is not None:
                con.execute("UPDATE project_lines SET hours=? WHERE project_id=? AND line_id=?", (b.hours, *where))
            if b.clear_rate:
                con.execute("UPDATE project_lines SET rate=NULL WHERE project_id=? AND line_id=?", where)
            elif b.rate is not None:
                con.execute("UPDATE project_lines SET rate=? WHERE project_id=? AND line_id=?", (b.rate, *where))
    return {"ok": True}


@router.get("/projects/{pid}/hours")
def project_hours(pid: int, _: dict = Depends(ADMIN)):
    """Imported hours of a project, per employee, with the employee's department."""
    with connect() as con:
        return [dict(r) for r in con.execute("""
            SELECT l.employee, d.name department, COUNT(*) days, SUM(l.hours) hours, MIN(l.date) first, MAX(l.date) last
            FROM labor_entries l LEFT JOIN employees e ON e.name = l.employee
            LEFT JOIN departments d ON d.id = e.department_id
            WHERE l.project_id=? GROUP BY l.employee ORDER BY hours DESC""", (pid,))]


# ---------------------------------------------------------------- budget lines (admin)
class LineIn(BaseModel):
    rate: Optional[float] = Field(None, ge=0)
    clear_rate: bool = False


@router.get("/budget-lines")
def list_lines(_: dict = Depends(ADMIN)):
    with connect() as con:
        return budget_lines(con)


@router.put("/budget-lines/{lid}")
def update_line(lid: int, b: LineIn, _: dict = Depends(ADMIN)):
    """Default price per hour of an hours line (used when a project does not set its own)."""
    with connect() as con:
        rate = None if b.clear_rate else b.rate
        if not con.execute("UPDATE budget_lines SET rate=? WHERE id=? AND kind='hours'", (rate, lid)).rowcount:
            raise HTTPException(404, "שורת שעות לא נמצאה")
    return {"ok": True}


# ---------------------------------------------------------------- employees (admin)
class EmployeeIn(BaseModel):
    department_id: Optional[int] = None


@router.get("/employees")
def list_employees(_: dict = Depends(ADMIN)):
    with connect() as con:
        return [dict(r) for r in con.execute("""
            SELECT e.id, e.name, e.department_id, COALESCE(SUM(l.hours), 0) hours,
                   COUNT(DISTINCT l.project_id) projects
            FROM employees e LEFT JOIN labor_entries l ON l.employee = e.name
            GROUP BY e.id ORDER BY e.department_id IS NOT NULL, e.name""")]


@router.put("/employees/{eid}")
def update_employee(eid: int, b: EmployeeIn, _: dict = Depends(ADMIN)):
    with connect() as con:
        if b.department_id and not con.execute(
                "SELECT 1 FROM budget_lines WHERE department_id=? AND kind='hours'", (b.department_id,)).fetchone():
            raise HTTPException(400, "אפשר לשייך עובד רק למחלקה שנמדדת לפי שעות")
        if not con.execute("UPDATE employees SET department_id=? WHERE id=?", (b.department_id or None, eid)).rowcount:
            raise HTTPException(404, "עובד לא נמצא")
    return {"ok": True}


# ---------------------------------------------------------------- department managers: hours and percentages only
@router.get("/hours-view")
def hours_view(user: dict = Depends(ANY)):
    """Per project and budget line of the user's departments: planned vs actual hours and utilization. No money."""
    scope = dept_scope(user)
    with connect() as con:
        data = compute(con)
        names = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM departments")}
    out = []
    for p in data["projects"]:
        for r in p["lines"]:
            if scope is not None and r["department_id"] not in scope:
                continue
            if not (r["budget"] or r["cost"] or r["hours_budget"] or r["hours"]):
                continue
            out.append({"project": p["name"], "project_status": p["status"], "line": r["name"], "kind": r["kind"],
                        "department": r["department"], "hours_budget": r["hours_budget"], "hours": r["hours"],
                        "hours_pct": r["hours_pct"], "hours_status": r["hours_status"],
                        "cost_pct": r["cost_pct"], "cost_status": r["cost_status"]})
    depts = sorted(names[d] for d in scope if d in names) if scope is not None else None
    return {"departments": depts, "rows": out}
