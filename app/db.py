"""SQLite storage layer."""
import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.environ.get(
    "BUDGET_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "budget.db"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,
    manager  TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS categories (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS budgets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    year           INTEGER NOT NULL,
    month          INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    department_id  INTEGER NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
    category_id    INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    amount         REAL NOT NULL DEFAULT 0,
    UNIQUE (year, month, department_id, category_id)
);
CREATE TABLE IF NOT EXISTS expenses (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    date           TEXT NOT NULL,              -- YYYY-MM-DD
    department_id  INTEGER NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
    category_id    INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    amount         REAL NOT NULL,
    vendor         TEXT DEFAULT '',
    description    TEXT DEFAULT '',
    reference      TEXT DEFAULT '',
    created_at     TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_exp_date ON expenses(date);
CREATE INDEX IF NOT EXISTS ix_exp_dept_cat ON expenses(department_id, category_id);
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name      TEXT NOT NULL DEFAULT '',
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('admin', 'finance', 'manager', 'viewer')),
    active         INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS user_departments (
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    department_id  INTEGER NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, department_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at  TEXT NOT NULL
);
-- Purchasing (רכש): projects contain kits; the purchase table is replaced on every import.
CREATE TABLE IF NOT EXISTS projects (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE,
    budget  REAL NOT NULL DEFAULT 0
);
-- Kits inside one BOM (= one purchase line of one project).
CREATE TABLE IF NOT EXISTS kits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    line_id     INTEGER REFERENCES budget_lines(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    budget      REAL NOT NULL DEFAULT 0,
    UNIQUE (project_id, line_id, name)
);
CREATE TABLE IF NOT EXISTS purchases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    line_id     INTEGER REFERENCES budget_lines(id) ON DELETE CASCADE,
    kit_id      INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    item        TEXT DEFAULT '',
    supplier    TEXT DEFAULT '',
    order_no    TEXT DEFAULT '',
    date        TEXT DEFAULT '',
    quantity    REAL,
    unit_price  REAL,
    amount      REAL NOT NULL,
    source_row  INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pur_kit ON purchases(kit_id);
CREATE TABLE IF NOT EXISTS purchase_imports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    filename     TEXT NOT NULL,
    imported_at  TEXT DEFAULT (datetime('now', 'localtime')),
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    rows         INTEGER NOT NULL,
    skipped      INTEGER NOT NULL DEFAULT 0,
    total        REAL NOT NULL
);
-- Labor hours per project (from Meckano reports now, Meckano API later). Replaced per project on import.
CREATE TABLE IF NOT EXISTS labor_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    employee    TEXT DEFAULT '',
    date        TEXT DEFAULT '',
    task        TEXT DEFAULT '',
    hours       REAL NOT NULL,
    source_row  INTEGER
);
CREATE INDEX IF NOT EXISTS ix_labor_project ON labor_entries(project_id);
-- Learned column mappings: per project and kind; project_id 0 = the default for that kind (e.g. the standard BOM).
CREATE TABLE IF NOT EXISTS import_templates (
    project_id  INTEGER NOT NULL DEFAULT 0,
    kind        TEXT NOT NULL CHECK (kind IN ('purchases', 'hours')),
    mapping     TEXT NOT NULL,           -- JSON: field -> header name in the file
    updated_at  TEXT DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (project_id, kind)
);
CREATE TABLE IF NOT EXISTS file_imports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    project_id   INTEGER REFERENCES projects(id) ON DELETE SET NULL,   -- NULL = multi-project file
    line_id      INTEGER,                                               -- purchases: which BOM (budget line)
    source      TEXT NOT NULL DEFAULT 'excel',                         -- 'excel' now, 'meckano_api' later
    filename     TEXT NOT NULL,
    imported_at  TEXT DEFAULT (datetime('now', 'localtime')),
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    rows         INTEGER NOT NULL,
    skipped      INTEGER NOT NULL DEFAULT 0,
    total        REAL NOT NULL
);
-- Weekly attendance (Meckano) files: one file for all projects, covering a date range.
-- Importing replaces every project's hours inside that range, so weeks add up and a re-import does not double count.
CREATE TABLE IF NOT EXISTS hours_imports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    filename     TEXT NOT NULL,
    source       TEXT NOT NULL DEFAULT 'excel',
    imported_at  TEXT DEFAULT (datetime('now', 'localtime')),
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    date_from    TEXT NOT NULL,
    date_to      TEXT NOT NULL,
    rows         INTEGER NOT NULL,
    hours        REAL NOT NULL,
    projects     INTEGER NOT NULL,
    not_imported TEXT NOT NULL DEFAULT '[]'   -- JSON: [{project, hours, rows}] names not found in the system
);
-- The fixed budget lines of every project. A purchases line is measured by its BOM file (money);
-- an hours line by the Meckano hours of its department's employees (hours x price per hour).
-- Each line belongs to a department; department profitability adds up its lines.
CREATE TABLE IF NOT EXISTS budget_lines (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    code           TEXT NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('purchases', 'hours')),
    department_id  INTEGER NOT NULL REFERENCES departments(id),
    rate           REAL,                       -- hours lines: default price per hour
    sort           INTEGER NOT NULL DEFAULT 0
);
-- A project's budget per line: money for a purchases line; hours x price per hour for an hours line.
CREATE TABLE IF NOT EXISTS project_lines (
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    line_id     INTEGER NOT NULL REFERENCES budget_lines(id) ON DELETE CASCADE,
    budget      REAL NOT NULL DEFAULT 0,       -- purchases lines
    hours       REAL NOT NULL DEFAULT 0,       -- hours lines: planned hours
    rate        REAL,                          -- hours lines: price per hour here (NULL = the line's default)
    PRIMARY KEY (project_id, line_id)
);
-- Employees as they appear in Meckano reports; each belongs to one department.
CREATE TABLE IF NOT EXISTS employees (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL UNIQUE,
    department_id  INTEGER REFERENCES departments(id) ON DELETE SET NULL,
    rate           REAL                       -- NULL = project rate / default rate
);
INSERT OR IGNORE INTO settings(key, value) VALUES ('warn_threshold', '90');
INSERT OR IGNORE INTO settings(key, value) VALUES ('over_threshold', '100');
INSERT OR IGNORE INTO settings(key, value) VALUES ('currency', '₪');
INSERT OR IGNORE INTO settings(key, value) VALUES ('overhead_pct', '12');
INSERT OR IGNORE INTO settings(key, value) VALUES ('default_labor_rate', '0');
"""


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with connect() as con:
        con.executescript(SCHEMA)
        # Migration: track who recorded each expense.
        cols = {r["name"] for r in con.execute("PRAGMA table_info(expenses)")}
        if "created_by" not in cols:
            con.execute("ALTER TABLE expenses ADD COLUMN created_by INTEGER REFERENCES users(id) ON DELETE SET NULL")
        # Migration: P&L fields per project (revenue, labor hours, hourly rate; NULL rate = default rate).
        pcols = {r["name"] for r in con.execute("PRAGMA table_info(projects)")}
        for col, ddl in (("revenue", "REAL NOT NULL DEFAULT 0"), ("labor_hours", "REAL NOT NULL DEFAULT 0"),
                         ("labor_rate", "REAL"), ("status", "TEXT NOT NULL DEFAULT 'active'"),
                         # Project details. code = the project number, also used to match the Meckano report.
                         ("code", "TEXT NOT NULL DEFAULT ''"), ("customer", "TEXT NOT NULL DEFAULT ''"),
                         ("manager", "TEXT NOT NULL DEFAULT ''"), ("start_date", "TEXT NOT NULL DEFAULT ''"),
                         ("end_date", "TEXT NOT NULL DEFAULT ''")):
            if col not in pcols:
                con.execute(f"ALTER TABLE projects ADD COLUMN {col} {ddl}")
        # Migration: only two roles remain. Finance -> admin, viewer -> department manager.
        con.execute("UPDATE users SET role='admin' WHERE role='finance'")
        con.execute("UPDATE users SET role='manager' WHERE role='viewer'")
        _seed_lines(con)
        _migrate_kits(con)
        for table in ("purchases", "file_imports"):
            if "line_id" not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
                con.execute(f"ALTER TABLE {table} ADD COLUMN line_id INTEGER")
        # BOM data from before the purchase lines existed is counted as mechanical purchasing.
        mech = con.execute("SELECT id FROM budget_lines WHERE code='bom_mech'").fetchone()[0]
        con.execute("UPDATE purchases SET line_id=? WHERE line_id IS NULL", (mech,))
        con.execute("UPDATE kits SET line_id=? WHERE line_id IS NULL", (mech,))
        con.execute("UPDATE file_imports SET line_id=? WHERE line_id IS NULL AND kind='purchases'", (mech,))
        # Employees seen in imported hours.
        con.execute("INSERT OR IGNORE INTO employees(name) SELECT DISTINCT employee FROM labor_entries WHERE employee <> ''")
        # Migration: carry the old global purchase mapping over as the default purchases template.
        old = con.execute("SELECT value FROM settings WHERE key='purchase_mapping'").fetchone()
        if old:
            con.execute("INSERT OR IGNORE INTO import_templates(project_id, kind, mapping) VALUES (0, 'purchases', ?)",
                        (old[0],))
            con.execute("DELETE FROM settings WHERE key='purchase_mapping'")
        con.execute("DELETE FROM sessions WHERE expires_at < datetime('now')")
        # Migration: sessions are now stored by token hash. Old rows hold raw tokens, so drop them
        # (everyone signs in once more).
        if not con.execute("SELECT 1 FROM settings WHERE key='session_tokens_hashed'").fetchone():
            con.execute("DELETE FROM sessions")
            con.execute("INSERT INTO settings(key, value) VALUES ('session_tokens_hashed', '1')")


# code, name, kind, department (created if missing)
BUDGET_LINES = [
    ("bom_eng", "רכש הנדסה", "purchases", "הנדסה"),
    ("bom_mech", "רכש מכאניקה", "purchases", "רכש"),
    ("bom_elec", "רכש חשמל", "purchases", "רכש"),
    ("hours_assembly", "שעות ייצור הרכבות", "hours", "ייצור הרכבות"),
    ("hours_cabling", "שעות ייצור כבילה", "hours", "ייצור כבילה"),
    ("hours_eng", "שעות הנדסה", "hours", "הנדסה"),
]


# Purchase lines without a BOM file: the actual cost is typed in by hand in the project page.
MANUAL_LINES = ("bom_eng",)


def _seed_lines(con) -> None:
    # Older databases: where a purchases line's actual comes from (BOM file / typed in), and the typed amount.
    if "source" not in {r["name"] for r in con.execute("PRAGMA table_info(budget_lines)")}:
        con.execute("ALTER TABLE budget_lines ADD COLUMN source TEXT NOT NULL DEFAULT 'bom'")
    if "actual" not in {r["name"] for r in con.execute("PRAGMA table_info(project_lines)")}:
        con.execute("ALTER TABLE project_lines ADD COLUMN actual REAL NOT NULL DEFAULT 0")
    for sort, (code, name, kind, dept) in enumerate(BUDGET_LINES, start=1):
        if con.execute("SELECT 1 FROM budget_lines WHERE code=?", (code,)).fetchone():
            continue
        did, _ = get_or_create(con, "departments", dept)
        con.execute("INSERT INTO budget_lines(code, name, kind, department_id, sort) VALUES (?,?,?,?,?)",
                    (code, name, kind, did, sort))
    con.execute(f"UPDATE budget_lines SET source = CASE WHEN code IN ({','.join('?' * len(MANUAL_LINES))})"
                " THEN 'manual' ELSE 'bom' END", MANUAL_LINES)


def _migrate_kits(con) -> None:
    """Older databases: kits were unique per project; now per project and BOM (purchase line)."""
    if "line_id" in {r["name"] for r in con.execute("PRAGMA table_info(kits)")}:
        return
    con.commit()
    con.execute("PRAGMA foreign_keys = OFF")
    con.executescript("""
        CREATE TABLE kits_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            line_id     INTEGER REFERENCES budget_lines(id) ON DELETE CASCADE,
            name        TEXT NOT NULL,
            budget      REAL NOT NULL DEFAULT 0,
            UNIQUE (project_id, line_id, name)
        );
        INSERT INTO kits_new(id, project_id, name, budget) SELECT id, project_id, name, budget FROM kits;
        DROP TABLE kits;
        ALTER TABLE kits_new RENAME TO kits;
    """)
    con.execute("PRAGMA foreign_keys = ON")


@contextmanager
def connect():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def get_settings(con) -> dict:
    s = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM settings")}
    return {
        "warn_threshold": float(s.get("warn_threshold", 90)),
        "over_threshold": float(s.get("over_threshold", 100)),
        "currency": s.get("currency", "₪"),
        "overhead_pct": float(s.get("overhead_pct", 12)),
        "default_labor_rate": float(s.get("default_labor_rate", 0)),
    }


def get_or_create(con, table: str, name: str) -> tuple[int, bool]:
    """Return (id, created) for a department/category by name."""
    assert table in ("departments", "categories")
    name = name.strip()
    r = con.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()
    if r:
        return r["id"], False
    cur = con.execute(f"INSERT INTO {table}(name) VALUES (?)", (name,))
    return cur.lastrowid, True
