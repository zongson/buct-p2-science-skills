#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D4 skill self-test: full stdlib-only regression run in a clean temp dir.

Builds its own fixtures (never the official evaluation cases), runs pipeline.py
as a subprocess, and checks: standard two-table scenario, variant scenario
(GB18030 / semicolon / decimal comma / custom contract), single-table OLS with
an ID-like column, adversarial failures (invalid case.json, tied group
columns, missing configured column, empty CSV, corrupt SQLite, stub
matplotlib), independent golden recomputation, byte-identical re-runs and a
read-only skill directory (sha256 unchanged, zero __pycache__).
Exit code 0 means every check passed. No file inside this skill directory is
ever written; all outputs land in a temporary directory.
"""
import sys
sys.dont_write_bytecode = True
import json, math, os, shutil, sqlite3, subprocess, tempfile
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
PIPELINE = HERE / "pipeline.py"
RESULTS = []

def check(name, ok, detail=""):
  RESULTS.append({"name": name, "passed": bool(ok), "detail": str(detail)[:400]})
  print("%s %s%s" % ("PASS" if ok else "FAIL", name, (" :: " + str(detail)[:200]) if (not ok and detail) else ""), flush=True)
  return ok

def run_pipe(args, cwd, env_extra=None):
  env = dict(os.environ)
  env["PYTHONDONTWRITEBYTECODE"] = "1"
  if env_extra:
    env.update(env_extra)
  return subprocess.run([sys.executable, "-B", str(PIPELINE)] + list(args),
    cwd=str(cwd), capture_output=True, text=True, env=env)

def load_json(p):
  return json.loads(Path(p).read_text(encoding="utf-8"))

def csv_rows(p):
  import csv
  with open(p, encoding="utf-8", newline="") as fh:
    return list(csv.reader(fh))

def close(a, b, tol):
  return a is not None and b is not None and abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))

def dir_sha256(root):
  import hashlib
  out = {}
  for p in sorted(Path(root).rglob("*")):
    if p.is_file():
      out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
  return out

def mean_sd(xs):
  n = len(xs)
  m = sum(xs) / n
  sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n >= 2 else None
  return m, sd

def welch_anova_golden(groups):
  ns = [len(g) for g in groups]
  means = [sum(g) / len(g) for g in groups]
  varis = [sum((x - m) ** 2 for x in g) / (n - 1) for g, m, n in zip(groups, means, ns)]
  k = len(groups)
  w = [n / v for n, v in zip(ns, varis)]
  sw = sum(w)
  gm = sum(wi * mi for wi, mi in zip(w, means)) / sw
  numer = sum(wi * (mi - gm) ** 2 for wi, mi in zip(w, means)) / (k - 1)
  lam = sum((1.0 - wi / sw) ** 2 / (ni - 1) for wi, ni in zip(w, ns))
  denom = 1.0 + (2.0 * (k - 2) / (k * k - 1)) * lam
  return numer / denom, (k * k - 1) / (3.0 * lam)

def ols_golden(rows, y):
  """Normal-equation OLS solved by Gaussian elimination (independent of pipeline.py)."""
  p = len(rows[0])
  A = [[sum(r[i] * r[j] for r in rows) for j in range(p)] for i in range(p)]
  b = [sum(r[i] * yv for r, yv in zip(rows, y)) for i in range(p)]
  M = [row[:] + [b[i]] for i, row in enumerate(A)]
  for col in range(p):
    piv = max(range(col, p), key=lambda r: abs(M[r][col]))
    M[col], M[piv] = M[piv], M[col]
    M[col] = [v / M[col][col] for v in M[col]]
    for r in range(p):
      if r != col and M[r][col] != 0.0:
        M[r] = [rv - M[r][col] * cv for rv, cv in zip(M[r], M[col])]
  return [M[i][p] for i in range(p)]

def scenario_a(tmp):
  d = Path(tmp) / "a"
  d.mkdir(parents=True)
  db = d / "measure.db"
  con = sqlite3.connect(str(db))
  con.executescript("""
  CREATE TABLE readings (lot_id TEXT, volt REAL);
  CREATE TABLE lots (lot_id TEXT, group_name TEXT);
  """)
  reads = [("S-01", 1.0), ("S-02", 1.5), ("S-03", 2.5), ("S-04", 3.0), ("S-05", 3.5),
    ("S-06", 2.0), ("S-06", 2.4), ("S-04", 3.0), ("S-07", 4.0), ("S-08", None),
    ("S-09", "N/A"), ("S-10", 5.0), ("S-12", 6.0)]
  lots = [("S-01", "G1"), ("S-02", "G1"), ("S-03", "G1"), ("S-04", "G2"), ("S-05", "G2"),
    ("S-06", "G2"), ("S-07", "G3"), ("S-08", "G3"), ("S-09", "G3"), ("S-04", "G2"),
    ("S-11", "G4"), ("S-12", "G2"), ("S-12", "G5")]
  con.executemany("INSERT INTO readings VALUES (?,?)", reads)
  con.executemany("INSERT INTO lots VALUES (?,?)", lots)
  con.commit()
  con.close()
  (d / "task.md").write_text("对 readings（lot_id, volt，单位 V）与 lots（lot_id, group_name）对齐，"
    "根据 group_name 分组，统计 volt，换算为 mV。\n", encoding="utf-8")
  (d / "case.json").write_text(json.dumps({"case_id": "selftest_a"}, ensure_ascii=False), encoding="utf-8")
  # exclude policy (default)
  p1 = run_pipe(["--case", "case.json", "--out", "out1"], d)
  check("A: exit code 0 (exclude)", p1.returncode == 0, p1.stderr[-300:])
  r1 = load_json(d / "out1" / "result.json")
  check("A: status ok/partial", r1["status"] in ("ok", "partial"), r1["status"])
  check("A: chart honestly null or real", (r1["chart"] is None) or Path(d / "out1" / r1["chart"]).is_file())
  clean = csv_rows(d / "out1" / "clean.csv")
  got = sorted((r[0], r[1], float(r[2])) for r in clean[1:])
  exp = sorted([("S-01", "G1", 1000.0), ("S-02", "G1", 1500.0), ("S-03", "G1", 2500.0),
    ("S-04", "G2", 3000.0), ("S-05", "G2", 3500.0), ("S-07", "G3", 4000.0)])
  check("A: clean rows match golden (V->mV, dedup, exclusions)", len(got) == len(exp) and
    all(a[0] == b[0] and a[1] == b[1] and close(a[2], b[2], 1e-9) for a, b in zip(got, exp)), got)
  summ = csv_rows(d / "out1" / "summary.csv")
  gold = {"G1": (3, 5000.0 / 3, None), "G2": (2, 3250.0, None), "G3": (1, 4000.0, None)}
  exp_sd = {"G1": 763.7626158259733, "G2": 353.55339059327373, "G3": None}
  ok = [r[0] for r in summ[1:]] == ["G1", "G2", "G3"]
  for r in summ[1:]:
    n, m, sd = int(r[1]), float(r[2]), (float(r[3]) if r[3] else None)
    ok = ok and n == gold[r[0]][0] and close(m, gold[r[0]][1], 1e-9)
    if exp_sd[r[0]] is None:
      ok = ok and sd is None
    else:
      ok = ok and close(sd, exp_sd[r[0]], 1e-9)
  check("A: summary n/mean/sd match golden", ok, summ)
  a1 = load_json(d / "out1" / "audit.json")
  check("A: audit records repeats/conflicts/unmatched", a1["unmatched"]["main_keys_without_group"] == ["S-10"]
    and a1["unmatched"]["lookup_keys_without_measurement"] == ["S-11"]
    and any(c["key"] == "S-12" for c in a1["key_checks"]["lookup"]["lookup_key_conflicts"]), a1.get("unmatched"))
  # average policy
  p2 = run_pipe(["--case", "case.json", "--out", "out2", "--repeat-policy", "average"], d)
  check("A: exit code 0 (average)", p2.returncode == 0, p2.stderr[-300:])
  summ2 = csv_rows(d / "out2" / "summary.csv")
  rows2 = {r[0]: r for r in summ2[1:]}
  ok = close(rows2["G2"][2], 2900.0, 1e-9) and int(rows2["G2"][1]) == 3 and close(rows2["G2"][3], 655.7438524302, 1e-9)
  ok = ok and close(rows2["G1"][2], 5000.0 / 3, 1e-9) and int(rows2["G1"][1]) == 3
  check("A: average policy per-key means match golden", ok, summ2)
  a2 = load_json(d / "out2" / "audit.json")
  rep = a2["repeat_policy"]["aggregated_repeats"]
  check("A: average records within-key SD", any(r["key"] == "S-06" and r["measurements"] == 2 for r in rep), rep)
  # determinism: byte-identical core outputs across separate runs
  p3 = run_pipe(["--case", "case.json", "--out", "out3"], d)
  same = all((d / "out1" / f).read_bytes() == (d / "out3" / f).read_bytes()
    for f in ("clean.csv", "summary.csv", "audit.json", "report.md", "result.json"))
  check("A: re-run core outputs byte-identical", p3.returncode == 0 and same)

def scenario_b1(tmp):
  d = Path(tmp) / "b1"
  d.mkdir(parents=True)
  lines = ["试样编号;反应釜;电压_mV;温度_°C",
    "W-01;α釜;10,5;23,2", "W-02;α釜;10,7;23,4", "W-03;α釜;10,3;",
    "W-04;β釜;12,1;25,0", "W-05;β釜;12,3;25,2", "W-06;β釜;12,5;25,4",
    "W-07;γ釜;14,2;27,1", "W-08;γ釜;14,4;27,3", "W-07;γ釜;14,2;27,1",
    "W-09;;15,0;29,0", "W-10;γ釜;abc;27,9"]
  (d / "data.csv").write_text("\n".join(lines) + "\n", encoding="gb18030", newline="")
  contract = {"clean_table": "data/clean.csv", "stats": {"type": "path", "value": "data/summary.csv"},
    "report_doc": "report.md", "plot": "figure.png", "audit_json": "evidence/audit.json",
    "script": "code/pipeline.py", "run_log": "logs/run.json", "bogus_unknown_key": "x.csv",
    "status": {"value": "complete"}}
  (d / "case.json").write_text(json.dumps({"case_id": "selftest_b1", "output_contract": contract},
    ensure_ascii=False), encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  check("B1: exit code 0", p.returncode == 0, p.stderr[-300:])
  r = load_json(d / "out" / "result.json")
  check("B1: raw contract keys mirrored", r.get("clean_table") == "data/clean.csv"
    and r.get("stats") == "data/summary.csv" and r.get("audit_json") == "evidence/audit.json"
    and r.get("run_log") == "logs/run.json" and r.get("script") == "code/pipeline.py", r)
  check("B1: unknown contract key not silently ignored", r.get("bogus_unknown_key") is None
    and any("bogus_unknown_key" in w for w in r.get("warnings", [])), r.get("warnings"))
  summ = csv_rows(d / "out" / "data" / "summary.csv")
  rows = {r[0]: r for r in summ[1:]}
  gold = {"α釜": (3, 10.5, 0.2), "β釜": (3, 12.3, 0.2), "γ釜": (2, 14.3, 0.14142135623730951)}
  ok = set(rows) == set(gold)
  for g, (n, m, sd) in gold.items():
    row = rows.get(g)
    ok = ok and row and int(row[1]) == n and close(row[2], m, 1e-9) and close(row[3], sd, 1e-9)
  check("B1: group stats match golden (decimal comma, GB18030)", ok, summ)
  a = load_json(d / "out" / "evidence" / "audit.json")
  check("B1: ID-like column excluded from group detection", a["analysis_schema"]["group"] == "反应釜"
    and "试样编号" in a["analysis_schema"].get("id_like_columns", []), a["analysis_schema"])
  w = a.get("welch")
  F, df2 = welch_anova_golden([[10.5, 10.7, 10.3], [12.1, 12.3, 12.5], [14.2, 14.4]])
  check("B1: Welch ANOVA F/df2 match independent golden", w and close(w["F"], F, 1e-9)
    and close(w["df2"], df2, 1e-9), (w, F, df2))
  rep = Path(d / "out" / "report.md").read_text(encoding="utf-8")
  check("B1: report carries environment summary", "Python" in rep and "matplotlib" in rep, rep[:200])
  check("B1: clean.csv format note recorded", "decimal commas" in json.dumps(a, ensure_ascii=False), a.get("clean_csv_format"))

def scenario_b2(tmp):
  d = Path(tmp) / "b2"
  d.mkdir(parents=True)
  db = d / "材料.db"
  con = sqlite3.connect(str(db))
  con.execute("CREATE TABLE 材料表 (样本 TEXT, 温度 REAL, 浓度 REAL, 产率 REAL)")
  data = [("M-01", 20.0, 1.0, 10.2), ("M-02", 21.0, 1.6, 10.8), ("M-03", 22.0, 2.0, 11.6),
    ("M-04", 23.0, 2.8, 12.0), ("M-05", 24.0, 3.0, 13.1)]
  con.executemany("INSERT INTO 材料表 VALUES (?,?,?,?)", data)
  con.commit()
  con.close()
  (d / "case.json").write_text(json.dumps({"case_id": "selftest_b2"}, ensure_ascii=False), encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out", "--target", "产率"], d)
  check("B2: exit code 0", p.returncode == 0, p.stderr[-300:])
  a = load_json(d / "out" / "audit.json")
  check("B2: ID-like column not picked as group (5-row table)", a["analysis_schema"]["group"] is None
    and a["analysis_schema"].get("id_like_columns") == ["样本"], a["analysis_schema"])
  reg = a.get("regression")
  X = [[1.0, r[1], r[2]] for r in data]
  y = [r[3] for r in data]
  beta = ols_golden(X, y)
  ok = reg and not reg.get("singular")
  for t, b in zip(reg.get("terms", []), beta):
    ok = ok and close(t["coef"], b, 1e-9)
  check("B2: OLS coefficients match independent golden", ok, (reg, beta))
  summ = csv_rows(d / "out" / "summary.csv")
  cols = {r[0]: r for r in summ[1:]}
  m, sd = mean_sd([r[1] for r in data])
  check("B2: column-level stats for all numeric columns", set(cols) == {"温度", "浓度", "产率"}
    and close(cols["温度"][2], m, 1e-9) and close(cols["温度"][3], sd, 1e-9), summ)
  lim = " ".join(load_json(d / "out" / "result.json")["limitations"])
  check("B2: ID exclusion stated in limitations", "样本" in lim and "ID" in lim, lim[:300])

def scenario_c(tmp):
  # C1: invalid (truncated) case.json must still produce a valid failed result.json
  d = Path(tmp) / "c1"
  d.mkdir(parents=True)
  (d / "case.json").write_text('{"case_id": "broken", "output_contract": {', encoding="utf-8")
  (d / "data.csv").write_text("g,v\nA,1\nB,2\n", encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  rj = d / "out" / "result.json"
  ok = p.returncode == 1 and rj.is_file()
  r = load_json(rj) if ok else {}
  check("C1: invalid case.json -> exit 1 + valid result.json", ok and r.get("status") == "failed"
    and r.get("case_id") == "broken" and any("invalid case.json" in e for e in r.get("errors", []))
    and all(r.get(k) is None for k in ("cleaned", "summary", "report", "chart"))
    and all(r.get(k) is None or (d / "out" / r[k]).is_file() for k in ("code", "audit", "log"))
    and "Traceback" not in p.stderr, (p.returncode, r, p.stderr[-200:]))
  # C2: two equally-scoring candidate group columns -> needs_config, no silent guess
  d = Path(tmp) / "c2"
  d.mkdir(parents=True)
  (d / "data.csv").write_text("label1,label2,val\na,a,1\na,b,2\nb,a,3\nb,b,4\na,a,5\n", encoding="utf-8")
  (d / "case.json").write_text('{"case_id": "tie"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  tmpl = load_json(d / "out" / "config_template.json") if (d / "out" / "config_template.json").is_file() else {}
  check("C2: tied group columns -> needs_config + template", p.returncode == 2 and r.get("status") == "needs_config"
    and sorted(tmpl.get("group", [])) == ["label1", "label2"]
    and any(c.get("samples") for c in tmpl.get("candidates", []))
    and all(r.get(k) is None for k in ("cleaned", "summary", "report", "chart")), (p.returncode, r.get("status"), tmpl))
  # C3: configured --group column that does not exist
  d = Path(tmp) / "c3"
  d.mkdir(parents=True)
  (d / "data.csv").write_text("g,v\nA,1\nB,2\nA,3\n", encoding="utf-8")
  (d / "case.json").write_text('{"case_id": "badgroup"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out", "--group", "nonexistent"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C3: clear message for missing configured group column", p.returncode == 1
    and r.get("status") == "failed"
    and any("configured group column not found: nonexistent (available: g, v)" in e for e in r.get("errors", [])), r.get("errors"))
  # C4: empty CSV (header only)
  d = Path(tmp) / "c4"
  d.mkdir(parents=True)
  (d / "data.csv").write_text("g,v\n", encoding="utf-8")
  (d / "case.json").write_text('{"case_id": "empty"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C4: empty CSV -> failed with valid result.json", p.returncode == 1 and r.get("status") == "failed", r)
  # C5: corrupt SQLite file
  d = Path(tmp) / "c5"
  d.mkdir(parents=True)
  (d / "bad.db").write_bytes(b"this is definitely not a sqlite database" * 10)
  (d / "case.json").write_text('{"case_id": "corrupt"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C5: corrupt SQLite -> failed with valid result.json", p.returncode == 1
    and r.get("status") == "failed" and "Traceback" not in p.stderr, (p.returncode, r.get("status")))
  # C6: no data file at all
  d = Path(tmp) / "c6"
  d.mkdir(parents=True)
  (d / "case.json").write_text('{"case_id": "nodata"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C6: no input data -> failed with valid result.json", p.returncode == 1 and r.get("status") == "failed", r)
  # C7: stub matplotlib whose use() raises AttributeError -> honest degradation
  d = Path(tmp) / "c7"
  (d / "stub").mkdir(parents=True)
  (d / "stub" / "matplotlib.py").write_text(
    "def use(*a, **k):\n    raise AttributeError('stub boom')\n", encoding="utf-8")
  (d / "data.csv").write_text("g,v\nA,1\nA,2\nB,3\nB,4\n", encoding="utf-8")
  (d / "case.json").write_text('{"case_id": "stubmpl"}', encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d, env_extra={"PYTHONPATH": str(d / "stub")})
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C7: stub matplotlib raising AttributeError -> partial, chart null", p.returncode == 0
    and r.get("status") == "partial" and r.get("chart") is None
    and (d / "out" / "clean.csv").is_file() and "Traceback" not in p.stderr, (p.returncode, r.get("status")))
  # C8: task text names a group column that does not exist -> needs_config, no heuristic substitute
  d = Path(tmp) / "c8"
  d.mkdir(parents=True)
  (d / "data.csv").write_text("g,v\nA,1\nA,2\nB,3\nB,4\n", encoding="utf-8")
  (d / "case.json").write_text('{"case_id": "grpmissing"}', encoding="utf-8")
  (d / "task.md").write_text("根据 reactor 分组统计。\n", encoding="utf-8")
  p = run_pipe(["--case", "case.json", "--out", "out"], d)
  r = load_json(d / "out" / "result.json") if (d / "out" / "result.json").is_file() else {}
  check("C8: task-named missing group column -> needs_config (no silent substitute)", p.returncode == 2
    and r.get("status") == "needs_config" and any("reactor" in e for e in r.get("errors", [])), (p.returncode, r.get("errors")))

def main():
  if not PIPELINE.is_file():
    print("pipeline.py not found next to selftest.py", file=sys.stderr)
    return 2
  before = dir_sha256(HERE)
  tmp = tempfile.mkdtemp(prefix="d4_selftest_")
  try:
    scenario_a(tmp)
    scenario_b1(tmp)
    scenario_b2(tmp)
    scenario_c(tmp)
  finally:
    shutil.rmtree(tmp, ignore_errors=True)
  after = dir_sha256(HERE)
  check("skill directory unchanged (sha256) and no __pycache__", before == after
    and not any("__pycache__" in k or k.endswith(".pyc") for k in after),
    [k for k in after if "__pycache__" in k or k.endswith(".pyc")] or [k for k in after if before.get(k) != after.get(k)])
  failed = [r for r in RESULTS if not r["passed"]]
  print("\n%d/%d checks passed" % (len(RESULTS) - len(failed), len(RESULTS)))
  if failed:
    print("FAILED: " + ", ".join(r["name"] for r in failed))
    return 1
  return 0

if __name__ == "__main__":
  sys.exit(main())
