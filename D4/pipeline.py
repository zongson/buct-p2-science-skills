"""Run an audited table-to-report workflow and reconcile all grouped outputs."""
import argparse
import csv
import json
import math
from pathlib import Path
import statistics
import time
from cohort import collect, write_json, write_csv, prepare, sha


def read_rows(path):
    with path.open(encoding="utf8",newline="") as f:
        return list(csv.DictReader(f))


def summary(groups,cfg):
    output=[]
    for label,rows in groups.items():
        a=[row[cfg["y"]] for row in rows]
        sd=statistics.stdev(a) if len(a)>1 else None
        output.append(dict(group=label,n=len(a),unit=cfg["unit"],mean=statistics.mean(a),
                           sample_sd=sd,median=statistics.median(a),minimum=min(a),maximum=max(a),
                           source_records=" ".join(str(r["_record"]) for r in rows)))
    return output


def reconcile(out,cfg):
    clean=read_rows(out/"clean.csv")
    stats=read_rows(out/"summary.csv")
    marks=read_rows(out/"marks.csv")
    points=read_rows(out/"points.csv")
    audit=json.loads((out/"audit.json").read_text("utf8"))
    if len(clean)!=audit["included_n"] or len(clean)+audit["excluded_n"]!=audit["input_n"]:
        raise ValueError("Row balance failed")
    if len(stats)!=len(marks) or len(points)!=len(clean):
        raise ValueError("Plot and summary count mismatch")
    values={r["_record"]:r for r in clean}
    if len(values)!=len(clean) or sorted(p["record"] for p in points)!=sorted(values):
        raise ValueError("Missing or repeated plotted records")
    def group(r):
        return r[cfg["group"]] if cfg.get("group") else "all"
    def match(a,b):
        if not math.isclose(float(a),float(b),abs_tol=1e-10,rel_tol=1e-10):
            raise ValueError("Numerical mismatch")
    for p in points:
        r=values[p["record"]]
        if group(r)!=p["group"]:
            raise ValueError("Wrong series")
        match(r[cfg["y"]],p["plot_y"])
    for record,m in zip(stats,marks):
        members=[r for r in clean if group(r)==record["group"]]
        ids=" ".join(r["_record"] for r in members)
        if (m["group"]!=record["group"] or m["source_records"]!=ids or record["source_records"]!=ids or
                len(members)!=int(m["n"]) or len(members)!=int(record["n"])):
            raise ValueError("Summary group membership mismatch")
        v=[float(r[cfg["y"]]) for r in members]
        mu=math.fsum(v)/len(v)
        match(m["mean"],mu)
        match(record["mean"],mu)
        if len(v)>1:
            sd=math.sqrt(math.fsum((x-mu)**2 for x in v)/(len(v)-1))
            match(record["sample_sd"],sd)
            match(m["sample_sd"],sd)
    return stats


def compose(stats,cfg,meta,info):
    lines=[f"# {cfg.get('ylabel',cfg['y'])} ({cfg['unit']})","",
           f"Source {meta['source']}. Included {meta['included_n']} of {meta['input_n']} records. "
           f"Excluded {meta['excluded_n']}.",
           "The rule counts below may overlap. Individual decisions and input values are in audit.json.",""]
    if not meta["issues"]:
        lines.append("No exclusions under the declared rules.")
    for reason,count in meta["issues"].items():
        lines.append(f"- {reason} ({count})")
    if "sqlite" in meta:
        sql=meta["sqlite"]
        lines+=["",f"Read-only table query: {sql['query']}."]
        if "lookup" in sql:
            j=sql["lookup"]
            lines.append(f"Lookup query: {j['query']}. Validated unique right keys. "
                         f"{j['left_n']} left records, {j['joined_n']} aligned records, "
                         f"{j['unused_right']} unused lookup keys.")
    lines+=["","|Group|n|Mean|Sample SD|Median|Range|","|---|---:|---:|---:|---:|---:|"]
    def fmt(s):
        return f"{float(s):.7g}" if s!="" else "undefined"
    for r in stats:
        lines.append("|"+"|".join([r["group"],r["n"],fmt(r["mean"]),fmt(r["sample_sd"]),
                                   fmt(r["median"]),fmt(r["minimum"])+" to "+fmt(r["maximum"])])+"|")
    lines+=["","![Source-linked measurements](figure.png)","",
            "Points show observed records, diamonds show means on the same scale. "
            "See caption.md for intervals and points.csv for source identifiers.",""]
    flagged=sum(map(len,info["IQR_y_flags_retained"].values()))
    lines+= [f"{flagged} observations flagged by the within-group 1.5 IQR rule were retained. "
             "These summaries are descriptive. Verify sampling independence, units and selection before inference. "
             "Exclusions may change estimates. Missing and singleton SD values are not zero."]
    return "\n".join(lines)+"\n"


def run(source,plan,out):
    start=time.perf_counter()
    cfg=prepare(source,plan,out,__file__)
    helper=Path(__file__).with_name("figure.py")
    (out/"figure.py").write_bytes(helper.read_bytes())
    log=dict(state="partial",source=sha(source),plan=sha(out/"plan.json"),completed=[])
    def save():
        log["elapsed_seconds"]=round(time.perf_counter()-start,4)
        log["artifacts"]={p.name:sha(p) for p in sorted(out.iterdir()) if p.is_file() and p.name!="run.json"}
        write_json(out/"run.json",log)
    def stage(name):
        log["stage"]=name
        save()
    try:
        stage("intake")
        if cfg.get("kind","group")!="group":
            raise ValueError("For raw bivariate plots adapt figure.py and reconciliation explicitly")
        cfg["kind"]="group"
        groups,meta=collect(source,cfg,[cfg["y"]],out)
        log["completed"].append("intake")
        stage("summarize")
        write_csv(out/"summary.csv",summary(groups,cfg))
        log["completed"].append("summarize")
        stage("plot")
        from figure import draw
        info=draw(groups,cfg,meta,out)
        log["completed"].append("plot")
        stage("reconcile")
        stats=reconcile(out,cfg)
        log["completed"].append("reconcile")
        stage("report")
        (out/"report.md").write_text(compose(stats,cfg,meta,info),encoding="utf8")
        if sha(source)!=log["source"]:
            raise ValueError("Source changed during run")
        log["completed"].append("report")
        log.update(state="completed",stage="done")
        save()
        print(f"Checked {meta['included_n']} of {meta['input_n']} rows across {len(groups)} groups")
    except Exception as exc:
        log["failure"]=f"{type(exc).__name__}: {exc}"
        save()
        raise


def verify(source,plan,out):
    log=json.loads((out/"run.json").read_text("utf8"))
    cfg=json.loads(plan.read_text("utf-8-sig"))
    if (log["state"]!="completed" or sha(source)!=log["source"] or
            cfg!=json.loads((out/"plan.json").read_text("utf8"))):
        raise ValueError("Stale or partial run")
    for name,digest in log["artifacts"].items():
        if Path(name).name!=name or sha(out/name)!=digest:
            raise ValueError("Changed artifact "+name)
    reconcile(out,cfg)
    print("Verified file hashes, row membership, points, means and sample SDs.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("source","plan","out"):
        parser.add_argument(arg,type=Path)
    parser.add_argument("--verify",action="store_true")
    args=parser.parse_args()
    (verify if args.verify else run)(args.source,args.plan,args.out)
