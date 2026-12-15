#!/usr/bin/env python3
"""Read-only SQLite extraction for the D2 statistical-analysis skill.

Opens a SQLite database with SQLite's read-only URI mode, enables
PRAGMA query_only, installs an authorizer that permits only SELECT/READ/FUNCTION/
RECURSIVE actions, extracts one table or one SELECT query to CSV, and records
SHA-256 before/after metadata for the database file. No network or third-party
package is used.

Usage:
    python sqlite_extract.py --input trial.sqlite --table obs --out out
    python sqlite_extract.py --input trial.sqlite --sql "SELECT ..." \
        --sql-params '{"batch":"B1"}' --out out
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0.0"
MAX_ROWS_DEFAULT = 200000
ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
}
BLOCKED_FUNCTIONS = {
    "load_extension", "writefile", "readfile", "edit", "fts3_tokenizer",
}


def die(msg, code=2):
    sys.stderr.write("ERROR: " + msg + "\n")
    sys.exit(code)


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_state(path):
    p = Path(path)
    st = p.stat()
    return {
        "sha256": sha256_file(p),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
    }


def sidecar_state(db_path):
    out = OrderedDict()
    for suffix in ("-wal", "-shm", "-journal"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            out[suffix] = {"sha256": sha256_file(p), "size": p.stat().st_size}
    return out


def quote_ident(name):
    if not isinstance(name, str) or not name:
        die("invalid SQL identifier: %r" % (name,))
    return '"' + name.replace('"', '""') + '"'


def validate_identifier(name, what="identifier"):
    if not isinstance(name, str) or not name or "\x00" in name:
        die("invalid %s: %r" % (what, name))
    return name


def parse_json_object(raw, what):
    if raw is None:
        return {}
    try:
        obj = json.loads(raw)
    except Exception as exc:
        die("%s must be valid JSON: %s" % (what, exc))
    if not isinstance(obj, dict):
        die("%s must be a JSON object" % what)
    return obj


def scalar_param(value, what):
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and not math.isfinite(value):
            die("%s must be finite" % what)
        return value
    die("%s must be a string, number, boolean, or null" % what)


def connect_readonly(db_path):
    p = Path(db_path)
    if not p.is_file():
        die("input SQLite file not found: " + str(db_path))
    try:
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:
        die("cannot open SQLite database read-only: %s" % exc)
    try:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("PRAGMA query_only").fetchone()
        if not row or int(row[0]) != 1:
            raise RuntimeError("PRAGMA query_only could not be enabled")
    except Exception:
        conn.close()
        raise
    return conn


def install_authorizer(conn):
    def authorizer(action, arg1, arg2, dbname, source):
        if action not in ALLOWED_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and arg2:
            if str(arg2).lower() in BLOCKED_FUNCTIONS:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorizer)


def introspect_schema(conn):
    rows = conn.execute(
        "SELECT name, type FROM sqlite_master "
        "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    entries = []
    for name, kind in rows:
        cols = []
        try:
            info = conn.execute("PRAGMA table_info(%s)" % quote_ident(name)).fetchall()
            for r in info:
                cols.append({
                    "name": r[1],
                    "declared_type": r[2] or "",
                    "not_null": bool(r[3]),
                    "primary_key": bool(r[5]),
                })
        except sqlite3.Error:
            pass
        entries.append({"name": name, "type": kind, "columns": cols})
    return entries


def strip_leading_sql_comments(sql):
    s = sql.strip()
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl < 0 else s[nl + 1:].lstrip()
        elif s.startswith("/*"):
            end = s.find("*/")
            if end < 0:
                return ""
            s = s[end + 2:].lstrip()
        else:
            return s


def validate_select_sql(sql):
    if not isinstance(sql, str) or not sql.strip():
        die("--sql must be a non-empty SELECT query")
    clean = strip_leading_sql_comments(sql)
    if not re.match(r"(?is)^(select|with)\b", clean):
        die("--sql must start with SELECT or WITH; write operations are not permitted")
    if "\x00" in sql:
        die("--sql contains a NUL character")


def build_table_query(table, columns, where, order_by, limit, schema_entry):
    table = validate_identifier(table, "table name")
    col_names = [c["name"] for c in schema_entry["columns"]]
    if not col_names:
        die("could not read columns for table %r" % table)
    col_set = set(col_names)
    if columns:
        if len(columns) != len(set(columns)):
            die("--columns contains duplicate names")
        for c in columns:
            if c not in col_set:
                die("column %r not found in table %r; available: %r" % (c, table, col_names))
        select_sql = ", ".join(quote_ident(c) for c in columns)
    else:
        select_sql = "*"
    sql = "SELECT %s FROM %s" % (select_sql, quote_ident(table))
    params = []
    clauses = []
    for col, val in where.items():
        if col not in col_set:
            die("--where column %r not found in table %r; available: %r" % (col, table, col_names))
        if isinstance(val, list):
            if not val:
                die("--where list for %r must not be empty" % col)
            vals = [scalar_param(v, "where value for %s" % col) for v in val]
            clauses.append(quote_ident(col) + " IN (" + ", ".join("?" for _ in vals) + ")")
            params.extend(vals)
        elif isinstance(val, dict):
            die("--where supports equality, null, or list values; use --sql for richer expressions")
        else:
            clauses.append(quote_ident(col) + " IS ?")
            params.append(scalar_param(val, "where value for %s" % col))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    if order_by:
        pieces = []
        for col, direction in order_by:
            if col not in col_set:
                die("--order-by column %r not found in table %r" % (col, table))
            pieces.append(quote_ident(col) + (" DESC" if direction == "desc" else " ASC"))
        sql += " ORDER BY " + ", ".join(pieces)
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return sql, params


def parse_order_by(raw, schema_entry):
    if not raw:
        return []
    out = []
    valid = {c["name"] for c in schema_entry["columns"]}
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        if ":" in item:
            col, direction = item.rsplit(":", 1)
            col = col.strip()
            direction = direction.strip().lower()
        else:
            col, direction = item, "asc"
        if direction not in ("asc", "desc"):
            die("--order-by direction must be asc or desc: %r" % item)
        if col not in valid:
            die("--order-by column %r not found; available: %r" % (col, sorted(valid)))
        out.append((col, direction))
    return out


def dedupe_header(names):
    used = set()
    result = []
    renames = []
    for i, raw in enumerate(names):
        base = (str(raw).strip() if raw is not None else "") or ("column_%d" % (i + 1))
        candidate = base
        k = 2
        while candidate in used:
            candidate = "%s_%d" % (base, k)
            k += 1
        if candidate != base:
            renames.append({"index": i + 1, "from": base, "to": candidate})
        used.add(candidate)
        result.append(candidate)
    return result, renames


def parse_contract(case, defaults):
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    paths = dict(defaults)
    for key in list(paths):
        spec = contract.get(key)
        val = None
        if isinstance(spec, dict) and isinstance(spec.get("value"), str):
            val = spec["value"]
        elif isinstance(spec, str):
            val = spec
        if val:
            norm = val.replace("\\", "/")
            if os.path.isabs(val) or norm.startswith("/") or ".." in norm.split("/"):
                die("unsafe output_contract path for %s: %r" % (key, val))
            paths[key] = norm
    if len(set(paths.values())) < len(paths):
        die("output_contract paths collide: %r" % (paths,))
    return paths, contract


def add_contract_aliases(contract, result, out_dir):
    if not isinstance(contract, dict):
        return
    files = {f for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))}
    for key, spec in contract.items():
        if key in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            val = spec.get("value")
            if isinstance(val, str) and val in files:
                result[key] = val


def copy_self(target):
    src = Path(__file__).resolve()
    data = src.read_bytes()
    if target.exists():
        try:
            if target.read_bytes() == data:
                return
        except OSError:
            pass
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def resolve_input(input_arg, case_arg):
    p = Path(input_arg)
    case_path = case_arg
    if p.is_dir():
        if case_path is None and (p / "case.json").is_file():
            case_path = str(p / "case.json")
        cands = [f for f in sorted(p.iterdir()) if f.is_file()
                 and f.suffix.lower() in (".db", ".sqlite", ".sqlite3")]
        if len(cands) == 1:
            return cands[0], case_path
        if not cands:
            die("no SQLite database found in directory: " + str(p))
        die("multiple SQLite files in %s: %r; pass --input <file>" % (p, [c.name for c in cands]))
    return p, case_path


def format_cell(v, stats):
    if v is None:
        stats["null_cells"] += 1
        return ""
    if isinstance(v, (bytes, bytearray, memoryview)):
        stats["blob_cells"] += 1
        return base64.b64encode(bytes(v)).decode("ascii")
    if isinstance(v, float):
        if not math.isfinite(v):
            stats["nonfinite_cells"] += 1
            return str(v)
        return repr(v)
    return str(v)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="SQLite database file or directory containing one")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--case", default=None, help="optional case.json with output_contract")
    ap.add_argument("--table", default=None, help="table or view to extract (mutually exclusive with --sql)")
    ap.add_argument("--sql", default=None, help="read-only SELECT/WITH query (mutually exclusive with --table)")
    ap.add_argument("--sql-params", default=None, help="JSON object of named SQL parameters for --sql")
    ap.add_argument("--columns", default=None, help="comma-separated table columns to extract")
    ap.add_argument("--where", default=None, help="JSON object of equality/null/list filters for --table")
    ap.add_argument("--order-by", default=None, help="comma-separated col[:asc|desc] list for --table")
    ap.add_argument("--limit", type=int, default=None, help="positive row limit for --table")
    ap.add_argument("--max-rows", type=int, default=MAX_ROWS_DEFAULT,
                    help="safety cap on extracted rows (default %d)" % MAX_ROWS_DEFAULT)
    args = ap.parse_args(argv)

    if args.table and args.sql:
        die("pass either --table or --sql, not both")
    if not args.table and not args.sql:
        die("pass --table or --sql to specify what to extract")
    if args.sql_params and not args.sql:
        die("--sql-params requires --sql")
    if args.sql and (args.columns or args.where or args.order_by or args.limit is not None):
        die("--columns/--where/--order-by/--limit apply to --table only; put them in --sql")
    if args.limit is not None and args.limit < 1:
        die("--limit must be >= 1")
    if args.max_rows < 1:
        die("--max-rows must be >= 1")

    input_path, case_path = resolve_input(args.input, args.case)
    input_path = Path(input_path)
    case = {}
    if case_path:
        try:
            case = read_json(case_path)
        except Exception as exc:
            die("cannot read case json: %s" % exc)
    if not isinstance(case, dict):
        die("case json must contain an object")
    cid = case.get("case_id") or input_path.stem
    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    paths, contract = parse_contract(case, {
        "analysis": "extraction.json",
        "data": "data.csv",
        "report": "report.md",
        "script": "sqlite_extract.py",
    })

    warnings, limitations = [], []
    before_main = file_state(input_path)
    before_sidecars = sidecar_state(input_path)
    conn = connect_readonly(input_path)
    try:
        sqlite_version = conn.execute("SELECT sqlite_version()").fetchone()[0]
        schema = introspect_schema(conn)
        table_names = [e["name"] for e in schema]
        table_map = {e["name"]: e for e in schema}
        if args.sql:
            validate_select_sql(args.sql)
            raw_params = parse_json_object(args.sql_params, "--sql-params")
            params = OrderedDict()
            for k, v in raw_params.items():
                key = k.lstrip(":@$")
                if not key:
                    die("empty SQL parameter name: %r" % k)
                params[key] = scalar_param(v, "SQL parameter %s" % k)
            query_sql = args.sql
            query_params = params
            selection = {"kind": "sql", "sql": args.sql, "params": dict(params)}
        else:
            if args.table not in table_map:
                die("table/view %r not found; available: %r" % (args.table, table_names))
            columns = None
            if args.columns:
                columns = [c.strip() for c in args.columns.split(",") if c.strip()]
                if not columns:
                    die("--columns must name at least one column")
            where = parse_json_object(args.where, "--where")
            order_by = parse_order_by(args.order_by, table_map[args.table])
            query_sql, query_params = build_table_query(
                args.table, columns, where, order_by, args.limit, table_map[args.table])
            selection = {
                "kind": "table", "table": args.table,
                "columns": columns, "where": where or None,
                "order_by": [{"column": c, "direction": d} for c, d in order_by] or None,
                "limit": args.limit,
            }
            if not order_by:
                limitations.append("table rows are returned without ORDER BY; row order is not guaranteed by SQLite")

        install_authorizer(conn)
        try:
            cur = conn.execute(query_sql, query_params)
            if cur.description is None:
                die("query did not return a result set")
            raw_header = [d[0] for d in cur.description]
            header, header_renames = dedupe_header(raw_header)
            stats = {"null_cells": 0, "blob_cells": 0, "nonfinite_cells": 0}
            rows = []
            while True:
                batch = cur.fetchmany(2000)
                if not batch:
                    break
                for row in batch:
                    if len(rows) >= args.max_rows:
                        die("result exceeds --max-rows=%d; refine the query or set --limit" % args.max_rows)
                    if len(row) != len(header):
                        die("query returned a row with %d values for %d columns" % (len(row), len(header)))
                    rows.append([format_cell(v, stats) for v in row])
        except sqlite3.DatabaseError as exc:
            die("read-only query failed or was denied: %s" % exc)
    finally:
        conn.close()

    after_main = file_state(input_path)
    after_sidecars = sidecar_state(input_path)
    main_unchanged = (before_main["sha256"] == after_main["sha256"]
                      and before_main["size"] == after_main["size"])
    if not main_unchanged:
        die("database file changed during read-only extraction; refusing to report success")
    if before_main["mtime_ns"] != after_main["mtime_ns"]:
        warnings.append("database file mtime changed during extraction although content hash is unchanged")
    sidecars_unchanged = (before_sidecars == after_sidecars)
    if not sidecars_unchanged:
        warnings.append("SQLite sidecar files (-wal/-shm/-journal) changed during extraction")
    if stats["blob_cells"]:
        warnings.append("%d BLOB cell(s) were base64-encoded in CSV" % stats["blob_cells"])
    if stats["nonfinite_cells"]:
        warnings.append("%d non-finite numeric cell(s) were exported as text" % stats["nonfinite_cells"])
    if stats["null_cells"]:
        limitations.append("NULL database values are exported as empty CSV cells and remain missing for analysis")
    if header_renames:
        warnings.append("duplicate/empty output column names were disambiguated: %r" % header_renames)
    limitations.append("CSV values are transported as text; numeric parsing and missing-value rules are applied by the downstream analysis script")

    data_path = os.path.join(out_dir, paths["data"])
    parent = os.path.dirname(data_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(data_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    data_sha = sha256_file(data_path)

    status = "ok" if sidecars_unchanged else "partial"

    extraction = OrderedDict()
    extraction["case_id"] = cid
    extraction["status"] = status
    extraction["read_only"] = {
        "uri_mode": "ro",
        "pragma_query_only": True,
        "authorizer_allows_only_read_actions": True,
        "blocked_functions": sorted(BLOCKED_FUNCTIONS),
        "database_unchanged": main_unchanged,
        "sidecars_unchanged": sidecars_unchanged,
        "sha256_before": before_main["sha256"],
        "sha256_after": after_main["sha256"],
        "size_before": before_main["size"],
        "size_after": after_main["size"],
        "sidecars_before": before_sidecars,
        "sidecars_after": after_sidecars,
    }
    extraction["sqlite_version"] = sqlite_version
    extraction["database"] = {"file": input_path.name, "tables_and_views": schema}
    extraction["selection"] = selection
    extraction["query_executed"] = {"sql": query_sql,
                                    "params": dict(query_params) if isinstance(query_params, dict) else None}
    extraction["output"] = {
        "file": paths["data"],
        "sha256": data_sha,
        "rows_extracted": len(rows),
        "columns": header,
        "header_renames": header_renames,
        "null_cells": stats["null_cells"],
        "blob_cells_base64": stats["blob_cells"],
        "nonfinite_cells": stats["nonfinite_cells"],
    }
    extraction["limitations"] = limitations
    extraction["warnings"] = warnings
    extraction["generated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    report_lines = [
        "# SQLite 只读提取报告",
        "",
        "- case_id: `%s`" % cid,
        "- 状态: `%s`" % status,
        "- 数据库文件: `%s`（SQLite %s）" % (input_path.name, sqlite_version),
        "- 只读 URI 模式: `ro`；`PRAGMA query_only=1`；写/DDL/PRAGMA/ATTACH 动作由 authorizer 拒绝",
        "- 数据库 SHA-256（前）: `%s`" % before_main["sha256"],
        "- 数据库 SHA-256（后）: `%s`" % after_main["sha256"],
        "- 数据库内容未改变: `%s`；sidecar 未改变: `%s`" % (main_unchanged, sidecars_unchanged),
        "- 提取行数: %d；列数: %d" % (len(rows), len(header)),
        "- 输出数据: `%s`（SHA-256 `%s`）" % (paths["data"], data_sha),
        "- NULL 单元格: %d；BLOB（base64）: %d；非有限数: %d" % (
            stats["null_cells"], stats["blob_cells"], stats["nonfinite_cells"]),
        "",
        "## 表/视图",
        "",
    ]
    if schema:
        for entry in schema:
            cols = ", ".join(c["name"] for c in entry["columns"])
            report_lines.append("- `%s` (%s): %s" % (entry["name"], entry["type"], cols or "(no columns)"))
    else:
        report_lines.append("- 无可读取的用户表或视图")
    report_lines += [
        "",
        "## 提取查询",
        "",
        "```sql",
        query_sql,
        "```",
        "",
        "输出列: " + ", ".join("`%s`" % c for c in header),
        "",
        "## 限制与警告",
        "",
    ]
    if limitations:
        report_lines += ["- " + x for x in limitations]
    else:
        report_lines.append("- 无")
    if warnings:
        report_lines += ["- " + x for x in warnings]
    report_lines += [
        "",
        "说明：本报告不包含数据库绝对路径；提取 CSV 可供 `analyze.py`、`welch_anova.py` 或 `regression.py` 继续分析。",
        "",
    ]
    report_path = os.path.join(out_dir, paths["report"])
    parent = os.path.dirname(report_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(report_lines))

    analysis_path = os.path.join(out_dir, paths["analysis"])
    parent = os.path.dirname(analysis_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    write_json(analysis_path, extraction)

    result = OrderedDict()
    result["case_id"] = cid
    result["status"] = status
    result["warnings"] = warnings
    result["limitations"] = limitations
    result["analysis"] = paths["analysis"]
    result["data"] = paths["data"]
    result["report"] = paths["report"]
    result["script"] = paths["script"]
    result["inputs"] = {"file": input_path.name, "sha256": before_main["sha256"], "format": "sqlite"}
    result["script_version"] = VERSION
    script_target = os.path.join(out_dir, paths["script"])
    copy_self(Path(script_target))
    add_contract_aliases(contract, result, out_dir)
    write_json(os.path.join(out_dir, "result.json"), result)
    print("OK case=%s rows=%d status=%s -> %s" % (cid, len(rows), status, out_dir))


if __name__ == "__main__":
    main()
