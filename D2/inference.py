"""Planned contrasts, complete-case audit and interval estimation, offline."""
import argparse
from itertools import combinations
from pathlib import Path
import math
import numpy as np
import scipy
from scipy import stats
from cohort import collect, prepare, write_json


def diagnostic(a):
    if len(a)<3 or len(a)>5000 or np.ptp(a)==0:
        return {"note":"Shapiro-Wilk unavailable for n<3, n>5000 or constant data"}
    s=stats.shapiro(a)
    return dict(W=float(s.statistic),p=float(s.pvalue))


def describe(rows,col):
    a=np.array([r[col] for r in rows],dtype=float)
    q1,median,q3=np.quantile(a,[.25,.5,.75])
    width=q3-q1
    flagged=[r["_record"] for r in rows if not q1-1.5*width<=r[col]<=q3+1.5*width]
    return dict(n=len(a),mean=float(a.mean()),sample_sd=float(a.std(ddof=1)) if len(a)>1 else None,
                median=median,q1=q1,q3=q3,min=float(a.min()),max=float(a.max()),
                iqr_screen_retained=flagged,shapiro=diagnostic(a))


def contrast(a,b,alpha):
    if min(len(a),len(b))<2 or min(np.ptp(a),np.ptp(b))==0:
        raise ValueError("Need two or more nonconstant observations per arm")
    va,vb=a.var(ddof=1)/len(a),b.var(ddof=1)/len(b)
    df=(va+vb)**2/(va**2/(len(a)-1)+vb**2/(len(b)-1))
    diff=float(a.mean()-b.mean())
    se=float(np.sqrt(va+vb))
    width=stats.t.ppf(1-alpha/2,df)*se
    test=stats.ttest_ind(a,b,equal_var=False)
    if not math.isclose(diff/se,test.statistic,abs_tol=1e-10,rel_tol=1e-10):
        raise ValueError("t does not reconcile")
    return dict(estimate=diff,ci=[diff-width,diff+width],statistic=float(test.statistic),
                df=df,se=se,p=float(test.pvalue))


def welch_omnibus(arrays,alpha):
    if min(map(len,arrays))<2 or any(np.ptp(x)==0 for x in arrays):
        raise ValueError("Degenerate group")
    n=np.array(list(map(len,arrays)),dtype=float)
    k=len(n)
    w=n/np.array([x.var(ddof=1) for x in arrays])
    mu=np.array([x.mean() for x in arrays])
    delta=mu-np.average(mu,weights=w)
    term=np.sum((1-w/w.sum())**2/(n-1))/(k**2-1)
    F=np.sum(w*delta**2)/(k-1)/(1+2*(k-2)*term)
    return dict(statistic=F,df=[k-1,1/(3*term)],p=stats.f.sf(F,k-1,1/(3*term)))


def analyze(cfg,groups):
    y=cfg["y"]
    unit=cfg["unit"]
    if not unit:
        raise ValueError("Set unit explicitly, e.g. dimensionless")
    method=cfg["method"]
    alpha=1-float(cfg.get("confidence",.95))
    if not 0<alpha<1:
        raise ValueError("Confidence fraction must be in (0,1)")
    result=dict(method=method,variable=y,unit=unit,confidence=1-alpha,
                scipy=scipy.__version__,numpy=np.__version__,randomness="none",
                descriptions={k:describe(rows,y) for k,rows in groups.items()})
    arr={k:np.array([r[y] for r in rows]) for k,rows in groups.items()}
    if method=="describe":
        return result
    if method in ("welch","welch-anova"):
        if not cfg.get("independent") or not cfg.get("group"):
            raise ValueError("Review independence and specify groups before testing")
        if len(arr)<2 or (method=="welch" and len(arr)!=2):
            raise ValueError("Check number of groups")
        if any(len(a)<2 or np.ptp(a)==0 for a in arr.values()):
            raise ValueError("Insufficient or constant group. Descriptives only")
        if all(len(a)>=3 for a in arr.values()):
            s=stats.levene(*arr.values(),center="median")
            result["levene_median"]=dict(F=float(s.statistic),p=float(s.pvalue)) if np.isfinite(s.statistic) else None
        else:
            result["levene_median"]=None
        if method=="welch":
            a,b=cfg["order"]
            result["target"]=f"Mean {a} minus {b}"
            result["test"]=contrast(arr[a],arr[b],alpha)
        else:
            result["target"]="Equality of group means"
            result["test"]=welch_omnibus(list(arr.values()),alpha)
            pairs=[]
            for a,b in combinations(arr,2):
                pairs.append(dict(first=a,second=b,**contrast(arr[a],arr[b],alpha)))
            largest=0.
            for rank,rec in enumerate(sorted(pairs,key=lambda r:r["p"])):
                largest=max(largest,min(1.,(len(pairs)-rank)*rec["p"]))
                rec["holm_p"]=largest
            result["pairwise_welch_marginal_ci"]=pairs
    elif method in ("paired","pearson"):
        if len(arr)!=1 or not cfg.get("independent") or cfg["x"]==y:
            raise ValueError("Use independent complete rows with distinct x and y and no group")
        rows=next(iter(groups.values()))
        x=np.array([r[cfg["x"]] for r in rows])
        a=next(iter(arr.values()))
        n=len(a)
        result["x_description"]=describe(rows,cfg["x"])
        if method=="paired":
            diff=a-x
            if n<2 or np.ptp(diff)==0 or not cfg.get("key"):
                raise ValueError("Need one row per known unit with variable paired differences")
            se=diff.std(ddof=1)/np.sqrt(n)
            width=stats.t.ppf(1-alpha/2,n-1)*se
            test=stats.ttest_rel(a,x)
            result["target"]=f"Mean within-unit {y} minus {cfg['x']}"
            result["difference_shapiro"]=diagnostic(diff)
            result["test"]=dict(estimate=diff.mean(),ci=[diff.mean()-width,diff.mean()+width],
                                statistic=float(test.statistic),df=n-1,p=float(test.pvalue))
        else:
            if n<4 or np.ptp(a)==0 or np.ptp(x)==0:
                raise ValueError("Need >=4 complete rows and two nonconstant columns")
            r,p=stats.pearsonr(a,x)
            if abs(r)>=1-1e-14:
                raise ValueError("Perfect linear association. Inspect duplicated columns, no regular interval")
            z=np.arctanh(r)
            margin=stats.norm.ppf(1-alpha/2)/np.sqrt(n-3)
            result["target"]=f"Pearson r of {cfg['x']} and {y}"
            result["test"]=dict(estimate=float(r),ci=np.tanh([z-margin,z+margin]).tolist(),
                                statistic=r*np.sqrt((n-2)/(1-r*r)),df=n-2,p=float(p),ci_method="Fisher z approximation")
    else:
        raise ValueError("Unknown method")
    return result


def report(a,meta):
    y,u=a["variable"],a["unit"]
    lines=[f"# {y} ({u})","",f"Source {meta['source']}. Included {meta['included_n']} of {meta['input_n']} records. "
           f"Excluded {meta['excluded_n']}. See audit.json for overlapping reasons and source rows.","",
           "|Group|n|Mean|Sample SD|Median|Q1|Q3|IQR flags retained|Shapiro p|",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    fmt=lambda v:"unavailable" if v is None else f"{v:.6g}"
    for key,d in a["descriptions"].items():
        lines.append("|"+"|".join([key,str(d["n"]),*[fmt(d[k]) for k in ("mean","sample_sd","median","q1","q3")],
                                   str(len(d["iqr_screen_retained"])),fmt(d["shapiro"].get("p"))])+"|")
    lines+=["","The 1.5 IQR rule only flags values. Complete-case selection may introduce bias. "
            "Diagnostics cannot establish independence or prove a distribution."]
    if "levene_median" in a:
        lines.append("Median-centered Levene p = "+fmt((a["levene_median"] or {}).get("p"))+
                     ". Welch inference permits unequal variances.")
    if "difference_shapiro" in a:
        lines.append("Paired differences Shapiro p = "+fmt(a["difference_shapiro"].get("p"))+".")
    if "test" in a:
        t=a["test"]
        conf=f"{100*a['confidence']:.5g}%"
        lines+=["",f"## {a['target']}",""]
        if "estimate" in t:
            unit="" if a["method"]=="pearson" else " "+u
            lo,hi=t["ci"]
            lines.append(f"Estimate {fmt(t['estimate'])}{unit}, {conf} CI [{fmt(lo)}, {fmt(hi)}]{unit}. "
                         +("Zero remains compatible with the interval." if lo<=0<=hi else "The interval excludes zero."))
        label="F" if a["method"]=="welch-anova" else "t"
        lines.append(f"{a['method']}, {label} = {fmt(t['statistic'])}, df = {t['df']}, p = {fmt(t['p'])}.")
        if label=="F":
            lines+=["","Pairwise mean differences, marginal intervals and Holm adjusted two-sided p values",""]
            for r in a["pairwise_welch_marginal_ci"]:
                lines.append(f"- {r['first']} minus {r['second']}  {fmt(r['estimate'])} {u}, "
                             f"{conf} CI [{fmt(r['ci'][0])}, {fmt(r['ci'][1])}], Holm p = {fmt(r['holm_p'])}.")
        lines+=["","Interpret estimates against a domain threshold. Non-rejection does not imply equivalence. "
                "These results alone do not establish causation. Check the sampling design and outlier sensitivity."]
    if "limitation" in a:
        lines+=["",a["limitation"]]
    return "\n".join(lines)+"\n"


def run(source,plan,out):
    cfg=prepare(source,plan,out,__file__)
    cols=[cfg["y"]]+([cfg["x"]] if cfg["method"] in ("pearson","paired") else [])
    groups,meta=collect(source,cfg,cols,out)
    try:
        result=analyze(cfg,groups)
    except (KeyError,ValueError,ArithmeticError) as e:
        result=analyze(dict(cfg,method="describe"),groups)
        result["limitation"]=f"Requested inference unavailable: {e}"
    write_json(out/"analysis.json",result)
    (out/"report.md").write_text(report(result,meta),encoding="utf8")
    print(result.get("limitation") or result.get("test","Descriptive only"))
    if "limitation" in result:
        raise SystemExit(2)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("source","plan","out"):
        parser.add_argument(arg,type=Path)
    run(**vars(parser.parse_args()))
