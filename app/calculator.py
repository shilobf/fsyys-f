"""Starting data from the costing calculator ("מחשבון"): project details, revenue and the base budget
of the 6 lines (purchases in money, hours per department).

The calculator's layout is read flexibly:
- a label with its value beside it ("שם פרויקט | קו ייצור", or "לקוח: אלפא" in one cell) gives a project detail;
- item rows are sorted into the 6 budget lines by their text (רכש מכאני, שעות הרכבה ...), with the numbers
  from the columns titled hours / price per hour / amount. Several rows of one line are added up.
Nothing is saved on upload: the user sees what was found, can correct it, and then saves it.
"""
import io
import re
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .auth import require
from .db import connect
from .fileimport import TOTAL_ROW, _cell, _norm, _read, parse_hours
from .importer import parse_amount, parse_date
from .projects import DATE_RX, _check_code

router = APIRouter(prefix="/api/calculator")
ADMIN = require("admin")

# project field -> labels (normalized) that stand before its value
FIELDS = {
    "name": ["שםפרויקט", "שםהפרויקט", "פרויקט", "תיאורפרויקט", "projectname", "project"],
    "code": ["מספרפרויקט", "מספרהפרויקט", "מספרויקט", "מסספרויקט", "קודפרויקט", "מקטפרויקט", "projectnumber",
             "projectno"],
    "customer": ["לקוח", "שםלקוח", "שםהלקוח", "customer", "client"],
    "manager": ["מנהלפרויקט", "מנהלתפרויקט", "מנהלהפרויקט", "מנהלתהפרויקט", "מנהלת", "projectmanager"],
    "revenue": ["מחירמכירה", "מחירללקוח", "הכנסה", "הכנסות", "מחירסופי", "מחירסופיללקוח", "הצעתמחיר", "מחירהצעה",
                "סהכמחירמכירה", "סהכהכנסה", "מחירמכירהכולל", "revenue", "sellingprice", "saleprice"],
    "start_date": ["תאריךהתחלה", "התחלה", "מועדהתחלה", "startdate"],
    "end_date": ["תאריךסיום", "סיום", "מועדסיום", "תאריךאספקה", "מועדאספקה", "enddate", "deliverydate"],
}
LABELS = {a: f for f, al in FIELDS.items() for a in al}
LINE_CODES = ["bom_eng", "bom_mech", "bom_elec", "hours_assembly", "hours_cabling", "hours_eng"]


def _label(v) -> Optional[str]:
    """The project field a cell names, if it is one of the labels (with or without a trailing ':')."""
    return LABELS.get(_norm(v)) if isinstance(v, str) else None


def _col_kind(v) -> Optional[str]:
    """Which number a column header names: hours, rate (price per hour) or amount (money)."""
    if not isinstance(v, str):
        return None
    n = _norm(v)
    if "לשעה" in n or "תעריף" in n or n in ("rate", "hourlyrate"):
        return "rate"
    if "שעות" in n or n in ("hours", "hrs"):
        return "hours"
    if any(w in n for w in ("סכום", "עלות", "תקציב", "מחיר", "סהכ", "amount", "cost", "total", "budget")) or "₪" in v:
        return "amount"
    return None


def classify(text: str, has_hours: bool) -> Optional[str]:
    """The budget line an item row belongs to, by its words."""
    t = text.replace('"', "").replace("׳", "").replace("'", "")
    work = has_hours or "שעות" in t or "עבודה" in t or "שע" in t.split()
    if "רכש" in t or not work:
        if "מכאני" in t or "מכני" in t:
            return "bom_mech"
        if "חשמל" in t:
            return "bom_elec"
        if "הנדס" in t:
            return "bom_eng"
        if "רכש" in t:
            return None
    if "הרכב" in t:
        return "hours_assembly"
    if "כביל" in t or "כבל" in t or "חיווט" in t:
        return "hours_cabling"
    if "הנדס" in t or "תכנון" in t or "פיתוח" in t:
        return "hours_eng"
    return None


def _num(fn, v) -> Optional[float]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return fn(v)
    except (ValueError, TypeError):
        return None


def parse(raw: list[list]) -> dict:
    project = {f: "" for f in FIELDS}
    project["revenue"] = None
    used: set[int] = set()  # rows that held project details
    # 1. project details: a label, then its value in the next non-empty cell of the row (or "label: value")
    for i, row in enumerate(raw):
        for j, v in enumerate(row):
            f, val = _label(v), None
            if f:
                val = next((x for x in row[j + 1:] if _cell(x)), None)
            elif isinstance(v, str) and ":" in v:
                left, right = v.split(":", 1)
                f, val = _label(left), right.strip() or None
            if not f or val is None or (project[f] not in ("", None)):
                continue
            if f == "revenue":
                val = _num(parse_amount, val)
            elif f in ("start_date", "end_date"):
                val = _num(parse_date, val)
            else:
                val = _cell(val)[:200]
            if val not in (None, ""):
                project[f] = val
                used.add(i)
    # 2. the item table: the first row with a column titled hours or amount
    cols, hr = {}, None
    for i, row in enumerate(raw):
        if i in used:
            continue
        kinds = {}
        for j, v in enumerate(row):
            k = _col_kind(v)
            if k and k not in kinds:
                kinds[k] = j
        titles = sum(1 for v in row if isinstance(v, str) and v.strip())
        if ("hours" in kinds or "amount" in kinds) and titles >= 2:  # a lone title line is not a header
            cols, hr = kinds, i
            break
    lines = {c: {"hours": 0.0, "cost": 0.0, "budget": 0.0, "rows": [], "rate_rows": 0} for c in LINE_CODES}
    unrecognized, warnings = [], []
    for i, row in enumerate(raw):
        if i in used or i == hr or (hr is not None and i < hr):
            continue
        texts = [_cell(v) for j, v in enumerate(row) if isinstance(v, str) and j not in cols.values() and _cell(v)]
        text = " ".join(t for t in texts if _num(parse_amount, t) is None)
        if not text or TOTAL_ROW.match(text):
            continue
        if cols:
            h = _num(parse_hours, row[cols["hours"]]) if "hours" in cols and cols["hours"] < len(row) else None
            a = _num(parse_amount, row[cols["amount"]]) if "amount" in cols and cols["amount"] < len(row) else None
            r = _num(parse_amount, row[cols["rate"]]) if "rate" in cols and cols["rate"] < len(row) else None
        else:  # no table header: the row's one number is hours if the text says so, else money
            nums = [x for v in row if (x := _num(parse_amount, v)) is not None]
            h = a = r = None
            if nums:
                if "שעות" in text:
                    h = nums[0]
                else:
                    a = nums[0]
        if not any(x for x in (h, a)):
            continue
        code = classify(text, bool(h))
        if not code:
            unrecognized.append({"row": i + 1, "text": text, "hours": h, "amount": a})
            continue
        ln = lines[code]
        ln["rows"].append(i + 1)
        if code.startswith("bom"):
            ln["budget"] += a or 0
        else:
            ln["hours"] += h or 0
            cost = a if a else (h or 0) * (r or 0)
            ln["cost"] += cost or 0
            if not h and a:
                warnings.append(f"שורה {i + 1} ({text}): יש סכום בלי שעות, ולכן לא נוספו ממנה שעות")
    out = []
    for c in LINE_CODES:
        ln = lines[c]
        item = {"code": c, "rows": ln["rows"]}
        if c.startswith("bom"):
            item["budget"] = round(ln["budget"], 2)
        else:
            item["hours"] = round(ln["hours"], 2)
            item["rate"] = round(ln["cost"] / ln["hours"], 2) if ln["hours"] and ln["cost"] else None
        out.append(item)
    return {"project": project, "lines": out, "unrecognized": unrecognized, "warnings": warnings}


@router.post("/preview")
async def preview(file: UploadFile = File(...), _: dict = Depends(ADMIN)):
    raw = _read(file.filename, await file.read())
    res = parse(raw)
    if not any(ln["rows"] for ln in res["lines"]):
        raise HTTPException(400, "לא נמצאו בקובץ שורות תקציב (רכש או שעות לפי מחלקה). "
                                 "אפשר להוריד את התבנית ולהעתיק אליה את הנתונים מהמחשבון")
    p = res["project"]
    with connect() as con:
        m = None
        if p["code"]:
            m = con.execute("SELECT id, name FROM projects WHERE code=?", (p["code"],)).fetchone()
        if not m and p["name"]:
            m = con.execute("SELECT id, name FROM projects WHERE name=?", (p["name"],)).fetchone()
    res["match"] = dict(m) if m else None
    res["filename"] = file.filename
    return res


class LineIn(BaseModel):
    budget: Optional[float] = Field(None, ge=0)
    hours: Optional[float] = Field(None, ge=0)
    rate: Optional[float] = Field(None, ge=0)


class ApplyIn(BaseModel):
    project_id: Optional[int] = None          # update this project; None = open a new one
    name: str = Field("", max_length=200)
    code: str = Field("", max_length=50)
    customer: str = Field("", max_length=200)
    manager: str = Field("", max_length=200)
    start_date: str = Field("", pattern=DATE_RX)
    end_date: str = Field("", pattern=DATE_RX)
    revenue: Optional[float] = Field(None, ge=0)
    lines: dict[str, LineIn]
    filename: str = ""


@router.post("/apply")
def apply(b: ApplyIn, user: dict = Depends(ADMIN)):
    details = {k: getattr(b, k).strip() for k in ("code", "customer", "manager", "start_date", "end_date")}
    with connect() as con:
        if b.project_id:
            if not con.execute("SELECT 1 FROM projects WHERE id=?", (b.project_id,)).fetchone():
                raise HTTPException(404, "הפרויקט לא נמצא")
            pid = b.project_id
            _check_code(con, details["code"], pid)
            for k, v in details.items():  # an empty value in the file keeps what the project already has
                if v:
                    con.execute(f"UPDATE projects SET {k}=? WHERE id=?", (v, pid))
            if b.revenue is not None:
                con.execute("UPDATE projects SET revenue=? WHERE id=?", (b.revenue, pid))
        else:
            name = b.name.strip()
            if not name:
                raise HTTPException(400, "חסר שם פרויקט")
            if con.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
                raise HTTPException(409, "פרויקט בשם הזה כבר קיים. אפשר לבחור לעדכן אותו")
            _check_code(con, details["code"])
            cur = con.execute("INSERT INTO projects(name, revenue, code, customer, manager, start_date, end_date)"
                              " VALUES (?,?,?,?,?,?,?)", (name, b.revenue or 0, *details.values()))
            pid = cur.lastrowid
        ids = {r["code"]: (r["id"], r["kind"]) for r in con.execute("SELECT id, code, kind FROM budget_lines")}
        total = 0.0
        for code, ln in b.lines.items():
            if code not in ids:
                raise HTTPException(400, f"שורת תקציב לא מוכרת: {code}")
            lid, kind = ids[code]
            con.execute("INSERT OR IGNORE INTO project_lines(project_id, line_id) VALUES (?, ?)", (pid, lid))
            if kind == "purchases":
                con.execute("UPDATE project_lines SET budget=? WHERE project_id=? AND line_id=?", (ln.budget or 0, pid, lid))
                total += ln.budget or 0
            else:
                con.execute("UPDATE project_lines SET hours=?, rate=? WHERE project_id=? AND line_id=?",
                            (ln.hours or 0, ln.rate, pid, lid))
                total += (ln.hours or 0) * (ln.rate or 0)
        con.execute("INSERT INTO file_imports(kind, project_id, source, filename, user_id, rows, skipped, total)"
                    " VALUES ('calculator', ?, 'excel', ?, ?, ?, 0, ?)",
                    (pid, b.filename[:200], user["id"], len(b.lines), total))
        name = con.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()[0]
    return {"project_id": pid, "project": name}


@router.get("/template")
def template(_: dict = Depends(ADMIN)):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "נתוני התחלה"
    ws.sheet_view.rightToLeft = True
    bold = Font(bold=True)
    ws.append(["נתוני התחלה לבקרה תקציבית (מהמחשבון)"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    for label in ("שם פרויקט", "מספר פרויקט", "לקוח", "מנהל/ת פרויקט", "מחיר מכירה", "תאריך התחלה", "תאריך סיום"):
        ws.append([label, None])
        ws.cell(ws.max_row, 1).font = bold
    ws.append([])
    ws.append(["סעיף", "שעות", "מחיר לשעה", "סכום"])
    head = ws.max_row
    for c in range(1, 5):
        ws.cell(head, c).font = bold
        ws.cell(head, c).fill = PatternFill("solid", fgColor="E6F5C8")
    for item in ("רכש הנדסה", "רכש מכאניקה", "רכש חשמל", "שעות הנדסה", "שעות ייצור הרכבות", "שעות ייצור כבילה"):
        ws.append([item])
    ws.append([])
    ws.append(["אפשר להוסיף שורות (למשל כמה סעיפי רכש מכאני). שורות של אותו סוג מחוברות יחד."])
    ws.column_dimensions["A"].width = 30
    for c in "BCD":
        ws.column_dimensions[c].width = 14
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": "attachment; filename=calculator-template.xlsx"})
