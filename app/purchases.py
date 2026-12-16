"""Purchasing (רכש): every project has up to three BOM files, one per purchase line
(רכש הנדסה / רכש מכאניקה / רכש חשמל), with totals per kit inside each BOM.

The budget of a BOM is the budget of its line in the project (the same number shown in the project screen).
Files are imported by fileimport.py.
"""
import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from .auth import require
from .db import connect, get_settings
from .projects import budget_lines, status_of

router = APIRouter(prefix="/api")
ADMIN = require("admin")


def build_summary(con) -> dict:
    s = get_settings(con)
    # Only the BOM files (mechanical, electrical). Engineering purchasing is typed in by hand in the project page.
    lines = {l["id"]: l for l in budget_lines(con) if l["kind"] == "purchases" and l["source"] == "bom"}
    projects = {r["id"]: dict(r) for r in con.execute("SELECT id, name, status FROM projects")}
    budgets = {(r[0], r[1]): r[2] for r in con.execute("SELECT project_id, line_id, budget FROM project_lines")}
    last = {(r[0], r[1]): {"filename": r[2], "imported_at": r[3]} for r in con.execute(
        "SELECT project_id, line_id, filename, imported_at FROM file_imports WHERE kind='purchases'"
        " AND project_id IS NOT NULL ORDER BY id")}
    boms: dict[tuple, dict] = {}

    def bom(pid: int, lid: int) -> dict:
        return boms.setdefault((pid, lid), {
            "project_id": pid, "project": projects[pid]["name"], "status": projects[pid]["status"],
            "line_id": lid, "line": lines[lid]["name"], "own_budget": budgets.get((pid, lid), 0.0),
            "last_file": last.get((pid, lid)), "kits": []})

    for k in con.execute("""
        SELECT k.id, k.project_id, k.line_id, k.name, k.budget, COALESCE(SUM(p.amount), 0) actual, COUNT(p.id) lines
        FROM kits k LEFT JOIN purchases p ON p.kit_id = k.id
        GROUP BY k.id ORDER BY k.name"""):
        if k["line_id"] not in lines:
            continue
        # Kit budgets are optional: a kit without one is "no budget", not an overrun.
        pct, st = status_of(k["budget"], k["actual"], s) if k["budget"] > 0 else (None, "none")
        bom(k["project_id"], k["line_id"])["kits"].append({
            "id": k["id"], "name": k["name"], "budget": k["budget"], "actual": k["actual"], "lines": k["lines"],
            "remaining": k["budget"] - k["actual"], "pct": pct, "status": st})
    for (pid, lid), b in budgets.items():  # a BOM line with a budget but no file yet
        if lid in lines and b > 0:
            bom(pid, lid)

    out, tb, ta = [], 0.0, 0.0
    for b in boms.values():
        actual = sum(k["actual"] for k in b["kits"])
        kits_budget = sum(k["budget"] for k in b["kits"])
        # Without a budget of its own, the BOM uses the sum of its kits' budgets.
        budget = b["own_budget"] if b["own_budget"] > 0 else kits_budget
        pct, st = status_of(budget, actual, s)
        out.append({**b, "key": f"{b['project_id']}-{b['line_id']}", "budget": budget,
                    "budget_from_kits": b["own_budget"] <= 0 and kits_budget > 0, "kits_budget": kits_budget,
                    "actual": actual, "remaining": budget - actual, "pct": pct, "status": st,
                    "lines": sum(k["lines"] for k in b["kits"]),
                    "kits_over": sum(1 for k in b["kits"] if k["status"] == "over")})
        tb += budget
        ta += actual
    order = {lid: i for i, lid in enumerate(lines)}
    out.sort(key=lambda b: (b["project"], order[b["line_id"]]))
    pct, st = status_of(tb, ta, s)
    by_line = []
    for lid, l in lines.items():
        mine = [b for b in out if b["line_id"] == lid]
        lb, la = sum(b["budget"] for b in mine), sum(b["actual"] for b in mine)
        p, sst = status_of(lb, la, s)
        by_line.append({"line_id": lid, "line": l["name"], "budget": lb, "actual": la, "pct": p, "status": sst})
    li = con.execute("""SELECT i.filename, i.imported_at, i.rows, i.total, u.full_name, u.username, pr.name project,
                               bl.name line
                        FROM file_imports i LEFT JOIN users u ON u.id=i.user_id LEFT JOIN projects pr ON pr.id=i.project_id
                        LEFT JOIN budget_lines bl ON bl.id=i.line_id
                        WHERE i.kind='purchases' ORDER BY i.id DESC LIMIT 1""").fetchone()
    return {
        "settings": s,
        "last_import": dict(li) if li else None,
        "totals": {"budget": tb, "actual": ta, "remaining": tb - ta, "pct": pct, "status": st},
        "by_line": by_line,
        "boms": out,
    }


@router.get("/purchases/summary")
def summary(_: dict = Depends(ADMIN)):
    with connect() as con:
        return build_summary(con)


@router.get("/purchases/summary.csv")
def summary_csv(_: dict = Depends(ADMIN)):
    with connect() as con:
        data = build_summary(con)
    labels = {"ok": "תקין", "warn": "קרוב לחריגה", "over": "חריגה", "none": "ללא תקציב"}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["פרויקט", "BOM", "ערכה", "תקציב", "רכש", "נשאר", "% ניצול", "מצב"])
    for b in data["boms"]:
        for k in b["kits"]:
            w.writerow([b["project"], b["line"], k["name"], k["budget"], k["actual"], k["remaining"], k["pct"] or "",
                        labels[k["status"]]])
        w.writerow([b["project"], b["line"], 'סה"כ BOM', b["budget"], b["actual"], b["remaining"], b["pct"] or "",
                    labels[b["status"]]])
    t = data["totals"]
    w.writerow(['סה"כ כללי', "", "", t["budget"], t["actual"], t["remaining"], t["pct"] or "", labels[t["status"]]])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="purchasing-summary.csv"'})


@router.get("/purchases")
def list_purchases(project_id: Optional[int] = None, line_id: Optional[int] = None, kit_id: Optional[int] = None,
                   _: dict = Depends(ADMIN)):
    sql = """SELECT p.*, pr.name project, k.name kit FROM purchases p
             JOIN projects pr ON pr.id=p.project_id JOIN kits k ON k.id=p.kit_id WHERE 1=1"""
    args: list = []
    for col, v in (("p.project_id", project_id), ("p.line_id", line_id), ("p.kit_id", kit_id)):
        if v:
            sql += f" AND {col}=?"
            args.append(v)
    with connect() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY p.source_row LIMIT 2000", args)]


@router.get("/projects")
def list_projects(_: dict = Depends(ADMIN)):
    with connect() as con:
        tpl = {(r[0], r[1]) for r in con.execute("SELECT project_id, kind FROM import_templates")}
        return [{"id": r["id"], "name": r["name"], "status": r["status"],
                 "learned": [k for k in ("purchases", "hours") if (r["id"], k) in tpl]}
                for r in con.execute("SELECT id, name, status FROM projects ORDER BY name")]


class BudgetIn(BaseModel):
    budget: float = Field(ge=0)


@router.put("/kits/{kid}/budget")
def set_kit_budget(kid: int, b: BudgetIn, _: dict = Depends(ADMIN)):
    with connect() as con:
        if not con.execute("UPDATE kits SET budget=? WHERE id=?", (b.budget, kid)).rowcount:
            raise HTTPException(404, "ערכה לא נמצאה")
    return {"ok": True}
