#!/usr/bin/env python3
"""Unified routing entry for the D2 statistical skill."""
import sys

sys.dont_write_bytecode = True

import argparse
import subprocess
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
TARGETS = {"paired": "analyze.py", "independent": "analyze.py", "anova": "welch_anova.py",
           "regression": "regression.py", "extract": "sqlite_extract.py"}
ROUTING_CONTRACT = {"analysis": "analysis.json", "report": "report.md", "script": "stat_run.py"}

def routing_failure(out_dir, case_path, message):
    """Write a legal failed result.json (contract keys null) and exit 2."""
    from d2_common import load_case, parse_contract, write_failed_result
    case, _ = load_case(case_path)
    paths, _, _ = parse_contract(case, ROUTING_CONTRACT)
    write_failed_result(out_dir, case.get("case_id"), message, paths)

def sniff_design(input_arg, remainder, table):
    """Inspect the input once; return (design, pair columns when auto-detected).

    Vocabulary matching runs first; when the English candidate lists miss
    (unfamiliar or non-English headers) a structural content fallback picks
    value/group/unit. The chosen module re-runs the same sniff, so its
    plan.json records the actual column_inference."""
    p = Path(input_arg)
    if p.is_dir():
        files = [f for f in sorted(p.iterdir()) if f.is_file()
                 and f.name.lower() != "case.json" and not f.name.startswith(".")]
        if len(files) == 1:
            p = files[0]
    if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        return "extract", None
    if not p.is_file():
        return "independent", None
    if any(a == "--pair" or a.startswith("--pair=") for a in remainder):
        return "paired", None
    from d2_common import (ARM_CANDIDATES, VALUE_CANDIDATES, UNIT_CANDIDATES,
                           numeric_like_columns, read_table_file, SkillFailure,
                           structural_sniff)
    try:
        header, body, _ = read_table_file(p)
    except SkillFailure:
        return "regression", None
    if not body:
        return "no_data", None
    low = {h.lower(): h for h in header}

    def vocab_hit(cands):
        return next((low[c] for c in cands if c in low), None)

    arm_col = vocab_hit(ARM_CANDIDATES)
    value_col, unit_col = vocab_hit(VALUE_CANDIDATES), vocab_hit(UNIT_CANDIDATES)
    if None in (arm_col, value_col, unit_col):
        sniff = structural_sniff(header, body)
        arm_col = arm_col or sniff["group"]
        value_col = value_col or sniff["value"]
        unit_col = unit_col or sniff["unit"]
    if arm_col is None:
        numeric_cols = numeric_like_columns(header, body, exclude=(unit_col,))
        if len(numeric_cols) == 2:
            return "paired", tuple(sorted(numeric_cols))
        return "regression", None
    i = header.index(arm_col)
    # scan every data row: an export sorted by group must still see all groups
    groups = {row[i].strip() for row in body if i < len(row) and row[i].strip()}
    if len(groups) >= 3:
        return "anova", None
    if len(groups) == 2:
        return "independent", None
    return "single_group", None

def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Unified entry: routes to analyze.py / welch_anova.py / regression.py / sqlite_extract.py",
        epilog="Extra arguments after the common ones are forwarded verbatim, e.g. "
               "stat_run.py --design independent -- --test mannwhitney --unit specimen")
    ap.add_argument("--input", required=True)
    ap.add_argument("--case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--design", default="auto",
                    choices=("auto", "paired", "independent", "anova", "regression", "extract"))
    ap.add_argument("--task")
    ap.add_argument("--table", help="forwarded: SQLite table for non-extract designs")
    args, remainder = ap.parse_known_args(argv)
    if remainder and remainder[0] == "--":
        remainder = remainder[1:]
    design = args.design
    pair_cols = None
    if design == "auto":
        design, pair_cols = sniff_design(args.input, remainder, args.table)
    if design == "no_data":
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        routing_failure(out_dir, args.case, "no usable data rows in input table")
        return 2
    if design == "single_group":
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        routing_failure(out_dir, args.case,
                        "only a single group detected; at least 2 groups are required "
                        "for group comparison")
        return 2
    target = SKILL_DIR / TARGETS[design]
    if not target.is_file():
        sys.stderr.write("ERROR: missing module %s\n" % target)
        return 2
    cmd = [sys.executable, "-B", str(target), "--input", args.input, "--out", args.out]
    if args.case:
        cmd += ["--case", args.case]
    if args.task:
        cmd += ["--task", args.task]
    if args.table:
        cmd += ["--table", args.table]
    if pair_cols and not any(a == "--pair" or a.startswith("--pair=") for a in remainder):
        cmd += ["--pair", "%s:%s" % pair_cols]
    if design == "paired":
        if not any(a == "--pair" or a.startswith("--pair=") for a in cmd + remainder):
            cmd_str = "python %s --input <data> --out <out> --pair baseline:comparison" % target.name
            sys.stderr.write("ERROR: paired design needs --pair baseline:comparison; e.g. %s\n" % cmd_str)
            return 2
        cmd += ["--design", "paired"]
    elif design == "independent":
        cmd += ["--design", "independent"]
    cmd += remainder
    proc = subprocess.run(cmd)
    return proc.returncode

if __name__ == "__main__":
    sys.exit(main())
