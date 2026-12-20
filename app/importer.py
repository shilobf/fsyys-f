"""CSV / Excel import for expenses and budgets."""
import csv
import io
import re
from datetime import date, datetime

from .db import get_or_create


class FileFormatError(ValueError):
    """A problem with the uploaded file whose message is safe to show the user as-is."""


# Limits on what one uploaded sheet may expand to in memory.
MAX_ROWS, MAX_COLS = 100_000, 200
TOO_MANY_ROWS = f"בקובץ יותר מ-{MAX_ROWS:,} שורות. יש לפצל אותו"

# Accepted header names (English + Hebrew) -> canonical field
ALIASES = {
    "date": "date", "תאריך": "date",
    "department": "department", "dept": "department", "מחלקה": "department",
    "category": "category", "סעיף": "category", "קטגוריה": "category", "סעיף תקציבי": "category",
    "amount": "amount", "סכום": "amount", "סכום תקציב": "amount",
    "vendor": "vendor", "supplier": "vendor", "ספק": "vendor",
    "description": "description", "תיאור": "description", "פירוט": "description",
    "reference": "reference", "ref": "reference", "אסמכתא": "reference", "מספר חשבונית": "reference",
    "year": "year", "שנה": "year",
    "month": "month", "חודש": "month",
}


def _canon(h) -> str:
    h = str(h or "").strip().strip("﻿").lower()
    return ALIASES.get(h, h)


def _empty(r) -> bool:
    return r is None or all(v is None or str(v).strip() == "" for v in r)


def read_raw(filename: str, content: bytes, keep_empty: bool = False) -> list[list]:
    """Read the rows of a CSV or the active sheet of an XLSX, cells as-is.

    keep_empty=True keeps blank rows so list index + 1 == the row number the user sees in Excel.
    """
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        try:
            ws = wb.active or wb.worksheets[0]
            out: list[list] = []
            # max_col caps sheets that declare thousands of (empty) columns.
            for r in ws.iter_rows(min_row=1, max_col=MAX_COLS, values_only=True):
                if _empty(r) and not keep_empty:
                    continue
                if len(out) >= MAX_ROWS:
                    raise FileFormatError(TOO_MANY_ROWS)
                out.append(list(r or []))
        finally:
            wb.close()
        while out and _empty(out[-1]):
            out.pop()
        return out
    if name.endswith(".xls"):
        raise FileFormatError("קובץ xls ישן אינו נתמך. יש לשמור אותו באקסל בפורמט xlsx")

    for enc in ("utf-8-sig", "cp1255"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FileFormatError("לא ניתן לפענח את קידוד הקובץ (נתמך UTF-8 או Windows-1255)")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = []
    for r in csv.reader(io.StringIO(text), dialect):
        if keep_empty or not _empty(r):
            if len(rows) >= MAX_ROWS:
                raise FileFormatError(TOO_MANY_ROWS)
            rows.append(r[:MAX_COLS])
    while rows and _empty(rows[-1]):
        rows.pop()
    return rows


def read_table(filename: str, content: bytes) -> list[dict]:
    """Read CSV or XLSX into a list of dicts keyed by canonical field names."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        raw = read_raw(filename, content)
        if not raw:
            return []
        headers = [_canon(h) for h in raw[0]]
        return [{headers[i]: v for i, v in enumerate(r) if i < len(headers)} for r in raw[1:]]

    for enc in ("utf-8-sig", "cp1255"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FileFormatError("לא ניתן לפענח את קידוד הקובץ (נתמך UTF-8 או Windows-1255)")
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    headers = [_canon(h) for h in next(reader, [])]
    out = []
    for r in reader:
        if not any(c.strip() for c in r):
            continue
        out.append({headers[i]: v for i, v in enumerate(r) if i < len(headers)})
    return out


def parse_amount(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    s = re.sub(r"[₪$€\s]", "", s).replace(",", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if not s:
        raise ValueError("סכום חסר")
    val = float(s)
    return -val if neg else val


def parse_date(v) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"תאריך לא תקין: '{s}'")


def _req(row, key, label):
    v = row.get(key)
    if v is None or str(v).strip() == "":
        raise ValueError(f"חסר שדה '{label}'")
    return str(v).strip()


def import_expenses(con, records: list[dict], created_by: int | None = None) -> dict:
    inserted, errors, created = 0, [], {"departments": set(), "categories": set()}
    for i, row in enumerate(records, start=2):  # row 1 = header
        try:
            d = parse_date(row.get("date"))
            dept = _req(row, "department", "מחלקה")
            cat = _req(row, "category", "סעיף")
            amount = parse_amount(row.get("amount"))
            dept_id, c1 = get_or_create(con, "departments", dept)
            cat_id, c2 = get_or_create(con, "categories", cat)
            if c1:
                created["departments"].add(dept)
            if c2:
                created["categories"].add(cat)
            con.execute(
                "INSERT INTO expenses(date, department_id, category_id, amount, vendor, description, reference,"
                " created_by) VALUES (?,?,?,?,?,?,?,?)",
                (d, dept_id, cat_id, amount,
                 str(row.get("vendor") or "").strip(),
                 str(row.get("description") or "").strip(),
                 str(row.get("reference") or "").strip(),
                 created_by),
            )
            inserted += 1
        except (ValueError, TypeError) as e:
            errors.append({"row": i, "error": str(e)})
    return {
        "inserted": inserted,
        "errors": errors,
        "created_departments": sorted(created["departments"]),
        "created_categories": sorted(created["categories"]),
    }


def import_budgets(con, records: list[dict]) -> dict:
    """Rows: year, month (1-12 or empty = spread annual amount evenly), department, category, amount."""
    upserted, errors, created = 0, [], {"departments": set(), "categories": set()}
    for i, row in enumerate(records, start=2):
        try:
            year = int(float(_req(row, "year", "שנה")))
            dept = _req(row, "department", "מחלקה")
            cat = _req(row, "category", "סעיף")
            amount = parse_amount(row.get("amount"))
            m_raw = str(row.get("month") or "").strip()
            if m_raw:
                month = int(float(m_raw))
                if not 1 <= month <= 12:
                    raise ValueError(f"חודש לא תקין: {m_raw}")
                months = {month: amount}
            else:
                per = round(amount / 12, 2)
                months = {m: per for m in range(1, 13)}
                months[12] = round(amount - per * 11, 2)
            dept_id, c1 = get_or_create(con, "departments", dept)
            cat_id, c2 = get_or_create(con, "categories", cat)
            if c1:
                created["departments"].add(dept)
            if c2:
                created["categories"].add(cat)
            for m, a in months.items():
                con.execute(
                    "INSERT INTO budgets(year, month, department_id, category_id, amount) VALUES (?,?,?,?,?)"
                    " ON CONFLICT(year, month, department_id, category_id) DO UPDATE SET amount = excluded.amount",
                    (year, m, dept_id, cat_id, a),
                )
                upserted += 1
        except (ValueError, TypeError) as e:
            errors.append({"row": i, "error": str(e)})
    return {
        "upserted": upserted,
        "errors": errors,
        "created_departments": sorted(created["departments"]),
        "created_categories": sorted(created["categories"]),
    }


EXPENSE_TEMPLATE = (
    "תאריך,מחלקה,סעיף,סכום,ספק,תיאור,אסמכתא\n"
    "2026-01-15,שיווק,פרסום דיגיטלי,12500,Google,קמפיין ינואר,INV-1001\n"
)
BUDGET_TEMPLATE = (
    "שנה,חודש,מחלקה,סעיף,סכום\n"
    "2026,,שיווק,פרסום דיגיטלי,180000\n"
    "2026,1,שיווק,כנסים,25000\n"
)
