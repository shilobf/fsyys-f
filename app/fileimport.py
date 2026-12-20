"""Project file import with learned column mappings.

Every project's Excel can look different, so the column mapping is learned and stored
per project (import_templates). Project 0 holds the default per kind, e.g. the standard BOM layout.

Kinds:
  purchases - BOM / purchase lines  -> purchases (+ projects, kits)
  hours     - Meckano hour reports  -> labor_entries

BOM replacement is per project and BOM: importing a file for project X replaces only that BOM of X.
Hours come weekly in one attendance file for all projects (import_week): the file's date range is replaced.

The parse step produces normalised records and apply_purchases()/apply_hours() store them, so a future
Meckano API connector only needs to produce the same records and call apply_hours(..., source='meckano_api').
"""
import json
import logging
import os
import re
from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from .auth import require
from .db import connect
from .importer import FileFormatError, parse_amount, parse_date, read_raw

router = APIRouter(prefix="/api/files")
EDITORS = require("admin")
log = logging.getLogger("budget.import")
# Largest accepted upload. Set the same limit (or lower) on the reverse proxy.
MAX_UPLOAD_BYTES = int(os.environ.get("BUDGET_MAX_UPLOAD_MB", "10")) * 1024 * 1024

NO_KIT = "ללא ערכה"
TOTAL_ROW = re.compile(r'^\s*(סה"?כ|סהכ|סך הכל|total|grand total)\b', re.IGNORECASE)

KINDS = {
    "purchases": {
        "label": "רכש / BOM",
        "fields": {
            "project": "פרויקט", "kit": "ערכה", "amount": "סכום שורה", "quantity": "כמות",
            "unit_price": "מחיר יחידה", "item": "פריט / תיאור", "supplier": "ספק", "order_no": "מספר הזמנה",
            "date": "תאריך",
        },
        "aliases": {
            "project": ["פרויקט", "שםפרויקט", "מספרפרויקט", "מספרויקט", "קודפרויקט", "project", "projectname"],
            "kit": ["ערכה", "שםערכה", "מספרערכה", "מסערכה", "תתמכלול", "מכלול", "kit", "kitname", "assembly"],
            "amount": ["סכום", "סהכ", "סהכשורה", "סכוםשורה", "סכוםכולל", "עלות", "עלותכוללת", "סהכלתשלום",
                       "total", "amount", "linetotal", "extendedprice", "extcost"],
            "quantity": ["כמות", "qty", "quantity", "כמותנדרשת"],
            "unit_price": ["מחיר", "מחירליחידה", "מחיריחידה", "עלותליחידה", "unitprice", "price", "unitcost"],
            "item": ["פריט", "תיאור", "תיאורפריט", "שםפריט", "מקט", "item", "description", "partnumber", "pn"],
            "supplier": ["ספק", "שםספק", "יצרן", "supplier", "vendor", "manufacturer"],
            "order_no": ["הזמנה", "מספרהזמנה", "מסהזמנה", "הזמנתרכש", "po", "ponumber", "order"],
            "date": ["תאריך", "תאריךהזמנה", "date", "orderdate"],
        },
    },
    "hours": {
        "label": "שעות עבודה (מקאנו)",
        "fields": {"project": "פרויקט", "employee": "עובד", "date": "תאריך", "hours": "שעות", "task": "משימה"},
        "aliases": {
            "project": ["פרויקט", "שםפרויקט", "מספרפרויקט", "מספרויקט", "קודפרויקט", "project"],
            "employee": ["עובד", "שםעובד", "שםהעובד", "שםמלא", "employee", "employeename", "name", "שם"],
            "date": ["תאריך", "יום", "date"],
            "hours": ["שעות", "סהכשעות", "שעותעבודה", "סהכשעותעבודה", "סהכשעותבפועל", "שעותבפועל", "נוכחות",
                      "hours", "totalhours", "worked"],
            "task": ["משימה", "שםמשימה", "פעילות", "task", "activity"],
        },
    },
}


# ---------------------------------------------------------------- parsing helpers
def _norm(h) -> str:
    return re.sub(r"[\s\"'״׳.\-_:/()#]", "", str(h or "")).lower()


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, time):
        return v.strftime("%H:%M")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def parse_hours(v) -> float:
    """Hours as Meckano/Excel write them: 8.5, '8.5', '8:30', '08:30:00', Excel time or duration cells."""
    if isinstance(v, timedelta):
        return round(v.total_seconds() / 3600, 4)
    if isinstance(v, time):
        return round(v.hour + v.minute / 60 + v.second / 3600, 4)
    if isinstance(v, datetime) and v.year in (1899, 1900):  # Excel durations over 24h
        return round((v - datetime(1899, 12, 30)).total_seconds() / 3600, 4)
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if not s:
        raise ValueError("חסרות שעות")
    m = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        return round(int(m[1]) + int(m[2]) / 60 + int(m[3] or 0) / 3600, 4)
    try:
        return float(s.replace(",", "."))
    except ValueError:
        raise ValueError(f"שעות לא תקינות: '{s}'")


async def _upload_bytes(file: UploadFile) -> bytes:
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"הקובץ גדול מדי (עד {MAX_UPLOAD_BYTES // (1024 * 1024)}MB)")
    return content


def _read(file_name: str, content: bytes) -> list[list]:
    try:
        raw = read_raw(file_name, content, keep_empty=True)  # row index + 1 == Excel row number
    except FileFormatError as e:  # our own messages, written for the user
        raise HTTPException(400, str(e))
    except Exception:  # noqa: BLE001 - details go to the server log, not to the browser
        log.exception("Failed to read uploaded file %r", file_name)
        raise HTTPException(400, "לא ניתן לקרוא את הקובץ. ודא שזה קובץ xlsx או csv תקין")
    if not raw:
        raise HTTPException(400, "הקובץ ריק")
    return raw


def _kind(kind: str) -> dict:
    if kind not in KINDS:
        raise HTTPException(400, "סוג קובץ לא מוכר")
    return KINDS[kind]


def _templates(con, kind: str, project_id: Optional[int]) -> list[tuple[str, dict, str]]:
    """Learned mappings to try: this project's first, then every layout learned in other projects,
    most common first (so the standard BOM wins over a one-off layout). Items: (source, mapping, from_name)."""
    out = []
    if project_id:
        r = con.execute("SELECT mapping FROM import_templates WHERE project_id=? AND kind=?", (project_id, kind)).fetchone()
        if r:
            out.append(("project", json.loads(r[0]), ""))
    for r in con.execute("""
        SELECT t.mapping, COUNT(*) n, MAX(t.updated_at) last,
               GROUP_CONCAT(COALESCE(p.name, ''), '|') names
        FROM import_templates t LEFT JOIN projects p ON p.id = t.project_id
        WHERE t.kind=? AND t.project_id <> ?
        GROUP BY t.mapping ORDER BY n DESC, last DESC""", (kind, project_id or -1)):
        names = [n for n in (r["names"] or "").split("|") if n]
        out.append(("default", json.loads(r["mapping"]), names[0] if names else ""))
    return out


def _find_header_row(raw: list[list], kind: str, templates: list[tuple[str, dict, str]]) -> int:
    """Reports often have titles above the table: pick the row (of the first 30) that best matches known headers."""
    known = {n for names in KINDS[kind]["aliases"].values() for n in names}
    for _, t, _ in templates:
        known |= {_norm(h) for h in t.values()}
    best, best_score = 0, 0
    for i, r in enumerate(raw[:30]):
        score = sum(1 for c in r if _norm(c) in known)
        if score > best_score:
            best, best_score = i, score
    return best


def _suggest(kind: str, headers: list[str], templates: list[tuple[str, dict, str]]) -> tuple[dict, str, str]:
    """Returns (mapping, source, learned-from project name). source: project | default | auto."""
    fields = KINDS[kind]["fields"]
    norm = [_norm(h) for h in headers]
    for src, t, from_name in templates:  # a learned layout applies when all of its columns exist in this file
        if t and all(_norm(h) in norm for h in t.values()):
            m = {f: None for f in fields}
            for f, h in t.items():
                if f in m:
                    m[f] = norm.index(_norm(h))
            return m, src, from_name
    m, taken = {f: None for f in fields}, set()
    for i, n in enumerate(norm):
        for f, names in KINDS[kind]["aliases"].items():
            if n in names and m[f] is None and i not in taken:
                m[f] = i
                taken.add(i)
                break
    return m, "auto", ""


def _project_id(con, project_id: Optional[int], new_project: str) -> Optional[int]:
    if new_project.strip():
        name = new_project.strip()
        con.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (name,))
        return con.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()[0]
    if project_id:
        if not con.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise HTTPException(404, "פרויקט לא נמצא")
        return project_id
    return None


def _project_by_name(con, cache: dict, name: str) -> int:
    if name not in cache:
        con.execute("INSERT OR IGNORE INTO projects(name) VALUES (?)", (name,))
        cache[name] = con.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()[0]
    return cache[name]


# ---------------------------------------------------------------- record extraction
def extract(kind: str, raw: list[list], hr: int, m: dict) -> tuple[list[dict], list[dict], int]:
    """Turn sheet rows into normalised records using the column mapping. Returns (records, errors, skipped)."""
    def get(r, f):
        i = m.get(f)
        return r[i] if i is not None and i < len(r) else None

    records, errors, skipped = [], [], 0
    for idx, r in enumerate(raw[hr + 1:], start=hr + 2):
        if not any(_cell(c) for c in r):
            continue
        first = next((_cell(c) for c in r if _cell(c)), "")
        if any(TOTAL_ROW.match(x) for x in (first, _cell(get(r, "project")), _cell(get(r, "kit")),
                                             _cell(get(r, "employee")))):
            skipped += 1  # the file's own subtotal/total rows - never double count
            continue
        try:
            rec = {"row": idx, "project": _cell(get(r, "project"))}
            dv = get(r, "date")
            try:
                rec["date"] = parse_date(dv) if _cell(dv) else ""
            except ValueError:
                rec["date"] = _cell(dv)
            if kind == "purchases":
                qty = parse_amount(get(r, "quantity")) if _cell(get(r, "quantity")) else None
                price = parse_amount(get(r, "unit_price")) if _cell(get(r, "unit_price")) else None
                if m.get("amount") is not None and _cell(get(r, "amount")):
                    amount = parse_amount(get(r, "amount"))
                elif qty is not None and price is not None:
                    amount = round(qty * price, 2)
                elif not any(_cell(get(r, f)) for f in ("item", "kit", "quantity")):
                    skipped += 1  # a section title line inside a BOM
                    continue
                else:
                    raise ValueError("חסר סכום (או כמות ומחיר יחידה)")
                rec.update(kit=_cell(get(r, "kit")) or NO_KIT, amount=amount, quantity=qty, unit_price=price,
                           item=_cell(get(r, "item")), supplier=_cell(get(r, "supplier")),
                           order_no=_cell(get(r, "order_no")))
            else:
                hv = get(r, "hours")
                if not _cell(hv) and not _cell(get(r, "employee")):
                    skipped += 1
                    continue
                rec.update(hours=parse_hours(hv), employee=_cell(get(r, "employee")), task=_cell(get(r, "task")))
            records.append(rec)
        except (ValueError, TypeError) as e:
            errors.append({"row": idx, "error": str(e)})
    return records, errors, skipped


# ---------------------------------------------------------------- storing (shared with future API sources)
def _scope(con, records: list[dict], project_id: Optional[int]) -> tuple[list[dict], set[int], int]:
    """Attach project ids. Returns (records, replaced project ids, rows without project)."""
    cache: dict[str, int] = {}
    out, missing = [], 0
    for rec in records:
        if project_id:
            rec["project_id"] = project_id
        elif rec["project"]:
            rec["project_id"] = _project_by_name(con, cache, rec["project"])
        else:
            missing += 1
            continue
        out.append(rec)
    ids = {project_id} if project_id else {r["project_id"] for r in out}
    return out, ids, missing


def apply_purchases(con, records: list[dict], project_ids: set[int], line_id: int) -> int:
    """Replace one BOM (purchase line) of each project in project_ids. Other BOMs of the project stay."""
    ph = ",".join("?" * len(project_ids))
    args = [line_id, *project_ids]
    con.execute(f"DELETE FROM purchases WHERE line_id=? AND project_id IN ({ph})", args)
    kits: dict[tuple, int] = {}
    for p in records:
        key = (p["project_id"], line_id, p["kit"])
        if key not in kits:
            con.execute("INSERT OR IGNORE INTO kits(project_id, line_id, name) VALUES (?,?,?)", key)
            kits[key] = con.execute("SELECT id FROM kits WHERE project_id=? AND line_id=? AND name=?", key).fetchone()[0]
        con.execute(
            "INSERT INTO purchases(project_id, line_id, kit_id, item, supplier, order_no, date, quantity, unit_price,"
            " amount, source_row) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (p["project_id"], line_id, kits[key], p["item"], p["supplier"], p["order_no"], p["date"], p["quantity"],
             p["unit_price"], p["amount"], p["row"]))
    # Kits that disappeared from this BOM and have no budget.
    con.execute(f"DELETE FROM kits WHERE line_id=? AND project_id IN ({ph}) AND budget=0"
                f" AND id NOT IN (SELECT kit_id FROM purchases)", args)
    return len(kits)


def apply_hours(con, records: list[dict], project_ids: set[int], _line_id: Optional[int] = None) -> int:
    ph = ",".join("?" * len(project_ids))
    con.execute(f"DELETE FROM labor_entries WHERE project_id IN ({ph})", list(project_ids))
    con.executemany(
        "INSERT INTO labor_entries(project_id, employee, date, task, hours, source_row) VALUES (?,?,?,?,?,?)",
        [(r["project_id"], r["employee"], r["date"], r["task"], r["hours"], r["row"]) for r in records])
    # New employees are registered without a department; the admin assigns them once in "עובדים".
    con.executemany("INSERT OR IGNORE INTO employees(name) VALUES (?)",
                    [(e,) for e in {r["employee"] for r in records if r["employee"]}])
    return len({r["employee"] for r in records if r["employee"]})


ISO_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")
NO_PROJECT = "(שורות בלי שם פרויקט)"


def _key(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def import_week(con, records: list[dict], errors: list[dict], skipped: int, m: dict, filename: str,
                user_id: Optional[int], source: str = "excel") -> dict:
    """Weekly attendance file for all projects together.

    Everything inside the file's date range is replaced (all projects), so each week adds to the totals
    and importing the same week again does not count it twice. Projects are matched by name; rows of
    names that are not projects in the system are not imported and are reported back.
    """
    if m.get("project") is None:
        raise HTTPException(400, "בקובץ השבועי צריך לסמן את עמודת הפרויקט")
    if m.get("date") is None:
        raise HTTPException(400, "צריך לסמן את עמודת התאריך, כדי לדעת איזה שבוע נקלט")
    dated = []
    for r in records:
        if ISO_DATE.match(r["date"] or ""):
            dated.append(r)
        else:
            errors.append({"row": r["row"], "error": "חסר תאריך או שהתאריך לא תקין"})
    if not dated:
        raise HTTPException(400, "לא נמצאו שורות עם תאריך תקין. הנתונים הקודמים לא שונו")
    # A project is recognised by its name or by its project number (code), e.g. "2024-17" in the Meckano report.
    projects: dict[str, tuple] = {}
    for r in con.execute("SELECT id, name, code FROM projects"):
        projects[_key(r["name"])] = (r["id"], r["name"])
        if r["code"]:
            projects.setdefault(_key(r["code"]), (r["id"], r["name"]))
    matched, unknown = [], {}
    for r in dated:
        hit = projects.get(_key(r["project"]))
        if hit:
            r["project_id"] = hit[0]
            matched.append(r)
        else:
            u = unknown.setdefault(r["project"] or NO_PROJECT, {"project": r["project"] or NO_PROJECT, "hours": 0.0, "rows": 0})
            u["hours"] += r["hours"]
            u["rows"] += 1
    date_from, date_to = min(r["date"] for r in dated), max(r["date"] for r in dated)
    con.execute("DELETE FROM labor_entries WHERE date BETWEEN ? AND ?", (date_from, date_to))
    con.executemany(
        "INSERT INTO labor_entries(project_id, employee, date, task, hours, source_row) VALUES (?,?,?,?,?,?)",
        [(r["project_id"], r["employee"], r["date"], r["task"], r["hours"], r["row"]) for r in matched])
    con.executemany("INSERT OR IGNORE INTO employees(name) VALUES (?)",
                    [(e,) for e in {r["employee"] for r in matched if r["employee"]}])
    not_imported = sorted(({**u, "hours": round(u["hours"], 2)} for u in unknown.values()), key=lambda u: -u["hours"])
    pids = {r["project_id"] for r in matched}
    total = round(sum(r["hours"] for r in matched), 2)
    con.execute("INSERT INTO hours_imports(filename, source, user_id, date_from, date_to, rows, hours, projects,"
                " not_imported) VALUES (?,?,?,?,?,?,?,?,?)",
                (filename, source, user_id, date_from, date_to, len(matched), total, len(pids),
                 json.dumps(not_imported, ensure_ascii=False)))
    names = sorted({name for pid_, name in projects.values() if pid_ in pids})
    return {"kind": "hours", "weekly": True, "imported": len(matched), "total": total, "skipped": skipped,
            "errors": errors, "projects": names, "detail": len({r["employee"] for r in matched if r["employee"]}),
            "date_from": date_from, "date_to": date_to, "not_imported": not_imported}


def _learn(con, project_id: int, kind: str, headers: list, m: dict):
    learned = json.dumps({f: _cell(headers[i]) for f, i in m.items() if i is not None and i < len(headers)},
                         ensure_ascii=False, sort_keys=True)
    con.execute("INSERT INTO import_templates(project_id, kind, mapping) VALUES (?,?,?)"
                " ON CONFLICT(project_id, kind) DO UPDATE SET mapping=excluded.mapping,"
                " updated_at=datetime('now','localtime')", (project_id, kind, learned))


# ---------------------------------------------------------------- endpoints
@router.get("/hours-imports")
def hours_imports(_: dict = Depends(EDITORS)):
    """The weekly attendance files imported so far, newest first."""
    with connect() as con:
        rows = [dict(r) for r in con.execute("""
            SELECT h.*, COALESCE(NULLIF(u.full_name, ''), u.username) user_name FROM hours_imports h
            LEFT JOIN users u ON u.id = h.user_id ORDER BY h.id DESC LIMIT 30""")]
    for r in rows:
        r["not_imported"] = json.loads(r["not_imported"] or "[]")
    return rows


@router.delete("/hours-imports/{iid}")
def delete_hours_import(iid: int, _: dict = Depends(EDITORS)):
    """Undo a weekly import: remove all hours inside its date range."""
    with connect() as con:
        r = con.execute("SELECT date_from, date_to FROM hours_imports WHERE id=?", (iid,)).fetchone()
        if not r:
            raise HTTPException(404, "הקליטה לא נמצאה")
        con.execute("DELETE FROM labor_entries WHERE date BETWEEN ? AND ?", (r["date_from"], r["date_to"]))
        con.execute("DELETE FROM hours_imports WHERE id=?", (iid,))
    return {"ok": True}


@router.get("/kinds")
def kinds(_: dict = Depends(EDITORS)):
    with connect() as con:
        learned = {(r[0], r[1]) for r in con.execute("SELECT project_id, kind FROM import_templates")}
    return {"kinds": {k: {"label": v["label"], "fields": v["fields"]} for k, v in KINDS.items()},
            "learned": [{"project_id": p, "kind": k} for p, k in learned]}


@router.post("/preview")
async def preview(kind: str = Form(...), project_id: Optional[int] = Form(None), file: UploadFile = File(...),
                  _: dict = Depends(EDITORS)):
    _kind(kind)
    raw = _read(file.filename, await _upload_bytes(file))
    with connect() as con:
        templates = _templates(con, kind, project_id or None)
    hr = _find_header_row(raw, kind, templates)
    width = max(len(r) for r in raw)
    headers = [_cell(raw[hr][i]) if i < len(raw[hr]) and _cell(raw[hr][i]) else f"עמודה {i + 1}" for i in range(width)]
    data = [r for r in raw[hr + 1:] if any(_cell(c) for c in r)]
    mapping, source, from_name = _suggest(kind, headers, templates)
    return {"kind": kind, "header_row": hr, "headers": headers, "data_rows": len(data),
            "sample": [[_cell(c) for c in r] for r in data[:6]],
            "mapping": mapping, "mapping_source": source, "learned_from": from_name, "fields": KINDS[kind]["fields"]}


@router.post("/import")
async def import_file(kind: str = Form(...), mapping: str = Form(...), project_id: Optional[int] = Form(None),
                      new_project: str = Form(""), line_id: Optional[int] = Form(None), file: UploadFile = File(...),
                      user: dict = Depends(EDITORS)):
    spec = _kind(kind)
    if kind == "purchases":
        with connect() as con:
            if not line_id or not con.execute(
                    "SELECT 1 FROM budget_lines WHERE id=? AND kind='purchases' AND source='bom'", (line_id,)).fetchone():
                raise HTTPException(400, "יש לבחור איזה BOM זה: מכאני או חשמלי")
    else:
        line_id = None
    try:
        m = json.loads(mapping)
        hr = int(m.pop("header_row", 0))
        m = {f: (int(m[f]) if m.get(f) not in (None, "") else None) for f in spec["fields"]}
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "הגדרת עמודות לא תקינה")
    if kind == "purchases" and m["amount"] is None and (m["quantity"] is None or m["unit_price"] is None):
        raise HTTPException(400, "יש לבחור עמודת סכום, או עמודת כמות וגם עמודת מחיר יחידה")
    if kind == "hours" and m["hours"] is None:
        raise HTTPException(400, "יש לבחור את עמודת השעות")

    raw = _read(file.filename, await _upload_bytes(file))
    headers = raw[hr] if hr < len(raw) else []
    records, errors, skipped = extract(kind, raw, hr, m)

    with connect() as con:
        pid = _project_id(con, project_id, new_project)
        if kind == "hours" and pid is None:
            result = import_week(con, records, errors, skipped, m, file.filename, user["id"])
            _learn(con, 0, kind, headers, m)
            return result
        if pid is None and m["project"] is None:
            raise HTTPException(400, "יש לבחור לאיזה פרויקט שייך הקובץ, או לסמן את עמודת הפרויקט בקובץ")
        records, project_ids, missing = _scope(con, records, pid)
        if not records:
            raise HTTPException(400, "לא נמצאו שורות תקינות בקובץ. הנתונים הקודמים לא שונו")
        detail = (apply_purchases if kind == "purchases" else apply_hours)(con, records, project_ids, line_id)
        total = sum(r["amount" if kind == "purchases" else "hours"] for r in records)
        for log_pid in sorted(project_ids):  # one log row per project, so each knows its latest file
            con.execute("INSERT INTO file_imports(kind, project_id, line_id, source, filename, user_id, rows, skipped,"
                        " total) VALUES (?,?,?,?,?,?,?,?,?)",
                        (kind, log_pid, line_id, "excel", file.filename, user["id"],
                         sum(1 for r in records if r["project_id"] == log_pid), skipped + missing,
                         sum(r["amount" if kind == "purchases" else "hours"] for r in records
                             if r["project_id"] == log_pid)))
        # Learn: remember this layout for the project (multi-project files are stored under project 0).
        _learn(con, pid or 0, kind, headers, m)
        names = [r[0] for r in con.execute(
            f"SELECT name FROM projects WHERE id IN ({','.join('?' * len(project_ids))}) ORDER BY name",
            list(project_ids))]
    return {"kind": kind, "imported": len(records), "skipped": skipped + missing, "errors": errors, "total": total,
            "projects": names, "detail": detail}
