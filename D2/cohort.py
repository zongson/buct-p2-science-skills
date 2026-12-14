"""Small-table intake shared by the standalone executable. Python 3.10+."""
import csv
import hashlib
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False,
                                   allow_nan=False)+"\n",encoding="utf8",newline="\n")


def write_csv(path, rows, headers=None):
    with open(path,"w",newline="",encoding="utf8") as f:
        w=csv.DictWriter(f,fieldnames=headers or list(rows[0]),lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def q(name):
    return '"' + name.replace('"','""') + '"'


def open_db(path):
    con=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA trusted_schema=OFF")
    return con


def schema(con):
    tables=[r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t:[dict(name=r[1],declared=r[2],pk=r[5]) for r in con.execute(
        f"PRAGMA table_info({q(t)})")] for t in tables}


def read_table(path,cfg,meta):
    if path.suffix.lower() in (".db",".sqlite",".sqlite3",".db3") or cfg.get("table"):
        with closing(open_db(path)) as con:
            info=schema(con)
            meta["sqlite"]=dict(version=sqlite3.sqlite_version,schema=info)
            t=cfg.get("table")
            if t not in info:
                raise ValueError(f"Select table in plan: {list(info)}")
            sql="SELECT * FROM "+q(t)
            meta["sqlite"]["query"]=sql
            cur=con.execute(sql)
            names=[d[0] for d in cur.description]
            rows=[dict(zip(names,r)) for r in cur]
            if "join" in cfg:
                j=cfg["join"]
                if j["table"] not in info or j["left"] not in names:
                    raise ValueError("Check lookup table and left key")
                stmt="SELECT * FROM "+q(j["table"])
                lookup=con.execute(stmt)
                labels=[d[0] for d in lookup.description]
                targets=j["columns"]
                if set(targets.values()) & set(names) or len(set(targets.values()))!=len(targets):
                    raise ValueError("Join output aliases must be unique")
                if not (set(targets)|{j["right"]})<=set(labels):
                    raise ValueError("Unknown lookup columns")
                keys={}
                for row in lookup:
                    r=dict(zip(labels,row))
                    k=r[j["right"]]
                    if k is None or not str(k).strip() or k in keys:
                        raise ValueError("Missing or duplicate lookup key, refused row multiplication")
                    keys[k]=r
                used=set()
                for row in rows:
                    k=row[j["left"]]
                    if k not in keys:
                        raise ValueError("Unmatched primary row, review key type, units and dictionary")
                    used.add(k)
                    for raw,alias in targets.items():
                        row[alias]=keys[k][raw]
                names+=list(targets.values())
                meta["sqlite"]["lookup"]=dict(query=stmt,rule=j,right_n=len(keys),unused_right=len(keys)-len(used),
                                            left_n=len(rows),joined_n=len(rows))
            return names,rows
    if "join" in cfg:
        raise ValueError("join requires SQLite")
    delim=cfg.get("delimiter","\t" if path.suffix.lower()==".tsv" else ",")
    with path.open("r",encoding=cfg.get("encoding","utf-8-sig"),newline="") as f:
        reader=csv.reader(f,delimiter=delim,strict=True)
        names=next(reader,[])
        rows=[]
        for i,values in enumerate(reader,1):
            if len(values)!=len(names):
                raise ValueError(f"row width at record {i}")
            rows.append(dict(zip(names,values)))
    return names,rows


def collect(path,cfg,nums,out):
    meta=dict(source=path.name,sha256=sha(path),python=sys.version.split()[0],plan=cfg)
    names,rows=read_table(path,cfg,meta)
    if not names or not all(names) or len(names)!=len(set(names)):
        raise ValueError("Empty or duplicate column names")
    if not rows:
        raise ValueError("No rows")
    key=cfg.get("key",[])
    if not isinstance(key,list):
        raise ValueError("key must be a list, [] preserves repeat measurements")
    g=cfg.get("group")
    nums=list(dict.fromkeys(nums))
    if g in nums:
        raise ValueError("Group labels must not coincide with numeric endpoint")
    needed=set(key+nums+([g] if g else []))
    if not needed<=set(names):
        raise ValueError(f"Unknown columns {sorted(needed-set(names))}, available {names}")
    if "_record" in names:
        raise ValueError("Rename input _record before running")
    meta["columns"]=names
    missing=set(cfg.get("missing",[""]))
    def absent(v):
        return v is None or str(v).strip()=="" or str(v) in missing
    audit=[]
    seen=defaultdict(list)
    for index,raw in enumerate(rows,1):
        rec=dict(record=index,original=raw,excluded=[])
        audit.append(rec)
        if key:
            if any(absent(raw[k]) for k in key):
                rec["excluded"].append("missing key")
            else:
                seen[tuple(raw[k] for k in key)].append(rec)
    for group in seen.values():
        if len(group)==1:
            continue
        if all(r["original"]==group[0]["original"] for r in group):
            for r in group[1:]:
                r["excluded"].append("duplicate")
                r["same_as"]=group[0]["record"]
        else:
            for r in group:
                r["excluded"].append("key conflict")
    valid=[]
    for rec in audit:
        row=rec["original"].copy()
        if g and absent(row[g]):
            rec["excluded"].append("missing "+g)
        for col in nums:
            if absent(row[col]):
                rec["excluded"].append("missing "+col)
                continue
            try:
                x=float(row[col])
                if not math.isfinite(x):
                    raise ValueError()
                row[col]=x
            except (ValueError,TypeError,OverflowError):
                rec["excluded"].append("invalid "+col)
        if not rec["excluded"]:
            if g:
                row[g]=str(row[g])
            valid.append(dict(_record=rec["record"],**row))
    meta.update(input_n=len(rows),included_n=len(valid),excluded_n=len(rows)-len(valid),
                issues=Counter(s for r in audit for s in r["excluded"]),
                repeated_raw_rows=len(rows)-len({tuple(r.values()) for r in rows}),records=audit)
    write_json(out/"audit.json",meta)
    write_csv(out/"clean.csv",valid,["_record"]+names)
    if not valid:
        raise ValueError("No eligible rows. Read audit.json")
    groups=defaultdict(list)
    for r in valid:
        groups[r[g] if g else "all"].append(r)
    order=cfg.get("order",list(groups))
    if len(order)!=len(groups) or set(order)!=set(groups):
        raise ValueError(f"order must list all eligible groups once, available {list(groups)}")
    return {k:groups[k] for k in order},meta


def prepare(source,plan,out,script):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Use an empty staging directory")
    out.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(plan.read_text("utf-8-sig"))
    for p in (Path(__file__),Path(script)):
        (out/p.name).write_bytes(p.read_bytes())
    write_json(out/"plan.json",cfg)
    return cfg


if __name__=="__main__":
    with closing(open_db(Path(sys.argv[1]))) as db:
        print(json.dumps(schema(db),ensure_ascii=False,indent=2))
