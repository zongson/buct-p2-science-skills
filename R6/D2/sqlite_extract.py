#!/usr/bin/env python3
"""Truly read-only SQLite extraction to CSV with a full audit."""
import sys

sys.dont_write_bytecode = True

import argparse
import base64
import csv
import re
import sqlite3
from pathlib import Path

from d2_common import (VERSION, SkillFailure, copy_self, load_case,
                       open_sqlite_ro, parse_contract, quote_ident, sha256_file,
                       where_clauses,
                       unit_phrase, write_failed_result, write_json, write_text, ensure_parent)

DEFAULT_CONTRACT = {"analysis": "extraction.json", "data": "data.csv",
                    "report": "report.md", "script": "sqlite_extract.py"}

def validate_identifier(name, what="identifier"):
    """Safety screen only: empty names, NUL bytes and control/newline characters.

    Legal non-ASCII (e.g. Chinese) identifiers are allowed; real safety comes
    from schema-existence checks, quote_ident escaping and the read-only
    connection (mode=ro, query_only, authorizer)."""
    text = str(name)
    if not text.strip():
        raise SkillFailure("unsafe %s: empty" % what)
    if "\x00" in text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise SkillFailure("unsafe %s: contains NUL/control characters: %r" % (what, name))
    return name

def parse_json_object(raw, what):
    import json
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise SkillFailure("%s must be valid JSON: %s" % (what, exc))
    if not isinstance(obj, dict):
        raise SkillFailure("%s must be a JSON object" % what)
    return obj

def scalar_param(value, what):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)) or value is None:
        return value
    raise SkillFailure("%s must be a scalar (string/number/null/bool)" % what)

def connect_readonly(db_path):
    """Open a SQLite file read-only (mode=ro + PRAGMA query_only=ON)."""
    p = Path(db_path)
    if not p.is_file():
        raise SkillFailure("input file not found: %s" % db_path)
    if p.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
        raise SkillFailure("not a SQLite file: %s" % db_path)
    return open_sqlite_ro(p)

def introspect_schema(conn):
    out = {}
    for name, kind, sql in conn.execute(
            "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % quote_ident(name))]
        out[name] = {"type": kind, "columns": cols, "sql": sql}
    return out

def strip_leading_sql_comments(sql):
    return re.sub(r"^\s*(--[^\n]*\n|\s)+", "", sql, flags=re.MULTILINE).strip()

def validate_select_sql(sql):
    stripped = strip_leading_sql_comments(sql)
    if not stripped:
        raise SkillFailure("--sql is empty")
    body = stripped.lower()
    first = stripped.split(None, 1)[0].lower()
    if first not in ("select", "with"):
        raise SkillFailure("--sql must start with SELECT or WITH")
    if stripped.count(";") > 1:
        raise SkillFailure("--sql must be a single statement")
    bad = next((w for w in ("insert", "update", "delete", "drop", "create", "alter", "attach",
                            "detach", "pragma", "vacuum", "reindex", "load_extension")
                if re.search(r"\b%s\b" % w, body)), None)
    if bad:
        raise SkillFailure("--sql must be a single read-only SELECT/WITH statement (found %r)" % bad)
    return stripped

def parse_order_by(raw, schema_entry):
    if not raw:
        return None
    parts = raw.split(":")
    col = parts[0].strip()
    direction = parts[1].strip().lower() if len(parts) > 1 else "asc"
    if direction not in ("asc", "desc"):
        raise SkillFailure("--order-by direction must be asc or desc: %r" % raw)
    if col not in schema_entry["columns"]:
        raise SkillFailure("--order-by column %r not in table columns %r"
                           % (col, schema_entry["columns"]))
    return col, direction

def build_table_query(table, columns, where, order_by, limit, schema_entry):
    validate_identifier(table, "table name")
    cols = schema_entry["columns"]
    if columns:
        selected = [c.strip() for c in columns.split(",") if c.strip()]
        for c in selected:
            if c not in cols:
                raise SkillFailure("--columns entry %r not in table columns %r" % (c, cols))
    else:
        selected = cols
    clauses, params = [], []
    if where:
        where = {k: ([scalar_param(x, "where list item") for x in v] if isinstance(v, list)
                      else scalar_param(v, "where value")) for k, v in where.items()}
        clauses, params = where_clauses(where, cols)
    sql = "SELECT " + ", ".join(quote_ident(c) for c in selected) + " FROM " + quote_ident(table)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    order = parse_order_by(order_by, schema_entry)
    if order:
        sql += " ORDER BY %s %s" % (quote_ident(order[0]), order[1].upper())
    if limit is not None:
        if limit <= 0:
            raise SkillFailure("--limit must be a positive integer")
        sql += " LIMIT %d" % int(limit)
    return sql, params, selected

def dedupe_header(names):
    seen, out = {}, []
    for n in names:
        n = str(n).strip() or "column"
        if n in seen:
            seen[n] += 1
            out.append("%s_%d" % (n, seen[n]))
        else:
            seen[n] = 0
            out.append(n)
    return out

def sidecar_state(db_path):
    out = {}
    for suffix in ("-wal", "-shm", "-journal"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            out[p.name] = {"size": p.stat().st_size, "sha256": sha256_file(p)}
    return out

def format_cell(v, stats):
    if v is None:
        stats["null"] += 1
        return ""
    if isinstance(v, (bytes, bytearray, memoryview)):
        stats["blob"] += 1
        return base64.b64encode(bytes(v)).decode("ascii")
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        stats["non_finite"] += 1
        return str(v)
    return str(v)

def json_dumps(obj):
    import json
    return json.dumps(obj, ensure_ascii=False)

def build_report(case_id, status, meta, row_stats, executed_sql, warnings, limitations,
                 selection_text, db_unchanged):
    lines = ["# SQLite read-only extraction report", "",
             "- case_id: %s" % case_id, "- status: %s" % status,
             "- database: %s (SHA-256 %s)" % (meta.get("file"), meta.get("sha256")),
             "- read-only verified: %s (mode=ro, PRAGMA query_only=ON, authorizer active, "
             "SHA-256 unchanged before/after)" % ("yes" if db_unchanged else "no"),
             "- rows extracted: %d; columns: %d" % (row_stats.get("rows", 0), row_stats.get("columns", 0)),
             "- NULL cells: %d; BLOB cells: %d (base64); non-finite cells: %d"
             % (row_stats.get("null", 0), row_stats.get("blob", 0), row_stats.get("non_finite", 0)),
             "- executed SQL: %s" % executed_sql,
             "- selection: %s" % selection_text,
            "- measurement unit: %s (SQLite carries no unit metadata; supply it on the "
              "analysis side via --expected-unit or case.json)" % unit_phrase("")]
    if row_stats.get("rows", 0) == 0:
        # the empty result is stated on the very first line of the report
        lines = (["> WARNING: query returned 0 rows; no data available for downstream "
                  "analysis", ""] + lines)
    if warnings:
        lines += ["", "## Warnings", ""] + ["- %s" % w for w in warnings] + [""]
    if limitations:
        lines += ["## Limitations", ""] + ["- %s" % l for l in limitations] + [""]
    lines += ["- Without --order-by the table row order is not guaranteed.", ""]
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only SQLite extraction to CSV")
    ap.add_argument("--input", required=True)
    ap.add_argument("--case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--table")
    ap.add_argument("--columns", help="comma-separated column selection")
    ap.add_argument("--where", help="JSON object filter")
    ap.add_argument("--order-by", help="col[:asc|desc]")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--max-rows", type=int, default=100000)
    ap.add_argument("--sql", help="single SELECT/WITH statement")
    ap.add_argument("--sql-params", help="JSON object of named scalar parameters")
    ap.add_argument("--task")
    ap.add_argument("--expected-unit")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id, paths, warnings, limitations = None, dict(DEFAULT_CONTRACT), [], []
    conn = None
    try:
        case, _ = load_case(args.case)
        case_id = case.get("case_id")
        paths, contract_warnings, _ = parse_contract(case, DEFAULT_CONTRACT)
        warnings.extend(contract_warnings)
        db_path = Path(args.input)
        if not db_path.is_file():
            raise SkillFailure("input file not found: %s" % args.input)
        sha_before = sha256_file(db_path)
        size_before = db_path.stat().st_size
        conn = connect_readonly(db_path)
        schema = introspect_schema(conn)
        if not schema:
            raise SkillFailure("SQLite database has no tables or views: %s" % args.input)
        if args.sql:
            executed_sql = validate_select_sql(args.sql)
            params = {}
            if args.sql_params:
                obj = parse_json_object(args.sql_params, "--sql-params")
                params = {k: scalar_param(v, "sql parameter") for k, v in obj.items()}
            selection = {"mode": "custom SQL", "sql": executed_sql, "params": params or None}
        else:
            table = args.table
            if table is None:
                tables = [n for n, e in schema.items() if e["type"] == "table"] or list(schema)
                if len(tables) != 1:
                    raise SkillFailure("database has tables/views %r; pass --table" % (sorted(schema),))
                table = tables[0]
            if table not in schema:
                raise SkillFailure("table %r not found; available: %r" % (table, sorted(schema)))
            where = parse_json_object(args.where, "--where") if args.where else None
            executed_sql, params, selected = build_table_query(
                table, args.columns, where, args.order_by, args.limit, schema[table])
            selection = {"mode": "table", "table": table, "columns": selected,
                         "where": where, "order_by": args.order_by or None,
                         "limit": args.limit}
        if args.max_rows <= 0:
            raise SkillFailure("--max-rows must be positive")
        try:
            from d2_common import install_sqlite_authorizer
            install_sqlite_authorizer(conn)
            cur = conn.execute(executed_sql, params or ())
            header_raw = [d[0] for d in cur.description]
            rows_raw = cur.fetchall()
        except sqlite3.DatabaseError as exc:
            raise SkillFailure("SQLite read-only query failed: %s" % exc)
        if len(rows_raw) > args.max_rows:
            raise SkillFailure("result has %d rows > --max-rows %d; narrow the query" % (
                len(rows_raw), args.max_rows))
        header = dedupe_header(header_raw)
        stats = {"rows": len(rows_raw), "columns": len(header), "null": 0, "blob": 0,
                 "non_finite": 0}
        rows = [[format_cell(v, stats) for v in tuple(row)] for row in rows_raw]
        conn.close()
        conn = None
        sha_after = sha256_file(db_path)
        unchanged = (sha_after == sha_before and db_path.stat().st_size == size_before)
        if not unchanged:
            raise SkillFailure("SQLite database changed during read-only read")
        meta = {"file": db_path.name, "format": "sqlite", "sha256": sha_before,
                "sha256_after": sha_after, "size": size_before,
                "sidecars": sidecar_state(db_path)}
        if stats["rows"] == 0:
            status = "partial"
            empty_warning = ("query returned 0 rows; no data available for downstream "
                             "analysis")
            if empty_warning not in warnings:
                warnings.append(empty_warning)
            if empty_warning not in limitations:
                limitations.append(empty_warning)
        else:
            status = "ok"
        write_json(out_dir / paths["analysis"], {
            "case_id": case_id, "status": status, "schema": schema, "selection": selection,
            "executed_sql": executed_sql, "row_stats": stats, "read_only_audit": {
                "mode": "ro", "query_only": True,
                "authorizer": "SELECT/READ/FUNCTION/RECURSIVE only; writes/DDL/load_extension denied",
                "sha256_before": sha_before, "sha256_after": sha_after,
                "database_unchanged": unchanged},
            "input": meta, "warnings": warnings, "limitations": limitations})
        csv_path = out_dir / paths["data"]
        ensure_parent(csv_path)
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            for r in rows:
                w.writerow(r)
        write_text(out_dir / paths["report"], build_report(
            case_id, status, meta, stats, executed_sql, warnings, limitations,
            json_dumps(selection), unchanged))
        copy_self(out_dir / paths["script"], __file__)
        write_json(out_dir / "result.json", {
            "case_id": case_id, "status": status, "script_version": VERSION,
            "analysis": paths["analysis"], "data": paths["data"],
            "report": paths["report"], "script": paths["script"],
            "warnings": warnings, "limitations": limitations,
            "inputs": {"file": meta.get("file"), "sha256": sha_before}})
        return 0
    except SkillFailure as exc:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        write_failed_result(out_dir, case_id, str(exc), paths, limitations, warnings)
    except sqlite3.DatabaseError as exc:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        write_failed_result(out_dir, case_id, "SQLite error: %s" % exc, paths,
                            limitations, warnings)
    except Exception as exc:  # defensive: never leak an uncaught traceback
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        write_failed_result(out_dir, case_id, "unexpected failure: %s: %s"
                            % (type(exc).__name__, exc), paths, limitations, warnings)
    return 2

if __name__ == "__main__":
    sys.exit(main())
