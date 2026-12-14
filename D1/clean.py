"""Decimal, rule-driven QC of transcribed long-format aggregate measurements."""
import argparse
import csv
import hashlib
import io
import json
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal, Inexact, localcontext
from pathlib import Path


def decimal(token, comma=False):
    s = str(token)
    if comma and "." not in s:
        s = s.replace(",", ".")
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", s):
        raise ValueError("ambiguous number")
    x = Decimal(s)
    if abs(x.adjusted()) > 300 or len(x.as_tuple().digits) > 80:
        raise ValueError("outside supported precision")
    return x


def sha(data):
    return hashlib.sha256(data).hexdigest()


def render(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()


def calculate(source, config):
    blob = source.read_bytes()
    spec = config.read_bytes()
    cfg = json.loads(spec.decode("utf-8-sig"), parse_float=str)
    key = cfg["key"]
    metric, value, unit = (cfg[k] for k in ("metric", "value", "unit"))
    if not isinstance(key, list) or metric not in key or len(set(key)) != len(key):
        raise ValueError("key must include metric and have distinct columns")
    if set(key) & {unit, value} or unit == value:
        raise ValueError("value, unit and identity must be distinct")
    sep = cfg.get("delimiter", "\t" if source.suffix.lower() == ".tsv" else ",")
    text = blob.decode(cfg.get("encoding", "utf-8-sig"), errors="strict")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    fields = next(reader, [])
    required = set(key + [unit, value] + cfg.get("trim", []) + list(cfg.get("aliases", {})))
    if set(fields) < required or not required <= set(fields):
        raise ValueError(f"missing columns {sorted(required - set(fields))}")
    if len(set(fields)) != len(fields) or any(not f for f in fields):
        raise ValueError("blank or duplicate headers")
    audit, groups = [], defaultdict(list)
    for index, cells in enumerate(reader, 1):
        if not cells:
            raise ValueError(f"blank record near physical line {reader.line_num}, resolve explicitly")
        if len(cells) != len(fields):
            raise ValueError(f"record {index} width mismatch")
        raw = dict(zip(fields, cells))
        row = raw.copy()
        changes = []
        for field in fields:
            if field in cfg.get("trim", []):
                row[field] = row[field].strip()
            row[field] = cfg.get("aliases", {}).get(field, {}).get(row[field], row[field])
            if not isinstance(row[field], str):
                raise ValueError("alias targets must be strings")
            if raw[field] != row[field]:
                changes.append({"field":field,"before":raw[field],"after":row[field],"why":"declared trim/alias"})
        k = tuple(row[f] for f in key)
        rec = dict(record=index, end_line=reader.line_num, raw=raw, key=k, changes=changes,
                   issues=[], disposition="review", candidate=None)
        audit.append(rec)
        rule = cfg["metrics"].get(row[metric])
        flags = rec["issues"]
        if not all(s.strip() for s in k):
            flags.append("missing_key")
        if not rule:
            flags.append("unknown_metric")
        token = row[value]
        codes = {**cfg.get("codes", {}), **(rule or {}).get("codes", {})}
        x = None
        if token in codes:
            flags.append("code:" + codes[token])
        elif token == "":
            flags.append("missing_value")
        else:
            try:
                x = decimal(token, (rule or {}).get("decimal_comma", False))
            except ValueError:
                flags.append("invalid_numeric")
        if rule and row[unit] not in rule["scale"]:
            flags.append("unknown_unit")
        if rule and x is not None and row[unit] in rule["scale"]:
            factor = decimal(rule["scale"][row[unit]])
            offset = decimal(rule.get("offset", {}).get(row[unit], "0"))
            if factor <= 0 or not rule["canonical"]:
                raise ValueError("invalid unit rule")
            with localcontext() as ctx:
                ctx.prec = 180
                ctx.traps[Inexact] = True
                y = x * factor + offset
            rec["conversion"] = dict(factor=str(factor), offset=str(offset),
                                     canonical=rule["canonical"], measured=format(y, "f"))
            lo, hi = rule.get("inclusive", [None, None])
            if lo is not None and hi is not None and decimal(lo) > decimal(hi):
                raise ValueError("reversed QC bounds")
            if (lo is not None and y < decimal(lo)) or (hi is not None and y > decimal(hi)):
                flags.append("out_of_bounds")
            for f, new in ((unit,rule["canonical"]),(value,format(y, "f"))):
                if row[f] != new:
                    changes.append(dict(field=f,before=row[f],after=new,why="decimal conversion"))
                    row[f] = new
        if not flags:
            rec["candidate"] = row
            groups[k].append(rec)
    if not audit:
        raise ValueError("no input records")
    dup_groups = conflict_groups = 0
    for members in groups.values():
        ref = members[0]
        distinct = {tuple(Decimal(r["candidate"][f]) if f == value else r["candidate"][f]
                          for f in fields) for r in members}
        if len(distinct) > 1:
            conflict_groups += 1
            for r in members:
                r["issues"].append("key_conflict")
                r["group_records"] = [a["record"] for a in members]
        else:
            ref["disposition"] = "keep"
            if len(members)>1:
                dup_groups += 1
            for r in members[1:]:
                r["disposition"] = "duplicate"
                r["same_as_record"] = ref["record"]
    clean = [r["candidate"] for r in audit if r["disposition"] == "keep"]
    counts = Counter(r["disposition"] for r in audit)
    if sum(counts.values()) != len(audit) or len({r["key"] for r in audit if r["disposition"]=="keep"}) != len(clean):
        raise RuntimeError("unbalanced decisions or nonunique output")
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(clean)
    data = out.getvalue().encode()
    issues = Counter(x for r in audit for x in r["issues"])
    profile = {}
    for f in fields:
        blanks = sum(not r["raw"][f].strip() for r in audit)
        profile[f] = dict(raw_blank=blanks, raw_blank_fraction=blanks/len(audit),
                          normalization_rows=sum(any(c["field"]==f for c in r["changes"]) for r in audit),
                          output_blank=sum(not r[f].strip() for r in clean))
    report = dict(input_rows=len(audit), kept=len(clean), duplicate=counts["duplicate"],
                  review=counts["review"], duplicate_groups=dup_groups, conflict_groups=conflict_groups,
                  issue_counts=dict(issues), fields=profile, conversions_attempted=sum(
                      "conversion" in r and r["conversion"]["canonical"] != r["raw"][unit] for r in audit),
                  metric_rows=dict(Counter(r[metric] for r in clean)),
                  hash_sha256={"source":sha(blob),"rules":sha(spec),"clean":sha(data),"audit":sha(render(audit))},
                  python=sys.version.split()[0])
    return {"clean.csv":data, "audit.json":render(audit), "quality.json":render(report),
            "rules.json":spec, "clean.py":Path(__file__).read_bytes()}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("source", "rules", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--verify", action="store_true")
    args=parser.parse_args()
    artifacts=calculate(args.source, args.rules)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, data in artifacts.items():
        p=args.output / name
        if args.verify:
            if not p.exists() or p.read_bytes() != data:
                raise ValueError(f"missing or changed {name}")
        else:
            if p.resolve() == args.source.resolve() or p.is_symlink():
                raise ValueError(f"unsafe destination {name}")
            if p.exists() and p.read_bytes() != data:
                raise ValueError(f"existing artifact differs: {name}. Use fresh output directory.")
    if not args.verify:
        for name,data in artifacts.items():
            p=args.output/name
            if not p.exists():
                p.write_bytes(data)
    q=json.loads(artifacts["quality.json"])
    print({k:q[k] for k in ("input_rows","kept","duplicate","review","issue_counts")})
    print("Verified by replay." if args.verify else "Written. Verify against the workorder.")


if __name__ == "__main__":
    main()
