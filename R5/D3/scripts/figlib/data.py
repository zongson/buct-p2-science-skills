"""Data loading: CSV (encoding sniffing) or SQLite -> header, rows, provenance.

Every row keeps its 1-based source position (CSV data row after the header,
SQLite rowid) so the audit trail in result.json can be checked by hand.
"""
from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path

TEXT_ENCODINGS = ("utf-8-sig", "gb18030", "latin-1")
SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3")


class LoadError(RuntimeError):
    pass


def _quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def load_csv(path):
    """Return (header, rows, provenance). rows: lists of strings."""
    raw = Path(path).read_bytes()
    if raw.startswith(b"SQLite format 3\x00"):
        raise LoadError("%s looks like an SQLite database; rename it with a .db/.sqlite suffix" % path)
    if not raw.strip():
        raise LoadError("input file is empty: %s" % path)
    for enc in TEXT_ENCODINGS:
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover
        raise LoadError("cannot decode %s" % path)
    try:
        table = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise LoadError("CSV parse error in %s: %s" % (path, exc))
    if not table or not any(h.strip() for h in table[0]):
        raise LoadError("CSV has no header row: %s" % path)
    header = [h.strip() for h in table[0]]
    rows, locs = [], []
    for i, r in enumerate(table[1:], start=1):  # i = 1-based data row
        if not any(c.strip() for c in r):
            continue
        if len(r) > len(header):raise LoadError("CSV row wider than header: %s" % i)
        if len(r) < len(header):
            r = r + [""] * (len(header) - len(r))
        rows.append(r[: len(header)])
        locs.append(i)
    return header, rows, {"source": str(path), "format": "csv", "encoding": enc,
                          "rows": len(rows), "locs": locs}


def load_sqlite(path, table=None, where=None):
    """Return (header, rows, provenance) from the named or first user table.

    The database is opened with SQLite's read-only URI mode and query_only.
    A stable hidden rowid (rowid/_rowid_/oid, avoiding declared column names)
    is required so source locations and row order are deterministic.
    """
    p = Path(path)
    if not p.is_file():
        raise LoadError("input file not found: %s" % path)
    uri = p.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        cur = conn.cursor()
        tabs = [t[0] for t in cur.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY type DESC, name")]
        if not tabs:
            raise LoadError("no tables in %s" % path)
        if table is None:
            if len(tabs) != 1:
                raise LoadError("choose table: " + repr(tabs))
            table = tabs[0]
        elif table not in tabs:
            raise LoadError("table %r not found in %s; available: %s" % (table, path, tabs))
        kind = cur.execute(
            "SELECT type FROM sqlite_master WHERE name = ? COLLATE BINARY LIMIT 1",
            (table,)).fetchone()[0]
        if kind != "table":
            raise LoadError("view %r has no stable rowid; choose a table" % table)
        columns = [r[1] for r in conn.execute("PRAGMA table_info(" + _quote(table) + ")")]
        declared = {str(c).casefold() for c in columns}
        alias = next((a for a in ("rowid", "_rowid_", "oid") if a.casefold() not in declared), None)
        if alias is None:
            raise LoadError("table %r has no unused rowid alias; cannot keep stable source locations"
                            % table)
        sql = "SELECT %s, * FROM %s" % (_quote(alias), _quote(table))
        params = []
        if where:
            if not isinstance(where, dict):
                raise LoadError("where must map column names to equality values")
            if set(where) - set(columns):
                raise LoadError("unknown filter column")
            sql += " WHERE " + " AND ".join(_quote(k) + " IS ?" for k in where)
            params = list(where.values())
        sql += " ORDER BY " + _quote(alias)
        try:
            cur.execute(sql, params)
        except sqlite3.OperationalError as exc:
            raise LoadError("SQL query failed (%s): %s; a WITHOUT ROWID table is not supported"
                            % (exc, sql))
        header = [d[0] for d in cur.description][1:]  # drop rowid
        rows, locs = [], []
        for r in cur.fetchall():
            if r[0] is None:
                raise LoadError("stable rowid required")
            locs.append(int(r[0]))
            rows.append(["" if v is None else str(v) for v in r[1:]])
    finally:
        conn.close()
    return header, rows, {"source": str(path), "format": "sqlite", "table": table,
                          "where": where, "tables": tabs, "rows": len(rows), "locs": locs}


def load_table(path, table=None, where=None):
    p = Path(path)
    if not p.exists():
        raise LoadError("input file not found: %s" % path)
    if p.suffix.lower() in SQLITE_SUFFIXES:
        return load_sqlite(p, table=table, where=where)
    if where or table:raise LoadError("table and where require SQLite")
    return load_csv(p)