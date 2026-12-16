#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D4 dual-mode multi-step scientific data analysis (single file, stdlib core).

Mode A - two-table SQLite key alignment: task-text first schema resolution
(config > task text > structure scoring with confidence gating, never guessing),
exact-duplicate removal, conflicting-key exclusion, a strict 1:1 inner join,
exact Decimal unit conversion and per-group n/mean/sample SD.
Mode B - single-table analysis (CSV/TSV or a read-only SQLite table): profile,
auditable cleaning without imputation, group statistics with Welch tests,
Pearson correlation, optional Householder-QR OLS regression and an independent
re-check of every number from the written clean.csv.
Column selection never guesses: ID-like high-cardinality columns (nearly one
distinct value per row) are never auto-picked as group columns, and a near-tie
between the top two candidate group/value columns raises needs_config with a
config_template listing real sample values. An unreadable or invalid case.json
degrades to an empty case with a recorded error, so a valid result.json is
always written. matplotlib>=3.5 is optional (chart only); without it all
tables, audits and reports are still written and the status degrades honestly.
Exit codes: 0 ok/partial, 1 failed, 2 needs_config.
"""
import sys
sys.dont_write_bytecode = True
import argparse, codecs, csv, hashlib, json, math, os, re, shutil, sqlite3, time
from collections import OrderedDict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path
VERSION = "3.2.0"
SIG = 10
TIE_MARGIN = 0.25  # score gap below which candidate columns count as tied (refuse to guess)
ID_UNIQUE_RATIO = 0.8  # columns with >= 80% unique non-empty values are treated as ID-like
CONTRACT_KEYS = ("report", "chart", "cleaned", "summary", "audit", "code", "log")
DEFAULT_PATHS = OrderedDict((("report", "report.md"), ("chart", "figure.png"),
  ("cleaned", "clean.csv"), ("summary", "summary.csv"), ("audit", "audit.json"), ("code", "pipeline.py"), ("log", "run.json")))
# Canonical contract roles and accepted key aliases (raw contract keys are mirrored into result.json).
CONTRACT_ALIASES = {}
for _canon, _aliases in {
  "cleaned": ("cleaned", "clean", "clean_data", "clean_table", "cleaned_table", "clean_csv"),
  "summary": ("summary", "summary_table", "summary_csv", "stats"),
  "report": ("report", "report_md", "report_doc", "markdown_report"),
  "chart": ("chart", "figure", "plot", "figure_png", "plots"),
  "audit": ("audit", "audit_json", "evidence", "row_audit"),
  "code": ("code", "script", "pipeline", "replay_script"),
  "log": ("log", "run_log", "execution_log"),
}.items():
  for _a in _aliases:
    CONTRACT_ALIASES[_a] = _canon
CONTRACT_META_KEYS = ("status", "success_status")  # non-path contract keys, never treated as file roles
DEFAULT_STATUS_WORDS = {"ok": "ok", "partial": "partial", "failed": "failed", "needs_config": "needs_config"}
DEFAULT_CONFIG = {"db_name": None, "main_table": None, "lookup_table": None, "key": None,
  "lookup_key": None, "value": None, "lot": None, "source_unit": None, "target_unit": None, "conversion_factor": None, "clean_columns": None, "summary_columns": None,
  "value_label": None, "lot_order": None, "table": None, "group": None, "target": None, "delimiter": None, "encoding": None, "repeat_policy": "exclude"}
MATPLOTLIB_HINT = 'matplotlib not installed; chart skipped. Install with: pip install "matplotlib>=3.5"'
class PipelineError(Exception):
  """Honest hard failure: status becomes failed (exit 1)."""
class NeedsConfig(PipelineError):
  """Ambiguity that must not be guessed: status needs_config (exit 2)."""
  def __init__(self, message, template=None):
    PipelineError.__init__(self, message)
    self.template = template
def sha256_file(path):
  h = hashlib.sha256()
  with open(path, "rb") as fh:
    for chunk in iter(lambda: fh.read(1 << 20), b""): h.update(chunk)
  return h.hexdigest()
def is_null(v):
  return v is None or (isinstance(v, str) and v.strip() == "")
def to_decimal(v):
  """Return (Decimal, None) or (None, reason); never strips unit text."""
  if is_null(v): return None, "missing"
  if isinstance(v, bool): return None, "bool_type"
  if isinstance(v, int): return Decimal(v), None
  if isinstance(v, float): return (Decimal(str(v)), None) if math.isfinite(v) else (None, "non_finite")
  s = str(v).strip()
  s2 = s.replace(",", ".") if ("," in s and "." not in s) else s
  if not re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", s2): return None, "non_numeric"
  try: d = Decimal(s2)
  except InvalidOperation: return None, "non_numeric"
  return (d, None) if d.is_finite() else (None, "non_finite")
def fmt_sig(d, sig=SIG):
  """Plain decimal string with `sig` significant digits (half-even)."""
  d = Decimal(d)
  if d == 0: return "0." + "0" * (sig - 1)
  return format(d.quantize(Decimal(1).scaleb(d.adjusted() - (sig - 1)), rounding=ROUND_HALF_EVEN), "f")
def fmt_num(x, sig=SIG):
  return "" if x is None else fmt_sig(Decimal(str(x)), sig)
def quote_ident(name):
  return '"' + str(name).replace('"', '""') + '"'
def sql_literal(s):
  return "'" + str(s).replace("'", "''") + "'"
def read_json(path):
  with open(path, "r", encoding="utf-8-sig") as fh:
    return json.load(fh)
def read_text(path):
  raw = Path(path).read_bytes()
  for enc in ("utf-8-sig", "gb18030", "latin-1"):
    try: return raw.decode(enc)
    except UnicodeDecodeError:
      pass
  return raw.decode("utf-8", errors="replace")
def write_json(path, obj):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  with open(path, "w", encoding="utf-8", newline="\n") as fh:
    json.dump(obj, fh, ensure_ascii=False, indent=2, default=str)
    fh.write("\n")
def write_text(path, text):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(text, encoding="utf-8", newline="\n")
def scrub_paths(text, roots):
  """Replace absolute path roots with their basename so no host path leaks
  into result.json / audit.json / run.json / report.md."""
  s = str(text)
  for r in roots:
    try:
      rp = str(Path(r).resolve())
    except Exception:
      continue
    if rp and rp != "/":
      s = s.replace(rp + os.sep, "").replace(rp, Path(r).name)
  return s
def write_csv_rows(path, header, rows):
  path = Path(path)
  path.parent.mkdir(parents=True, exist_ok=True)
  with open(path, "w", encoding="utf-8", newline="") as fh:
    w = csv.writer(fh, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
def read_csv_dicts(path):
  with open(path, encoding="utf-8", newline="") as fh:
    return list(csv.DictReader(fh))
def natural_key(value):
  return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in re.split(r"(\d+)", str(value)) if p != "")
def load_matplotlib():
  try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    return plt, None
  except ImportError as exc:
    if "matplotlib" in str(exc): return None, MATPLOTLIB_HINT
    return None, "matplotlib import failed: %s: %s" % (type(exc).__name__, exc)
  except Exception as exc: return None, "matplotlib import failed: %s: %s" % (type(exc).__name__, exc)
def md_table(header, rows):
  out = ["| " + " | ".join(str(h) for h in header) + " |", "|" + "|".join("-" * max(3, len(str(h)) + 2) for h in header) + "|"]
  out += ["| " + " | ".join("" if v is None else str(v) for v in r) + " |" for r in rows]
  return out
def render_report(title, sections):
  lines = ["# " + title, ""]
  for head, body in sections: lines += ["## " + head, ""] + ([body] if isinstance(body, str) else body) + [""]
  return "\n".join(lines) + "\n"
def env_summary():
  """One-line generation environment summary for report headers (re-run stable)."""
  try:
    plt, _reason = load_matplotlib()
    if plt is not None:
      import matplotlib
      mpl = "matplotlib %s" % matplotlib.__version__
    else:
      mpl = "matplotlib not available (chart degrades honestly)"
  except Exception:
    mpl = "matplotlib not available (chart degrades honestly)"
  return "Python %s; %s" % (sys.version.split()[0], mpl)
# units
_SI_BASE = {"A": "current", "V": "voltage", "W": "power", "g": "mass", "m": "length", "Pa": "pressure", "N": "force", "J": "energy", "s": "time"}
UNIT_DIM, UNIT_FACTOR = {}, {}
for _base, _dim in _SI_BASE.items():
  UNIT_DIM[_base], UNIT_FACTOR[_base] = _dim, Decimal(1)
  for _pre, _mult in (("k", "1000"), ("m", "0.001"), ("u", "0.000001"), ("M", "1000000"), ("G", "1000000000")):
    UNIT_DIM[_pre + _base] = _dim
    UNIT_FACTOR[_pre + _base] = Decimal(_mult)
UNIT_DIM.update({"µA": "current", "μA": "current", "µs": "time"})
UNIT_FACTOR.update({"µA": Decimal("0.000001"), "μA": Decimal("0.000001"), "µs": Decimal("0.000001"), "cm": Decimal("0.01")})
QUANTITY_BASE = {"volt": "V", "voltage": "V", "potential": "V", "ampere": "A", "current": "A", "power": "W", "watt": "W", "mass": "g", "weight": "g", "length": "m", "distance": "m",
  "pressure": "Pa", "stress": "MPa", "strength": "MPa", "force": "N", "energy": "J", "work": "J", "time": "s", "duration": "s"}
def infer_unit_from_column(name):
  toks = [t for t in re.split(r"[_\-\s]+", str(name)) if t]
  for t in reversed(toks):
    if t in UNIT_FACTOR: return t
  for t in reversed(toks):
    if QUANTITY_BASE.get(t.casefold()): return QUANTITY_BASE[t.casefold()]
  return ""
TARGET_UNIT_PATTERNS = [ r"(?:换算|转换|统一|convert(?:ed)?|in\s+units?\s+of)\s*(?:为|成|到|至|to|into)?\s*[（(]?\s*([A-Za-zµμ]+)", r"单位\s*(?:为|是|[:：])?\s*[（(]?\s*([A-Za-zµμ]+)"]
UNIT_WORD_BLACKLIST = {"csv", "json", "png", "sqlite", "md", "sql", "tsv"}
def infer_target_unit(task_text, cfg):
  if cfg.get("target_unit"): return str(cfg["target_unit"])
  for pat in TARGET_UNIT_PATTERNS:
    m = re.search(pat, task_text or "", re.I)
    if m and m.group(1).casefold() not in UNIT_WORD_BLACKLIST: return m.group(1)
  return ""
def compute_conversion(source_unit, target_unit, cfg):
  """Return (Decimal factor or None, note). None means: do not guess."""
  if cfg.get("conversion_factor") is not None:
    return Decimal(str(cfg["conversion_factor"])), "configured conversion_factor"
  if not target_unit: return Decimal(1), "no target unit requested; values kept in source units"
  if not source_unit: return None, "source unit could not be inferred but target unit %r is requested" % target_unit
  if source_unit == target_unit: return Decimal(1), "source and target units identical"
  if source_unit in UNIT_FACTOR and target_unit in UNIT_FACTOR:
    if UNIT_DIM[source_unit] == UNIT_DIM[target_unit]:
      return (UNIT_FACTOR[source_unit] / UNIT_FACTOR[target_unit], "SI-prefix conversion (%s -> %s)" % (source_unit, target_unit))
    return None, "incompatible unit dimensions (%s vs %s); refusing to guess a factor" % (source_unit, target_unit)
  return None, "unknown unit pair (%s -> %s); refusing to guess a factor" % (source_unit, target_unit)
# contract / status words
def contract_value(spec):
  if isinstance(spec, str): return spec
  if isinstance(spec, dict):
    v = spec.get("value", spec.get("path"))
    return v if isinstance(v, str) else None
  return None
def safe_rel(v):
  return (isinstance(v, str) and v and not os.path.isabs(v) and ".." not in v.replace("\\", "/").split("/"))
def resolve_contract(case):
  """Return (paths, raw_map, unmapped).
  raw_map maps each raw contract key to its canonical role; unmapped lists contract
  keys that map to no role and are never silently ignored (null + warning)."""
  paths = OrderedDict(DEFAULT_PATHS)
  raw_map, unmapped = OrderedDict(), []
  canon_paths = {}
  contract = case.get("output_contract")
  if isinstance(contract, dict):
    for k, spec in contract.items():
      if k in CONTRACT_META_KEYS: continue
      canon = CONTRACT_ALIASES.get(str(k).strip())
      if canon is None:
        unmapped.append(str(k))
        continue
      raw_map[str(k)] = canon
      v = contract_value(spec)
      if safe_rel(v):
        if canon in canon_paths and canon_paths[canon] is not None and canon_paths[canon] != v:
          raise PipelineError("output_contract keys map to role %r with different paths (%r vs %r)" % (canon, canon_paths[canon], v))
        paths[canon] = v
        canon_paths[canon] = v
    if len(set(paths.values())) != len(paths):
      raise PipelineError("output_contract paths collide: %r" % list(paths.values()))
  return paths, raw_map, unmapped
def resolve_status_words(case):
  words = dict(DEFAULT_STATUS_WORDS)
  sw = case.get("status_words")
  if isinstance(sw, dict): words.update({k: str(v) for k, v in sw.items() if k in words})
  contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
  for spec in (contract.get("status"), case.get("success_status")):
    v = contract_value(spec)
    if v:
      words["ok"] = str(v)
      break
  return words
# task text parsing (table mentions like "cell_readouts（probe, volt，单位 V）")
TABLE_MENTION_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*[（(]\s*([^（）()]{3,200})\s*[）)]")
UNIT_NOTE_RE = re.compile(r"^(?:单位|unit|units)\s*[:：为是]?\s*(.+?)\s*$", re.I)
COL_UNIT_RE = re.compile(r"^([A-Za-z_][\w\-\.]*)\s*[（(]\s*([^（）()，,；;]+?)\s*[）)]$")
def parse_task_mentions(text):
  mentions = []
  for m in TABLE_MENTION_RE.finditer(text or ""):
    parts = [p.strip() for p in re.split(r"[,，;；、]", m.group(2)) if p.strip()]
    cols, units = [], {}
    for p in parts:
      um, cm = UNIT_NOTE_RE.match(p), COL_UNIT_RE.match(p)
      if um: units["__table__"] = um.group(1).strip()
      elif cm:
        cols.append(cm.group(1))
        units[cm.group(1)] = cm.group(2).strip()
      else: cols.append(p)
    if len(cols) >= 2: mentions.append({"name": m.group(1), "columns": cols, "units": units})
  return mentions
def match_table(name, tables):
  n = str(name).casefold()
  for t in tables:
    if str(t).casefold() == n or n in str(t).casefold() or str(t).casefold() in n: return t
  return None
def parse_csv_columns(task_text, csv_name):
  """Parse a `file.csv 列为 a,b,c` style column list.
  The capture never crosses a Chinese/Latin sentence separator, tokens are stripped
  of quotes/backticks/trailing punctuation, and invalid fragments (empty or
  containing sentence separators) are dropped, so headers stay 100% clean."""
  m = re.search(re.escape(csv_name) + r"\s*(?:的)?\s*(?:列|columns?|表头)?\s*(?:为|是|[:：])?\s*([^\n；;。]+)", task_text or "")
  if not m: return None
  parts = []
  for p in re.split(r"[,，、]", m.group(1)):
    tok = p.strip().strip("`\"'").strip()
    tok = tok.rstrip(".,，。；;：:、").strip().strip("`\"'").strip()
    if not tok: continue
    tok = re.split(r"\s+", tok)[0].strip("`\"'").rstrip(".,；;：:")
    if not tok or any(ch in tok for ch in "。；;：:"): continue  # invalid captured fragment
    parts.append(tok)
  return parts if len(parts) >= 2 else None
GROUP_BY_PATTERNS = [
  re.compile(r"(?:按照|依|依据|根据|以|对|按)\s*[「『\"'`\[\(]?\s*([\w\-\.]+)\s*[」』\"'`\]\)]?\s*(?:来\s*|进行\s*)?分组"),
  re.compile(r"\b(?:group(?:ed)?\s+by|summar(?:y|ise|ized?)?\s+by|by)\s+[\"'`\[\(]?\s*([\w\-\.]+)", re.I),
]
VALUE_COL_PATTERNS = [
  re.compile(r"(?:统计|分析|计算|求|测量|目标列|关注列|重点分析)\s*(?:的)?\s*[「『\"'`\[\(]?\s*([\w\-\.]+)\s*[」』\"'`\]\)]?"),
  re.compile(r"\b(?:outcome|analyse|analyze|statistic[s]?|summar(?:y|ise|ize))\s+(?:of\s+|for\s+)?[\"'`\[\(]?\s*([\w\-\.]+)", re.I),
]
def _task_column_hits(patterns, task_text, columns):
  """Return explicit column names mentioned by task-text patterns, keeping only
  tokens that really exist in `columns` (case-insensitive; first hit wins)."""
  cols = OrderedDict((str(c).casefold(), str(c)) for c in columns)
  hits = []
  for pat in patterns:
    for m in pat.finditer(task_text or ""):
      c = cols.get(m.group(1).strip().casefold())
      if c is not None and c not in hits: hits.append(c)
  return hits
def parse_explicit_columns(task_text, columns):
  """Unified task-text column resolution shared by mode A and mode B.
  Returns (group_columns, value_columns): explicit group/value column names that
  really exist in `columns`. Group sources: 按/以/根据 X 分组, group by X, by X,
  plus the first column of a mentioned summary.csv column list. Value sources:
  统计/分析/目标列 X, outcome X. These always outrank heuristics."""
  groups = _task_column_hits(GROUP_BY_PATTERNS, task_text, columns)
  values = _task_column_hits(VALUE_COL_PATTERNS, task_text, columns)
  summary_cols = parse_csv_columns(task_text, "summary.csv")
  if summary_cols:
    cols = {str(c).casefold(): str(c) for c in columns}
    first = cols.get(summary_cols[0].casefold())
    if first is not None and first not in groups: groups.insert(0, first)
  return groups, values
def parse_identifiers(text):
  if text is None: return None
  if isinstance(text, list): return [str(x) for x in text] or None
  return [p.strip() for p in str(text).split(",") if p.strip()] or None
# sqlite table inspection
def load_table_info(con, table):
  cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % quote_ident(table))]
  rows = con.execute("SELECT * FROM %s ORDER BY rowid" % quote_ident(table)).fetchall()
  return {"columns": cols, "rows": len(rows), "values": {c: [r[i] for r in rows] for i, c in enumerate(cols)}}
def numeric_fraction(ti, col):
  vals = [v for v in ti["values"][col] if not is_null(v)]
  return (sum(1 for v in vals if to_decimal(v)[1] is None) / len(vals)) if vals else 0.0
def unique_fraction(ti, col):
  vals = [v for v in ti["values"][col] if not is_null(v)]
  return (len({str(v) for v in vals}) / len(vals)) if vals else 0.0
def is_id_like(card, nonnull, nrows):
  """High-cardinality ID heuristic: a column with nearly one distinct value per
  non-empty row cannot form meaningful within-group repeated observations and
  is never auto-picked as a group column (explicit config/task text still wins)."""
  if nonnull <= 0: return False
  if card == nonnull: return True
  return nrows >= 4 and card >= ID_UNIQUE_RATIO * nonnull
def column_is_id_like(ti, col):
  vals = [v for v in ti["values"][col] if not is_null(v)]
  return is_id_like(len({str(v) for v in vals}), len(vals), max(1, ti["rows"]))
def sample_values(vals, limit=3):
  seen, out = set(), []
  for v in vals:
    if is_null(v): continue
    s = str(v)
    if s not in seen:
      seen.add(s)
      out.append(s)
      if len(out) >= limit: break
  return out
def refuse_column_guess(kind, cfg_key, ranked, ti=None, rows=None, columns=None):
  """Raise NeedsConfig when the top candidate columns for a role are tied
  (score gap < TIE_MARGIN): the tied columns with real sample values go into
  config_template.json instead of silently picking the first one."""
  cands = []
  for r in ranked:
    name = r["name"]
    if ti is not None and name in ti.get("values", {}):
      vals = ti["values"][name]
    elif rows is not None and columns is not None and name in columns:
      vals = [row[columns.index(name)] for row in rows]
    else:
      vals = []
    cands.append(OrderedDict([("column", name), ("score", r.get("score")), ("unique", r.get("card")), ("samples", sample_values(vals))]))
  tmpl = OrderedDict([("note", "Tied %s candidates: set %r here (or name the column in the task text) and re-run with --config <this file>." % (kind, cfg_key)),
    (cfg_key, [r["name"] for r in ranked]), ("candidates", cands)])
  raise NeedsConfig("%s is ambiguous: %r score within %.2f of each other; refusing to guess - set %r via --config or name it in the task text"
    % (kind, [r["name"] for r in ranked], TIE_MARGIN, cfg_key), tmpl)
def pick_value_col(ti, exclude, cols=None):
  """Best numeric value column (unit suffix and fractional values score higher).
  A near-tie between the top two candidates raises needs_config, never a guess."""
  ranked = []
  for c in (ti["columns"] if cols is None else cols):
    if c == exclude or numeric_fraction(ti, c) < 0.8: continue
    score = 2.0 if infer_unit_from_column(c) else 0.0
    vals = [v for v in ti["values"][c] if not is_null(v)]
    if any((isinstance(v, float) and not float(v).is_integer()) or (isinstance(v, str) and ("." in v or "," in v)) for v in vals):
      score += 1.0
    ranked.append({"name": c, "score": score + 0.5, "card": len({str(v) for v in vals})})
  ranked.sort(key=lambda r: (-r["score"], natural_key(r["name"])))
  if not ranked: return None
  if len(ranked) > 1 and (ranked[0]["score"] - ranked[1]["score"]) < TIE_MARGIN:
    refuse_column_guess("value column", "value", ranked[:2], ti=ti)
  return ranked[0]
def pick_group_col(ti, exclude, cols=None):
  """Best group column: ID-like high-cardinality columns are never auto-picked
  and a near-tie between the top two candidates raises needs_config."""
  rows = max(1, ti["rows"])
  ranked = []
  for c in (ti["columns"] if cols is None else cols):
    if c == exclude: continue
    vals = [v for v in ti["values"][c] if not is_null(v)]
    card, nonnull = len({str(v) for v in vals}), len(vals)
    if is_id_like(card, nonnull, rows): continue
    score = 0.0
    if 1 <= card <= max(20, rows // 2) or (card and rows <= 4):
      score = 1.5 if numeric_fraction(ti, c) <= 0.5 else (0.75 if card > 1 else 0.0)
    if score > 0: ranked.append({"name": c, "score": score, "card": card})
  ranked.sort(key=lambda r: (-r["score"], r["card"], natural_key(r["name"])))
  if not ranked: return None
  if len(ranked) > 1 and (ranked[0]["score"] - ranked[1]["score"]) < TIE_MARGIN:
    refuse_column_guess("group column", "lot", ranked[:2], ti=ti)
  return ranked[0]
def best_key_pair(ta, tb):
  best = None
  for ca in ta["columns"]:
    va = {str(v) for v in ta["values"][ca] if not is_null(v)}
    if not va or len(va) > 2000: continue
    for cb in tb["columns"]:
      vb = {str(v) for v in tb["values"][cb] if not is_null(v)}
      inter = len(va & vb) if vb else 0
      if inter:
        same = 1 if str(ca).casefold() == str(cb).casefold() else 0
        cand = (inter + 100 * same, inter, str(ca), str(cb))
        if best is None or cand[:2] > best[:2]: best = cand
  return None if best is None else (best[1], best[2], best[3])
def config_template(info, main=None, look=None):
  tmpl = {"note": "Fill these fields and re-run with --config <this file>.", "main_table": main, "lookup_table": look, "table": None, "key": None,
    "lookup_key": None, "value": None, "lot": None, "source_unit": None, "target_unit": None, "conversion_factor": None, "tables": {
      t: {"columns": ti["columns"], "rows": ti["rows"], "samples": {c: [str(v) for v in ti["values"][c] if not is_null(v)][:3] for c in ti["columns"]}} for t, ti in info.items()}}
  return tmpl
def schema_from_task(info, mentions, task_text=""):
  """Task-first resolution: explicit table roles/columns/units in the text.
  Explicitly named group/value columns from the task text (按 X 分组 / group by X /
  统计 X / outcome X, plus the first summary.csv column) outrank all heuristics."""
  if len(mentions) < 2: return None
  pairs = []
  for mn in mentions:
    t = match_table(mn["name"], list(info))
    if t and t not in [p[0] for p in pairs]: pairs.append((t, mn))
  if len(pairs) != 2: return None
  def uscore(mn):
    return ((3 if mn["units"].get("__table__") else 0) + sum( 1 for c in mn["columns"] if mn["units"].get(c) or infer_unit_from_column(c)))
  a, b = pairs
  if uscore(a[1]) == uscore(b[1]): return None
  (main_t, mm), (look_t, lm) = (a, b) if uscore(a[1]) > uscore(b[1]) else (b, a)
  mcols = [c for c in mm["columns"] if c in info[main_t]["columns"]] or info[main_t]["columns"]
  lcols = [c for c in lm["columns"] if c in info[look_t]["columns"]] or info[look_t]["columns"]
  best = best_key_pair({"columns": mcols, "values": {c: info[main_t]["values"][c] for c in mcols}}, {"columns": lcols, "values": {c: info[look_t]["values"][c] for c in lcols}})
  if best is None: return None
  key, look_key = best[1], best[2]
  all_cols = mcols + [c for c in lcols if c not in mcols]
  explicit_groups, explicit_values = parse_explicit_columns(task_text, all_cols)
  value = next((c for c in explicit_values if c in mcols and c != key), None)
  if value is None:
    unit_cols = [c for c in mcols if c != key and (mm["units"].get(c) or infer_unit_from_column(c))]
    if len(unit_cols) > 1:
      refuse_column_guess("value column", "value", [{"name": c, "score": 2.5,
        "card": len({str(v) for v in info[main_t]["values"][c] if not is_null(v)})} for c in unit_cols], ti=info[main_t])
    value = unit_cols[0] if unit_cols else None
  if value is None:
    numeric = [c for c in mcols if c != key and numeric_fraction(info[main_t], c) >= 0.8]
    if numeric:
      picked = pick_value_col(info[main_t], key, numeric)
      value = picked["name"] if picked else None
    if value is None:
      value = next((c for c in mcols if c != key), None)
  if value is None: return None
  group = next((c for c in explicit_groups if c in lcols and c != look_key), None)
  if group is None:
    picked_g = pick_group_col(info[look_t], look_key, lcols)
    group = picked_g["name"] if picked_g else next((c for c in lcols if c != look_key and not column_is_id_like(info[look_t], c)), None)
  if group is None: return None
  return {"main_table": main_t, "lookup_table": look_t, "key": key, "lookup_key": look_key, "value": value, "lot": group,
    "source_unit": mm["units"].get(value) or mm["units"].get("__table__") or infer_unit_from_column(value) or "",
    "resolution": "task_text", "confidence": 5.0, "explicit_group": group in explicit_groups, "explicit_value": value in explicit_values}
def schema_from_structure(info, task_text=""):
  """Data-feature scoring fallback with confidence gating (never guesses).
  Explicitly named task-text group/value columns still outrank the scoring."""
  t0, t1 = list(info)[:2]
  all_cols = info[t0]["columns"] + [c for c in info[t1]["columns"] if c not in info[t0]["columns"]]
  explicit_groups, explicit_values = parse_explicit_columns(task_text, all_cols)
  cands = []
  for main, look in ((t0, t1), (t1, t0)):
    pair = best_key_pair(info[main], info[look])
    if pair is None: continue
    overlap, key, look_key = pair
    ev = next((c for c in explicit_values if c in info[main]["columns"] and c != key), None)
    eg = next((c for c in explicit_groups if c in info[look]["columns"] and c != look_key), None)
    v = ({"name": ev, "score": 2.5} if ev is not None else pick_value_col(info[main], key))
    g = ({"name": eg, "score": 2.5, "card": len({str(x) for x in info[look]["values"][eg] if not is_null(x)})} if eg is not None else pick_group_col(info[look], look_key))
    if v is None or g is None: continue
    score = v["score"] + g["score"] + (0.5 if unique_fraction(info[main], key) > 0.9 else 0.0) + min(overlap, 50) / 100.0
    if v["name"] in explicit_values or g["name"] in explicit_groups: score += 5.0
    cands.append({"main_table": main, "lookup_table": look, "key": key, "lookup_key": look_key, "value": v["name"], "lot": g["name"], "source_unit": infer_unit_from_column(v["name"]),
      "score": round(score, 3), "resolution": "structure", "confidence": round(score, 3),
      "explicit_group": g["name"] in explicit_groups, "explicit_value": v["name"] in explicit_values})
  if not cands:
    raise NeedsConfig("no overlapping key column pair between the two tables; pass --config key/lookup_key", config_template(info))
  cands.sort(key=lambda c: -c["score"])
  best = cands[0]
  margin = (best["score"] - cands[1]["score"]) if len(cands) > 1 else 99.0
  if best["score"] < 2.0 or margin < 1.0:
    raise NeedsConfig("two-table orientation is ambiguous (best score %.2f, margin %.2f); refusing to guess - pass --config"
             % (best["score"], margin), config_template(info, best["main_table"], best["lookup_table"]))
  return best
def detect_two_table(con, cfg, task_text):
  tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') " "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
  if not tables: raise PipelineError("SQLite database has no tables")
  info = OrderedDict((t, load_table_info(con, t)) for t in tables)
  explicit_groups, explicit_values = parse_explicit_columns(task_text, [c for t in info for c in info[t]["columns"]])
  main_t, look_t = cfg.get("main_table"), cfg.get("lookup_table")
  if main_t and look_t:
    for t in (main_t, look_t):
      if t not in info: raise PipelineError("configured table not found: %s (available: %s)" % (t, ", ".join(tables)))
    key, look_key = cfg.get("key"), cfg.get("lookup_key")
    if not (key and look_key):
      pair = best_key_pair(info[main_t], info[look_t])
      if pair is None:
        raise NeedsConfig("no overlapping key columns between %s and %s; pass --config key/lookup_key" % (main_t, look_t), config_template(info, main_t, look_t))
      key, look_key = pair[1], pair[2]
    value = cfg.get("value") or next((c for c in explicit_values if c in info[main_t]["columns"] and c != key), None) \
        or (pick_value_col(info[main_t], key) or {}).get("name")
    lot = cfg.get("lot") or next((c for c in explicit_groups if c in info[look_t]["columns"] and c != look_key), None) \
        or (pick_group_col(info[look_t], look_key) or {}).get("name")
    for t, c, role in ((main_t, key, "key"), (main_t, value, "value"), (look_t, look_key, "lookup key"), (look_t, lot, "group")):
      if c is None:
        raise PipelineError("no usable %s column found in table %s (available: %s); pass --config to name it" % (role, t, ", ".join(info[t]["columns"])))
      if c not in info[t]["columns"]:
        raise PipelineError("configured %s column not found: %s (table %s, available: %s)" % (role, c, t, ", ".join(info[t]["columns"])))
    schema = {"main_table": main_t, "lookup_table": look_t, "key": key, "lookup_key": look_key, "value": value, "lot": lot, "resolution": "config", "confidence": 99.0,
      "explicit_group": lot in explicit_groups, "explicit_value": value in explicit_values}
  elif len(tables) == 2:
    if all(info[t]["rows"] == 0 for t in tables): raise PipelineError("both tables are empty: %s" % ", ".join(tables))
    schema = schema_from_task(info, parse_task_mentions(task_text), task_text)
    if schema is None: schema = schema_from_structure(info, task_text)
  else:
    raise NeedsConfig("database has %d tables (%s); pass --config main_table/lookup_table for alignment "
             "or --table for single-table analysis" % (len(tables), ", ".join(tables)), config_template(info))
  schema["info"] = info
  return schema
# statistics
def percentile(sorted_xs, q):
  """Linear interpolation percentile (numpy 'linear' method)."""
  if not sorted_xs: return None
  if len(sorted_xs) == 1: return sorted_xs[0]
  pos = (len(sorted_xs) - 1) * q
  lo, hi = math.floor(pos), math.ceil(pos)
  return sorted_xs[lo] if lo == hi else sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)
def group_stats_decimals(xs):
  """n / mean / sample SD / median / min / max / IQR for a list of Decimals."""
  out = {"n": len(xs), "mean": None, "sd": None, "median": None, "min": None, "max": None, "iqr": None}
  if not xs: return out
  out["min"], out["max"] = min(xs), max(xs)
  out["mean"] = sum(xs, Decimal(0)) / len(xs)
  if len(xs) >= 2:
    fmean = float(out["mean"])
    out["sd"] = math.sqrt(sum((float(x) - fmean) ** 2 for x in xs) / (len(xs) - 1))
  fs = sorted(float(x) for x in xs)
  out["median"] = Decimal(str(percentile(fs, 0.5)))
  out["iqr"] = Decimal(str(percentile(fs, 0.75) - percentile(fs, 0.25)))
  return out
def _betacf(a, b, x):
  MAXIT, EPS, FPMIN = 200, 3e-14, 1e-300
  qab, qap, qam = a + b, a + 1.0, a - 1.0
  c, d = 1.0, 1.0 - qab * x / qap
  if abs(d) < FPMIN: d = FPMIN
  d, h = 1.0 / d, 1.0 / d
  for m in range(1, MAXIT + 1):
    m2 = 2 * m
    for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)), -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
      d = 1.0 + aa * d
      if abs(d) < FPMIN: d = FPMIN
      c = 1.0 + aa / c
      if abs(c) < FPMIN: c = FPMIN
      d = 1.0 / d
      h *= d * c
    if abs(d - 1.0) < EPS: break
  return h
def reg_inc_beta(a, b, x):
  """Regularized incomplete beta I_x(a, b)."""
  if x <= 0.0: return 0.0
  if x >= 1.0: return 1.0
  front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
  if x < (a + 1.0) / (a + b + 2.0): return front * _betacf(a, b, x) / a
  return 1.0 - front * _betacf(b, a, 1.0 - x) / b
def t_two_sided_p(t, df):
  return reg_inc_beta(df / 2.0, 0.5, df / (df + t * t)) if df > 0 else None
def f_upper_p(f, df1, df2):
  if df1 <= 0 or df2 <= 0 or f <= 0: return None
  return reg_inc_beta(df2 / 2.0, df1 / 2.0, df2 / (df2 + df1 * f))
def welch_test(groups):
  """Welch t (2 groups) or Welch one-way ANOVA F (k groups); report only."""
  groups = [g for g in groups if len(g) >= 2]
  if len(groups) < 2: return None
  ns = [len(g) for g in groups]
  means = [sum(g) / len(g) for g in groups]
  varis = [sum((x - m) ** 2 for x in g) / (n - 1) for g, m, n in zip(groups, means, ns)]
  if len(groups) == 2:
    n1, n2, v1, v2 = ns[0], ns[1], varis[0], varis[1]
    se2 = v1 / n1 + v2 / n2
    if se2 <= 0: return None
    t = (means[0] - means[1]) / math.sqrt(se2)
    df = se2 ** 2 / ((v1 / n1) ** 2 / (n1 - 1) + (v2 / n2) ** 2 / (n2 - 1))
    return {"test": "welch_t", "t": t, "df": df, "p": t_two_sided_p(t, df), "groups": 2, "note": "two-sided Welch t test; report only, no causal claim"}
  k = len(groups)
  w = [n / v for n, v in zip(ns, varis) if v > 0]
  if len(w) != k: return None
  sw = sum(w)
  gm = sum(wi * mi for wi, mi in zip(w, means)) / sw
  numer = sum(wi * (mi - gm) ** 2 for wi, mi in zip(w, means)) / (k - 1)
  # Exact R stats::oneway.test formula: lambda uses the weight SUM sw (not sw/k).
  lam = sum((1.0 - wi / sw) ** 2 / (ni - 1) for wi, ni in zip(w, ns))
  if lam <= 0: return None
  denom_f = 1.0 + (2.0 * (k - 2) / (k * k - 1)) * lam
  f = numer / denom_f
  df1 = k - 1
  df2 = (k * k - 1) / (3.0 * lam)
  return {"test": "welch_anova", "F": f, "df1": df1, "df2": df2, "p": f_upper_p(f, df1, df2),
      "groups": k, "note": "Welch one-way ANOVA (heteroscedasticity-robust); report only, no causal claim"}
def pearson_r(xs, ys):
  n = len(xs)
  if n < 3: return None, None
  mx, my = sum(xs) / n, sum(ys) / n
  sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
  sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
  if sxx <= 0 or syy <= 0: return None, None
  r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
  if n >= 4 and abs(r) < 1.0:
    t = r * math.sqrt((n - 2) / (1 - r * r))
    return r, t_two_sided_p(t, n - 2)
  return r, None
def gauss_jordan_inverse(m):
  p = len(m)
  a = [list(m[i]) + [1.0 if i == j else 0.0 for j in range(p)] for i in range(p)]
  for col in range(p):
    piv = max(range(col, p), key=lambda r: abs(a[r][col]))
    if abs(a[piv][col]) < 1e-14: return None
    a[col], a[piv] = a[piv], a[col]
    a[col] = [v / a[col][col] for v in a[col]]
    for r in range(p):
      if r != col and a[r][col] != 0.0: a[r] = [rv - a[r][col] * cv for rv, cv in zip(a[r], a[col])]
  return [row[p:] for row in a]
def ols_qr(X, y):
  """Householder QR least squares. Returns (beta, inverse of X'X, rank)."""
  n, p = len(X), len(X[0])
  R, b = [row[:] for row in X], list(y)
  for k in range(p):
    sigma = math.sqrt(sum(R[i][k] ** 2 for i in range(k, n)))
    if sigma == 0.0: continue
    v = [0.0] * n
    v[k] = R[k][k] + (sigma if R[k][k] < 0 else -sigma)
    for i in range(k + 1, n): v[i] = R[i][k]
    v2 = sum(t * t for t in v)
    if v2 == 0.0: continue
    for j in range(k, p):
      f = 2.0 * sum(v[i] * R[i][j] for i in range(k, n)) / v2
      for i in range(k, n): R[i][j] -= f * v[i]
    f = 2.0 * sum(v[i] * b[i] for i in range(k, n)) / v2
    for i in range(k, n): b[i] -= f * v[i]
  beta, rank = [0.0] * p, 0
  for i in range(p - 1, -1, -1):
    if abs(R[i][i]) >= 1e-12:
      beta[i] = (b[i] - sum(R[i][j] * beta[j] for j in range(i + 1, p))) / R[i][i]
      rank += 1
  xtx = [[sum(X[r][i] * X[r][j] for r in range(n)) for j in range(p)] for i in range(p)]
  return beta, gauss_jordan_inverse(xtx), rank
def regression_summary(X, y, names):
  n, p = len(X), len(X[0])
  if n <= p + 1: return None
  beta, inv, rank = ols_qr(X, y)
  if beta is None or inv is None or rank < p:
    return {"singular": True, "n": n, "predictors": list(names), "note": "design matrix is rank-deficient; coefficients not reported"}
  yhat = [sum(bv * xv for bv, xv in zip(beta, row)) for row in X]
  rss = sum((yi - hi) ** 2 for yi, hi in zip(y, yhat))
  tss = sum((yi - sum(y) / n) ** 2 for yi in y)
  sigma2 = rss / (n - p)
  r2 = 1.0 - rss / tss if tss > 0 else None
  terms = [{"term": name, "coef": beta[j], "se": math.sqrt(sigma2 * inv[j][j])} for j, name in enumerate(["(intercept)"] + list(names))]
  for t in terms:
    t["t"] = t["coef"] / t["se"] if t["se"] > 0 else None
    t["p"] = t_two_sided_p(t["t"], n - p) if t["t"] is not None else None
  return {"n": n, "predictors": list(names), "r_squared": r2, "adj_r_squared": (1.0 - (1.0 - r2) * (n - 1) / (n - p) if r2 is not None else None),
      "residual_se": math.sqrt(sigma2), "residual_df": n - p, "terms": terms, "method": "Householder QR least squares", "note": "OLS association report only, no causal claim"}
# run context
class Run(object):
  def __init__(self, case, out_dir, cfg, cid, script):
    self.case, self.cfg, self.cid = case, cfg, str(cid)
    self.out = Path(out_dir)
    self.out.mkdir(parents=True, exist_ok=True)
    self.paths, self.raw_contract, self.unmapped_contract = resolve_contract(case)
    self.words = resolve_status_words(case)
    self.status, self.template, self.chart_ok = "partial", None, False
    self.errors, self.limitations, self.warnings, self.checks, self.events = [], [], [], [], []
    self.audit, self.script = OrderedDict(), script
    self.roots = [Path(script).resolve().parent, Path(out_dir).resolve()]
    self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    self.t0 = time.time()
    self.audit["case_id"] = self.cid
    self.audit["config"] = OrderedDict((k, v) for k, v in sorted(cfg.items()) if v is not None)
    try:
      cp = self.out / self.paths["code"]
      cp.parent.mkdir(parents=True, exist_ok=True)
      if Path(script).resolve() != cp.resolve(): shutil.copyfile(script, cp)
    except OSError as exc: self.errors.append(scrub_paths("code copy failed: %s" % exc, self.roots))
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    for k in self.unmapped_contract:
      v = contract_value(contract.get(k))
      note = ("output_contract key %r%s maps to no supported output role (supported aliases: %s); "
            "this contract item is left unsatisfied and reported as null in result.json."
            % (k, (" (requested path %r)" % v) if v else "", ", ".join(sorted(set(CONTRACT_ALIASES)))))
      self.warnings.append(note)
      self.limitations.append("Unmet output_contract item: " + note)
  def ev(self, msg):
    msg = scrub_paths(msg, self.roots)
    self.events.append(str(msg))
    print("[%6.2fs] %s" % (time.time() - self.t0, msg), file=sys.stderr)
  def check(self, name, ok):
    self.checks.append({"name": name, "status": "pass" if ok is True else ("fail" if ok is False else "skipped")})
  def fail(self, exc):
    self.status = "failed"
    msg = scrub_paths("%s: %s" % (type(exc).__name__, exc), self.roots)
    self.errors.append(msg)
    self.limitations.append("Pipeline failed honestly: %s" % msg)
    self.ev("error: %s" % msg)
  def fail_needs_config(self, exc):
    self.status, self.template = "needs_config", getattr(exc, "template", None) or {}
    msg = scrub_paths(str(exc), self.roots)
    self.errors.append(msg)
    self.limitations.append("Configuration needed before any output is trusted: %s" % msg)
    self.ev("needs config: %s" % exc)
def finalize(run):
  if run.status == "ok" and not run.limitations:
    run.limitations.append("Descriptive statistics only; no causal inference, weighting or imputation.")
  if not run.limitations: run.limitations.append("No further limitations recorded.")
  run.audit["status"], run.audit["checks"] = run.status, run.checks
  run.audit["limitations"], run.audit["errors"] = list(run.limitations), list(run.errors)
  if run.warnings: run.audit["warnings"] = list(run.warnings)
  write_json(run.out / run.paths["audit"], run.audit)
  if run.template is not None: write_json(run.out / "config_template.json", run.template)
  result = OrderedDict()
  result["case_id"] = run.cid
  result["status"] = run.words.get(run.status, run.status)
  result["limitations"] = list(run.limitations)
  if run.warnings: result["warnings"] = list(run.warnings)
  for k in CONTRACT_KEYS:
    p = run.out / run.paths[k]
    result[k] = run.paths[k] if (p.is_file() and (k != "chart" or run.chart_ok)) else None
  if run.errors:
    result["errors"] = list(run.errors)
  log = OrderedDict()
  log["case_id"], log["status"] = run.cid, run.words.get(run.status, run.status)
  log["started"] = run.started
  log["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
  log["elapsed_sec"], log["python"] = round(time.time() - run.t0, 3), sys.version.split()[0]
  log["matplotlib"] = None
  plt, _ = load_matplotlib()
  if plt is not None:
    import matplotlib
    log["matplotlib"] = matplotlib.__version__
  log["events"], log["errors"] = list(run.events), list(run.errors)
  log["outputs"] = {k: (os.path.getsize(run.out / v) if (run.out / v).is_file() else None) for k, v in run.paths.items()}
  write_json(run.out / run.paths["log"], log)
  result["log"] = run.paths["log"]
  for raw, canon in run.raw_contract.items():  # mirror raw contract key names at top level
    result[raw] = result.get(canon)
  for k in run.unmapped_contract:  # unknown contract keys are never silently ignored
    result[k] = None
  if run.template is not None: result["config_template"] = "config_template.json"
  result["script_version"] = VERSION
  result["inputs"] = run.audit.get("input") or {}
  write_json(run.out / "result.json", result)
  return result
def write_sql_file(run, statements):
  write_text(run.out / "sqlite_queries.sql", "-- D4 actual SQL executed by pipeline.py\n" + "".join("-- %s\n%s;\n\n" % (n, s) for n, s in statements.items()))
def group_figure(run, labels, means, sds, ns, ylabel, xlabel, title):
  """Shared bar chart (mean +/- sample SD). Returns (ok, reason).
  Any matplotlib/import/render/save error is caught and degrades honestly to
  (False, reason) - the pipeline never crashes on the figure path."""
  try:
    plt, reason = load_matplotlib()
    if plt is None: return False, reason
    if not labels: return False, "no groups to plot"
    if not (len(labels) == len(means) == len(sds) == len(ns)):
      return False, "figure data lists are not parallel (labels/means/sds/n)"
    fig_path = run.out / run.paths["chart"]
    fig_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(max(4.0, 1.4 * len(labels) + 2.0), 4.4), dpi=120)
    x = list(range(len(labels)))
    ax.bar(x, means, yerr=sds, capsize=6, color="#4C78A8", ecolor="#222222")
    for i in x: ax.text(i, means[i] + sds[i], "n=%d" % ns[i], ha="center", va="bottom", fontsize=9)
    ax.set_xticks(x, [str(l) for l in labels])
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title, fontsize=10)
    if len(labels) == 1: ax.margins(x=0.3)
    fig.tight_layout()
    fig.savefig(fig_path)
    plt.close(fig)
    return (fig_path.is_file() and fig_path.stat().st_size > 0), None
  except Exception as exc:
    return False, "figure rendering failed: %s: %s" % (type(exc).__name__, exc)
def recompute_group_rows(clean_path, group_label, value_label, summary_rows):
  """Re-derive (n, mean, sd) from the written clean.csv; True when all match."""
  rec = OrderedDict()
  for r in read_csv_dicts(clean_path):
    d = to_decimal(r.get(value_label))[0]
    if str(r.get(group_label, "")).strip() and d is not None: rec.setdefault(r[group_label], []).append(d)
  ok = True
  for g, n, mean_s, sd_s in summary_rows:
    xs = rec.get(g, [])
    if len(xs) != n:
      ok = False
      continue
    if xs and mean_s:
      m = float(sum(xs, Decimal(0)) / len(xs))
      if abs(m - float(mean_s)) > 1e-6 * max(1.0, abs(m)): ok = False
      if len(xs) >= 2 and sd_s:
        sd = math.sqrt(sum((float(x) - m) ** 2 for x in xs) / (len(xs) - 1))
        if abs(sd - float(sd_s)) > 1e-6 * max(1.0, abs(sd)): ok = False
  return ok
# mode A: two-table SQLite alignment
def duplicate_groups(con, table, key_col, conflict_col=None):
  """Exact duplicates, null keys and multi-row keys for one table.
  With conflict_col, a key only counts as conflicting when it maps to several
  distinct conflict_col values (e.g. a lookup key mapping to several groups)."""
  cur = con.execute("SELECT rowid, * FROM %s ORDER BY rowid" % quote_ident(table))
  cols = [d[0] for d in cur.description][1:]
  rows, k_i = cur.fetchall(), cols.index(key_col)
  sigs = OrderedDict()
  for r in rows: sigs.setdefault(tuple(r[1:]), []).append(r[0])
  dups = [{"table": table, "key": sig[k_i], "rows": rids, "kept_rowid": rids[0], "dropped_rowids": rids[1:], "kind": "identical_duplicate"} for sig, rids in sigs.items() if len(rids) > 1]
  by_key = OrderedDict()
  for sig in sigs:
    if sig[k_i] is not None: by_key.setdefault(str(sig[k_i]), []).append(sig)
  v_i = cols.index(conflict_col) if conflict_col is not None and conflict_col in cols else None
  conflicts = [{"table": table, "key": k, "distinct_rows": len(v)} for k, v in by_key.items()
         if len(v) > 1 and (v_i is None or len({str(s[v_i]) for s in v}) > 1)]
  return {"dups": dups, "conflicts": conflicts, "null_keys": sum(1 for r in rows if is_null(r[1 + k_i]))}
def resolve_clean_labels(task_text, cfg, key_col, group_col, unit_label, value_col):
  labels = parse_identifiers(cfg.get("clean_columns")) or parse_csv_columns(task_text, "clean.csv")
  if not labels or len(labels) != 3 or len(set(map(str, labels))) < 3:
    labels = [key_col, group_col, unit_label or value_col]
  return [str(x) for x in labels]
def resolve_summary_labels(task_text, cfg, group_col):
  labels = parse_identifiers(cfg.get("summary_columns")) or parse_csv_columns(task_text, "summary.csv")
  if not labels or len(labels) < 3: labels = [group_col, "n", "mean", "sd"]
  labels = [str(x) for x in labels]
  idx = {"group": 0, "n": 1, "mean": 2, "sd": 3}
  for i, lab in enumerate(labels):
    l = lab.casefold()
    if l in ("n", "count", "n_valid", "n_used"): idx["n"] = i
    elif "mean" in l or "均值" in l: idx["mean"] = i
    elif "sd" in l or "std" in l or "标准差" in l: idx["sd"] = i
  if len(set(idx.values())) < 4 or max(idx.values()) >= len(labels):
    labels, idx = [group_col, "n", "mean", "sd"], {"group": 0, "n": 1, "mean": 2, "sd": 3}
  return {"labels": labels, "idx": idx}
def place_summary_row(s_schema, s):
  vals = [None] * len(s_schema["labels"])
  idx = s_schema["idx"]
  vals[idx["group"]], vals[idx["n"]] = s["group"], s["n"]
  vals[idx["mean"]], vals[idx["sd"]] = s["mean_str"], s["sd_str"]
  return vals
def run_mode_a(run, db_path, task_text):
 cfg, audit, out = run.cfg, run.audit, run.out
 audit["mode"] = "two_table_alignment"
 if not os.path.isfile(db_path):
  raise PipelineError("SQLite database not found: %s" % db_path)
 snap = out / "input_snapshot.sqlite"
 if Path(db_path).resolve() != snap.resolve():
  shutil.copyfile(db_path, snap)
 audit["input"] = {"file": Path(db_path).name, "sha256": sha256_file(db_path), "kind": "sqlite"}
 run.ev("opened SQLite read-only: %s" % Path(db_path).name)
 con = sqlite3.connect("file:%s?mode=ro" % Path(db_path).resolve().as_posix(), uri=True)
 try:
  schema = detect_two_table(con, cfg, task_text)
  info = schema.pop("info")
  main_t, look_t = schema["main_table"], schema["lookup_table"]
  for t in (main_t, look_t):
    if info[t]["rows"] == 0:
      raise PipelineError("table %s is empty (0 rows); empty tables are a hard failure (exit 1)" % t)
  key_col, look_key = schema["key"], schema["lookup_key"]
  value_col, lot_col = schema["value"], schema["lot"]
  audit["tables"] = OrderedDict((t, {"columns": info[t]["columns"], "rows": info[t]["rows"]}) for t in info)
  audit["schema"] = {k: schema[k] for k in ("main_table", "lookup_table", "key", "lookup_key", "value", "lot", "resolution", "confidence", "explicit_group", "explicit_value")}
  run.ev("schema resolved via %s" % schema["resolution"])
  policy = str(cfg.get("repeat_policy") or "exclude").strip().lower()
  if policy not in ("exclude", "average"): policy = "exclude"
  audit["repeat_policy"] = {"policy": policy}
  main_dup = duplicate_groups(con, main_t, key_col)
  look_dup = duplicate_groups(con, look_t, look_key, lot_col)
  main_repeats = [dict(r, kind="measurement_repeat") for r in main_dup["conflicts"]]
  look_conflicts = [dict(r, kind="lookup_key_conflict") for r in look_dup["conflicts"]]
  main_conf = [r["key"] for r in main_repeats] if policy == "exclude" else []
  look_conf = [c["key"] for c in look_conflicts]
  sqls = OrderedDict()
  for label, t in (("main", main_t), ("lookup", look_t)):
   sqls["%s_raw_count" % label] = "SELECT COUNT(*) FROM %s" % quote_ident(t)
   sqls["%s_unique_count" % label] = "SELECT COUNT(*) FROM (SELECT DISTINCT * FROM %s)" % quote_ident(t)
   audit["%s_raw" % t] = con.execute(sqls["%s_raw_count" % label]).fetchone()[0]
   audit["%s_unique" % t] = con.execute(sqls["%s_unique_count" % label]).fetchone()[0]
  audit["duplicates"] = {"main": main_dup["dups"], "lookup": look_dup["dups"]}
  audit["key_checks"] = {"main": {"key": key_col, "null_keys": main_dup["null_keys"], "measurement_repeats": main_repeats},
             "lookup": {"key": look_key, "null_keys": look_dup["null_keys"], "lookup_key_conflicts": look_conflicts}}
  if policy == "exclude" and main_conf:
    run.limitations.append("Main-table keys with repeated measurements excluded from the strict 1:1 join (repeat_policy=exclude): %r" % main_conf)
  if policy == "average" and main_repeats:
    run.limitations.append("%d main-table key(s) with repeated measurements are aggregated to per-key means (repeat_policy=average)." % len(main_repeats))
  if look_conf:
    run.limitations.append("Lookup keys mapping to several groups excluded from the join: %r" % look_conf)
  if policy == "exclude" and main_repeats:
    repeat_rows = sum(r["distinct_rows"] for r in main_repeats)
    total_unique = audit["%s_unique" % main_t]
    excluded_ratio = (repeat_rows / total_unique) if total_unique else 1.0
    audit["repeat_policy"].update({"excluded_repeat_rows": repeat_rows, "excluded_ratio": round(excluded_ratio, 4)})
    if excluded_ratio > 0.3:
      run.limitations.append("%.1f%% of distinct main-table rows are excluded because their keys carry repeated measurements "
        "(excluded_ratio=%.3f); re-run with --repeat-policy average to aggregate repeated measurements per key."
        % (100.0 * excluded_ratio, excluded_ratio))
  for t, dup in ((main_t, main_dup), (look_t, look_dup)):
   if dup["dups"]:
    run.limitations.append("%d exact duplicate group(s) removed from %s (rowids recorded)." % (len(dup["dups"]), t))
  run.ev("dedup and key uniqueness checked")
  cond_m = ["m.%s IS NOT NULL" % quote_ident(key_col)] + ["m.%s <> %s" % (quote_ident(key_col), sql_literal(k)) for k in main_conf]
  cond_r = ["r.%s IS NOT NULL" % quote_ident(look_key)] + ["r.%s <> %s" % (quote_ident(look_key), sql_literal(k)) for k in look_conf]
  join_sql = ("WITH main_unique AS (SELECT DISTINCT * FROM %s), lookup_unique AS (SELECT DISTINCT %s, %s FROM %s) "
        "SELECT m.%s AS key_value, r.%s AS group_value, m.%s AS raw_value FROM main_unique AS m "
        "INNER JOIN lookup_unique AS r ON m.%s = r.%s WHERE %s AND %s ORDER BY r.%s, m.%s"
        % (quote_ident(main_t), quote_ident(look_key), quote_ident(lot_col), quote_ident(look_t), quote_ident(key_col), quote_ident(lot_col), quote_ident(value_col),
         quote_ident(key_col), quote_ident(look_key), " AND ".join(cond_m), " AND ".join(cond_r), quote_ident(lot_col), quote_ident(key_col)))
  sqls["join"] = join_sql
  write_sql_file(run, sqls)
  audit["sql"], audit["sql_statements"] = join_sql, sqls
  joined = con.execute(join_sql).fetchall()
  audit["joined"] = len(joined)
  main_keys = {str(r[0]) for r in con.execute("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL"
        % (quote_ident(key_col), quote_ident(main_t), quote_ident(key_col)))}
  look_keys = {str(r[0]) for r in con.execute("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL"
         % (quote_ident(look_key), quote_ident(look_t), quote_ident(look_key)))}
  unmatched_m, unmatched_l = sorted(main_keys - look_keys), sorted(look_keys - main_keys)
  audit["unmatched"] = {"main_keys_without_group": unmatched_m, "lookup_keys_without_measurement": unmatched_l}
  for msg, keys in (("Main-table keys with no lookup group (inner join): %r", unmatched_m), ("Lookup keys with no measurement (not joined): %r", unmatched_l)):
   if keys:
    run.limitations.append(msg % keys)
  run.ev("inner join executed: %d row(s)" % len(joined))
  source_unit = cfg.get("source_unit") or schema.get("source_unit") or infer_unit_from_column(value_col) or ""
  target_unit = infer_target_unit(task_text, cfg)
  factor, note = compute_conversion(source_unit, target_unit, cfg)
  if factor is None:
   raise NeedsConfig("unit conversion refused: %s" % note, dict(config_template(info, main_t, look_t),
          source_unit=source_unit or None, target_unit=target_unit or None, value=value_col, lot=lot_col, main_table=main_t, lookup_table=look_t))
  audit["unit_conversion"] = {"source_unit": source_unit, "target_unit": target_unit,
    "factor": float(factor), "factor_exact": format(factor, "f"), "note": note, "formula": "converted = raw * %s" % format(factor, "f")}
  if source_unit and target_unit and source_unit != target_unit:
   run.limitations.append("Values converted %s -> %s (exact Decimal factor %s)." % (source_unit, target_unit, format(factor, "f")))
  if not source_unit:
   run.limitations.append("Source unit not annotated; values kept as-is in %r." % value_col)
  if not target_unit:
   target_unit = source_unit or str(value_col)
  run.ev("unit conversion resolved (%s -> %s)" % (source_unit or "?", target_unit))
  missing_recs, type_errs, clean_recs = [], [], []
  if policy == "average":
    per_key = OrderedDict()
    for k, g, raw in joined:
      rec = per_key.setdefault(None if k is None else str(k), {"group": None if g is None else str(g), "vals": [], "errs": []})
      d, err = to_decimal(raw)
      if err == "missing": rec["errs"].append((None, "missing"))
      elif err is not None: rec["errs"].append((repr(raw), err))
      else: rec["vals"].append(d)
    repeats_aggregated = []
    for k, rec in per_key.items():
      for raw_repr, err in rec["errs"]:
        if err == "missing": missing_recs.append({"key": k, "group": rec["group"], "raw": None})
        else: type_errs.append({"key": k, "group": rec["group"], "raw": raw_repr, "error": err})
      if not rec["vals"]: continue
      convs = [d * factor for d in rec["vals"]]
      mean_dec = sum(convs, Decimal(0)) / len(convs)
      mean_str = fmt_sig(mean_dec)
      clean_recs.append({"key": k, "group": rec["group"], "value_str": mean_str, "value_dec": Decimal(mean_str)})
      if len(convs) >= 2:
        fm = float(mean_dec)
        repeats_aggregated.append({"key": k, "group": rec["group"], "measurements": len(convs),
          "within_key_sd": math.sqrt(sum((float(c) - fm) ** 2 for c in convs) / (len(convs) - 1))})
    if repeats_aggregated:
      audit["repeat_policy"]["aggregated_repeats"] = repeats_aggregated
      run.limitations.append("summary n counts aggregated keys, not raw measurements (%d key(s) averaged, within-key SD recorded)." % len(repeats_aggregated))
  else:
   for k, g, raw in joined:
    d, err = to_decimal(raw)
    if err == "missing":
     missing_recs.append({"key": None if k is None else str(k), "group": None if g is None else str(g), "raw": None})
    elif err is not None:
     type_errs.append({"key": str(k), "group": None if g is None else str(g), "raw": repr(raw), "error": err})
    else:
     conv = fmt_sig(d * factor)
     clean_recs.append({"key": str(k), "group": None if g is None else str(g), "value_str": conv, "value_dec": Decimal(conv)})
  audit["missing"], audit["missing_records"], audit["type_errors"] = len(missing_recs), missing_recs, type_errs
  for msg, n in (("%d joined row(s) with missing value excluded (no imputation).", len(missing_recs)),
         ("%d joined row(s) with non-numeric value excluded.", len(type_errs))):
   if n:
    run.limitations.append(msg % n)
  clean_labels = resolve_clean_labels(task_text, cfg, key_col, lot_col, target_unit, value_col)
  clean_recs.sort(key=lambda r: (natural_key(r["group"]), natural_key(r["key"])))
  clean_path = out / run.paths["cleaned"]
  write_csv_rows(clean_path, clean_labels, [[r["key"], r["group"], r["value_str"]] for r in clean_recs])
  audit["clean_columns"], audit["clean_rows"] = clean_labels, len(clean_recs)
  run.check("clean_csv_written_nonempty", len(clean_recs) > 0)
  bad = [row for row in csv.reader(read_text(clean_path).splitlines()) if row != clean_labels
     and (len(row) != 3 or any(c.strip() == "" for c in row) or to_decimal(row[2])[1])]
  run.check("clean_csv_no_null_or_nonnumeric_cells", not bad)
  if bad:
   run.status = "failed"
   run.limitations.append("clean.csv failed the post-write no-null verification; status forced to failed.")
  groups = OrderedDict()
  for r in clean_recs:
   groups.setdefault(r["group"], []).append(r["value_dec"])
  all_groups = sorted(set(groups) | {str(g) for _, g, _ in joined if g is not None}, key=natural_key)
  order = [str(g) for g in (cfg.get("lot_order") or [])] + [g for g in all_groups]
  summary_rows = []
  for g in order:
   st = group_stats_decimals(groups.get(g, []))
   summary_rows.append({"group": g, "n": st["n"], "mean": float(st["mean"]) if st["mean"] is not None else None, "sd": st["sd"],
     "mean_str": fmt_num(float(st["mean"])) if st["mean"] is not None else "", "sd_str": fmt_num(st["sd"]) if st["sd"] is not None else ""})
  s_schema = resolve_summary_labels(task_text, cfg, lot_col)
  write_csv_rows(out / run.paths["summary"], s_schema["labels"], [place_summary_row(s_schema, s) for s in summary_rows])
  audit["summary_columns"] = s_schema["labels"]
  audit["summary_groups"] = [{"group": s["group"], "n": s["n"], "mean": s["mean"], "sd": s["sd"]} for s in summary_rows]
  if not summary_rows or all(s["n"] == 0 for s in summary_rows):
   run.limitations.append("No usable matched values; summary carries no data groups.")
  run.ev("group statistics computed: %d group(s)" % len(summary_rows))
  recompute_ok = recompute_group_rows(clean_path, clean_labels[1], clean_labels[2], [(s["group"], s["n"], s["mean_str"], s["sd_str"]) for s in summary_rows])
  run.check("summary_recomputed_from_clean_csv", recompute_ok)
  if not recompute_ok:
   run.status = "failed"
   run.limitations.append("Recomputation from clean.csv mismatches summary.csv; status forced to failed.")
  vlab = cfg.get("value_label") or value_col
  plot_rows = [s for s in summary_rows if s["mean"] is not None]
  labels = [s["group"] for s in plot_rows]
  ok, reason = group_figure(run, labels, [s["mean"] for s in plot_rows], [s["sd"] or 0.0 for s in plot_rows],
               [s["n"] for s in plot_rows], "mean %s (%s)\nerror bar = sample SD (n-1)" % (vlab, target_unit),
               str(lot_col), "Group mean +/- sample SD of %s by %s" % (vlab, lot_col))
  run.chart_ok = ok
  if ok:
   audit["figure_data"] = {"labels": labels, "means": [s["mean"] for s in plot_rows],
               "sds": [s["sd"] or 0.0 for s in plot_rows], "n": [s["n"] for s in plot_rows], "unit": target_unit}
  else:
   audit["figure_data"], audit["figure_error"] = None, reason or "no groups to plot"
   run.limitations.append("No chart: %s. Tables/audit are complete; install matplotlib to regenerate." % audit["figure_error"])
  empty_chart_groups = [s["group"] for s in summary_rows if s["mean"] is None]
  if empty_chart_groups:
   run.limitations.append("Group(s) %r have no valid values and are not drawn in the chart." % empty_chart_groups)
  run.check("figure_nonempty", run.chart_ok)
  for s in plot_rows:
   run.check("figure_matches_summary_%s" % s["group"],
       (audit["figure_data"]["means"][labels.index(s["group"])] == s["mean"]) if run.chart_ok else None)
  if run.status != "failed":
   run.status = ("ok" if (run.chart_ok and clean_recs and summary_rows and recompute_ok) else "partial")
  excluded = ([["%s" % k, "%s.%s" % (main_t, key_col), "repeated measurement key excluded by repeat_policy=exclude"] for k in main_conf]
        + [["%s" % k, "%s.%s" % (look_t, look_key), "lookup key mapping to multiple groups"] for k in look_conf]
        + [["%s" % k, "%s.%s" % (main_t, key_col), "no matching lookup group (inner join)"] for k in unmatched_m]
        + [["%s" % k, "%s.%s" % (look_t, look_key), "no matching measurement (not joined)"] for k in unmatched_l]
        + [["%s" % m["key"], "%s.%s" % (main_t, key_col), "missing value after join (not imputed)"] for m in missing_recs]
        + [["%s" % e["key"], "%s.%s" % (main_t, key_col), "non-numeric value after join (%s)" % e["error"]] for e in type_errs])
  results_rows = [[s["group"], s["n"], s["mean_str"] or "NA", s["sd_str"] if s["n"] >= 2 else ("n/a (n=1)" if s["n"] == 1 else "NA")] for s in summary_rows]
  sections = [ ("Status and data source", [ "Status: **%s** (schema resolution: %s)." % (run.status, schema["resolution"]), "",
      "- SQLite `%s` (sha256 `%s`) read-only; tables `%s` (%d raw / %d distinct) and `%s` (%d raw / %d distinct)."
      % (Path(db_path).name, audit["input"]["sha256"], main_t, audit["%s_raw" % main_t], audit["%s_unique" % main_t],
       look_t, audit["%s_raw" % look_t], audit["%s_unique" % look_t]),
      "- Keys `%s.%s` = `%s.%s`; group `%s.%s`; joined %d; clean %d (missing %d, non-numeric %d)."
      % (main_t, key_col, look_t, look_key, look_t, lot_col, len(joined), len(clean_recs), len(missing_recs), len(type_errs)),
      "- Dedup via `SELECT DISTINCT`; lookup conflicts excluded (no many-to-many); repeat_policy=%s; no imputation; sample SD n-1 (n=1 blank)." % policy,
      "- Environment: %s." % env_summary()]),
    ("Unit conversion", [ "- `%s` as `%s` -> `%s`, exact factor `%s` (%s); no magnitude guessing."
      % (value_col, source_unit or "unannotated", target_unit, format(factor, "f"), note)]), ("Results by %s (unit %s)" % (lot_col, target_unit),
    md_table([lot_col, "n", "mean (%s)" % target_unit, "sample SD (%s)" % target_unit], results_rows)),
    ("Excluded keys", md_table(["key", "table", "reason"], excluded or [["-", "-", "none"]])),
    ("Limitations", ["- " + x for x in run.limitations]), ("Reproducibility", [
      "- Script `%s` v%s copied to the code path; log `%s`; audit `%s`; SQL in `sqlite_queries.sql`."
      % (Path(run.script).name, VERSION, run.paths["log"], run.paths["audit"]),
      "- Reproduce: `python pipeline.py --case <case.json> --out <out>`; UTF-8 comma CSV, %d significant digits." % SIG])]
  write_text(out / run.paths["report"], render_report("D4 two-table alignment report (case %s)" % run.cid, sections))
  run.ev("report written")
 finally:
  try:
   con.close()
  except Exception:
   pass

# mode B: single-table analysis
def decode_bytes(raw):
  for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
    if raw.startswith(bom): return enc, raw.decode(enc)
  for enc in ("utf-8", "gb18030"):
    try: return enc, raw.decode(enc)
    except UnicodeDecodeError:
      pass
  return "latin-1", raw.decode("latin-1")
def sniff_delimiter(text):
  lines = [l for l in text.splitlines() if l.strip()][:50]
  best = (0.0, ",")
  for d in (",", ";", "\t", "|"):
    widths = []
    for l in lines:
      try: widths.append(len(next(csv.reader([l], delimiter=d))))
      except (csv.Error, StopIteration): widths.append(0)
    modal = max(set(widths), key=widths.count) if widths else 0
    if modal >= 2:
      score = (widths.count(modal) / len(widths)) * 1000.0 + modal
      if score > best[0]: best = (score, d)
  return best[1]
def load_csv_rows(path, cfg):
  raw = Path(path).read_bytes()
  enc, text = decode_bytes(raw)
  if cfg.get("encoding"):
    try: text, enc = raw.decode(cfg["encoding"]), cfg["encoding"]
    except (UnicodeDecodeError, LookupError):
      pass
  delim = cfg.get("delimiter") or sniff_delimiter(text)
  rows = [r for r in csv.reader(text.splitlines(), delimiter=delim) if r]
  if not rows: raise PipelineError("table file %s is empty" % Path(path).name)
  header = [str(h).strip() for h in rows[0]]
  width = len(header)
  data = [[("" if c is None else str(c).strip()) for c in r] for r in rows[1:]]
  return {"columns": header, "rows": [(r + [""] * width)[:width] for r in data], "delimiter": delim, "encoding": enc}
def load_sqlite_rows(db_path, cfg):
  con = sqlite3.connect("file:%s?mode=ro" % Path(db_path).resolve().as_posix(), uri=True)
  try:
    con.execute("PRAGMA query_only=ON")
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') " "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    if not tables: raise PipelineError("SQLite database has no tables")
    table = cfg.get("table") or (tables[0] if len(tables) == 1 else None)
    if table is None:
      raise NeedsConfig("SQLite database has %d tables (%s); pass --table" % (len(tables), ", ".join(tables)), {"table": tables})
    if table not in tables: raise PipelineError("table not found: %s (available: %s)" % (table, ", ".join(tables)))
    cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % quote_ident(table))]
    rows = [[("" if v is None else v) for v in r] for r in con.execute("SELECT * FROM %s ORDER BY rowid" % quote_ident(table))]
    return {"columns": cols, "rows": rows, "table": table, "tables": tables, "sql": OrderedDict([
      ("open", "-- sqlite3 connect file:<db>?mode=ro; PRAGMA query_only=ON"), ("columns", "PRAGMA table_info(%s)" % quote_ident(table)),
      ("select", "SELECT * FROM %s ORDER BY rowid" % quote_ident(table))])}
  finally: con.close()
def profile_columns(table):
  prof = OrderedDict()
  for i, c in enumerate(table["columns"]):
    vals = [r[i] for r in table["rows"]]
    nonnull = [v for v in vals if not is_null(v)]
    numeric = sum(1 for v in nonnull if to_decimal(v)[1] is None)
    ctype = ("empty" if not nonnull else "numeric" if numeric >= 0.8 * len(nonnull) else "text" if numeric <= 0.2 * len(nonnull) else "mixed")
    prof[c] = {"type": ctype, "missing": len(vals) - len(nonnull), "unique": len({str(v) for v in nonnull}), "numeric_fraction": round(numeric / len(nonnull), 4) if nonnull else 0.0}
  return prof
def task_group_tokens(task_text):
  """Column tokens the task text names in a grouping instruction (存在与否都返回)."""
  toks = []
  for pat in GROUP_BY_PATTERNS:
    for m in pat.finditer(task_text or ""):
      t = m.group(1).strip()
      if t and t not in toks: toks.append(t)
  return toks
def detect_group_column(prof, cfg, nrows, task_text="", rows=None, columns=None):
  """Group column for mode B: config > explicit task-text instruction > heuristic.
  ID-like high-cardinality columns (nearly one distinct value per non-empty row)
  are never auto-picked; a near-tie between the top two candidates raises
  needs_config instead of guessing. Returns (group_column_or_None, id_like_columns)."""
  if cfg.get("group"): return str(cfg["group"]), []
  explicit_groups, _ = parse_explicit_columns(task_text, list(prof))
  for c in explicit_groups:
    if c in prof: return c, []
  id_like, ranked = [], []
  for c, p in prof.items():
    if p["type"] not in ("text", "mixed"): continue
    nonnull = nrows - p["missing"]
    if is_id_like(p["unique"], nonnull, nrows):
      id_like.append(c)
      continue
    if 1 < p["unique"] <= max(10, nrows // 4):
      ranked.append({"name": c, "score": 1.5 if p["type"] == "text" else 0.75, "card": p["unique"]})
  ranked.sort(key=lambda r: (-r["score"], r["card"], natural_key(r["name"])))
  if ranked and len(ranked) > 1 and (ranked[0]["score"] - ranked[1]["score"]) < TIE_MARGIN:
    refuse_column_guess("group column", "group", ranked[:2], rows=rows, columns=columns)
  return (ranked[0]["name"] if ranked else None), id_like
def decimal_series(rows, columns, col):
  i = columns.index(col)
  return [d for d in (to_decimal(r[i])[0] for r in rows) if d is not None]
def run_mode_b(run, db_path, csv_path, task_text):
  cfg, audit, out = run.cfg, run.audit, run.out
  audit["mode"] = "single_table_analysis"
  if db_path is not None:
    if not os.path.isfile(db_path): raise PipelineError("SQLite database not found: %s" % db_path)
    audit["input"] = {"file": Path(db_path).name, "sha256": sha256_file(db_path), "kind": "sqlite"}
    snap = out / "input_snapshot.sqlite"
    if Path(db_path).resolve() != snap.resolve(): shutil.copyfile(db_path, snap)
    table = load_sqlite_rows(db_path, cfg)
    audit["sqlite_table"], audit["sqlite_tables"] = table["table"], table["tables"]
    write_sql_file(run, table["sql"])
  else:
    if not os.path.isfile(csv_path): raise PipelineError("table file not found: %s" % csv_path)
    audit["input"] = {"file": Path(csv_path).name, "sha256": sha256_file(csv_path), "kind": "csv"}
    snap = out / ("input_snapshot" + Path(csv_path).suffix.lower())
    if Path(csv_path).resolve() != snap.resolve(): shutil.copyfile(csv_path, snap)
    table = load_csv_rows(csv_path, cfg)
    audit["csv_format"] = {"delimiter": repr(table["delimiter"]), "encoding": table["encoding"]}
  if not table["rows"] or not any(not is_null(c) for r in table["rows"] for c in r):
    raise PipelineError("table %r is empty (no data rows); empty tables are a hard failure (exit 1)"
      % audit["input"]["file"])
  run.ev("loaded table read-only: %s" % audit["input"]["file"])
  raw_rows, sigs, keep, dups = table["rows"], OrderedDict(), [], []
  for idx, r in enumerate(raw_rows, start=1):
    sig = tuple(str(v) for v in r)
    if sig in sigs: dups.append({"row_index": idx, "identical_to_row": sigs[sig]})
    else:
      sigs[sig] = idx
      keep.append(r)
  table["rows"] = keep
  audit["profile"] = {"rows_raw": len(raw_rows), "rows_clean": len(keep), "columns": table["columns"], "duplicate_row_indices": [d["row_index"] for d in dups]}
  if dups:
    run.limitations.append("%d exact duplicate row(s) removed (indices in audit; nothing imputed)." % len(dups))
  prof = profile_columns(table)
  audit["profile"]["columns_detail"] = prof
  missing_cells = {c: p["missing"] for c, p in prof.items() if p["missing"]}
  if missing_cells: run.limitations.append("Missing cells (never imputed): %r" % missing_cells)
  run.ev("profiled %d row(s) x %d column(s)" % (len(keep), len(table["columns"])))
  explicit_groups, explicit_values = parse_explicit_columns(task_text, table["columns"])
  group_col, id_like = detect_group_column(prof, cfg, len(keep), task_text, rows=table["rows"], columns=table["columns"])
  numeric_cols = [c for c, p in prof.items() if p["type"] in ("numeric", "mixed") and c != group_col and p["unique"] > 1]
  value_col = (next((str(cfg[k]) for k in ("value", "target") if cfg.get(k)), None)
    or next((c for c in explicit_values if c in numeric_cols), None))
  if value_col is None and numeric_cols:
    value_ranked = []
    for c in numeric_cols:
      i = table["columns"].index(c)
      vals = [r[i] for r in table["rows"] if not is_null(r[i])]
      score = 2.0 if infer_unit_from_column(c) else 0.0
      if any((isinstance(v, float) and not float(v).is_integer()) or (isinstance(v, str) and ("." in v or "," in v)) for v in vals):
        score += 1.0
      value_ranked.append({"name": c, "score": score, "card": prof[c]["unique"]})
    value_ranked.sort(key=lambda r: (-r["score"], natural_key(r["name"])))
    if group_col and len(value_ranked) > 1 and (value_ranked[0]["score"] - value_ranked[1]["score"]) < TIE_MARGIN:
      refuse_column_guess("value column", "value", value_ranked[:2], rows=table["rows"], columns=table["columns"])
    value_col = next((c for c in numeric_cols if infer_unit_from_column(c)), None) or value_ranked[0]["name"]
  target_col = str(cfg["target"]) if cfg.get("target") else None
  if target_col and target_col not in table["columns"]:
    raise PipelineError("configured target column not found: %s" % target_col)
  for role, col in (("group", group_col), ("value", value_col)):
    if col is not None and str(col) not in table["columns"]:
      raise PipelineError("configured %s column not found: %s (available: %s)" % (role, col, ", ".join(table["columns"])))
  if value_col is None:
    raise NeedsConfig("no numeric analysis column found; pass --value", {"value": table["columns"]})
  if id_like and not cfg.get("group"):
    run.limitations.append("Suspected ID-like column(s) %r excluded from group-column detection (unique values close to the row count, so no meaningful within-group repetition is possible); pass --group to force grouping." % id_like)
  gtokens = task_group_tokens(task_text)
  if gtokens and not explicit_groups:
    # The task text names a grouping column that does not exist in the table:
    # never silently substitute a heuristic group column.
    tmpl_cols = OrderedDict((c, sample_values([r[i] for r in table["rows"]])) for i, c in enumerate(table["columns"]))
    raise NeedsConfig("task text asks to group by %r but that column does not exist in the table (available: %s); refusing to substitute a heuristic group column - pass --group or fix the task text"
      % (gtokens, ", ".join(table["columns"])),
      OrderedDict([("group", [c for c, p in prof.items() if p["type"] in ("text", "mixed")]), ("columns", tmpl_cols)]))
  audit["analysis_schema"] = {"group": group_col, "value": value_col, "numeric_columns": numeric_cols, "regression_target": target_col,
    "id_like_columns": id_like,
    "group_from_task_text": bool(group_col and group_col in explicit_groups), "value_from_task_text": bool(value_col and value_col in explicit_values)}
  source_unit = cfg.get("source_unit") or infer_unit_from_column(value_col) or ""
  target_unit = infer_target_unit(task_text, cfg)
  factor = Decimal(1)
  if target_unit:
    factor, note = compute_conversion(source_unit, target_unit, cfg)
    if factor is None:
      raise NeedsConfig("unit conversion refused: %s" % note, {"source_unit": source_unit or None, "target_unit": target_unit, "value": value_col})
    audit["unit_conversion"] = {"source_unit": source_unit, "target_unit": target_unit, "factor": float(factor), "note": note}
    run.limitations.append("Values of %s converted %s -> %s (exact Decimal factor %s)." % (value_col, source_unit, target_unit, format(factor, "f")))
  vi = table["columns"].index(value_col)
  for r in table["rows"]:
    d, err = to_decimal(r[vi])
    if err is None: r[vi] = fmt_sig(d * factor)
  clean_path = out / run.paths["cleaned"]
  write_csv_rows(clean_path, table["columns"], [["" if v is None else str(v) for v in r] for r in table["rows"]])
  audit["clean_rows"] = len(table["rows"])
  audit["clean_csv_format"] = OrderedDict([("encoding", "utf-8"), ("decimal_separator", "."),
    ("note", "the analysis value column is normalized to dot-decimal strings; all other columns keep their original cell text verbatim (decimal commas and local formats are preserved, not normalized)")])
  run.check("clean_csv_written", clean_path.is_file())
  if group_col:
    gi = table["columns"].index(group_col)
    groups = OrderedDict()
    for r in table["rows"]:
      if str(r[gi]).strip(): groups.setdefault(str(r[gi]), []).append(r[vi])
    order = sorted(groups, key=natural_key)
    stats = OrderedDict((g, group_stats_decimals([d for d in (to_decimal(v)[0] for v in groups[g]) if d is not None])) for g in order)
    audit["group_stats"] = {g: {k: (float(v) if isinstance(v, Decimal) else v) for k, v in st.items()} for g, st in stats.items()}
    summary_header = [group_col, "n", "mean", "sd", "median", "min", "max", "iqr"]
    welch = welch_test([[float(x) for x in (to_decimal(v)[0] for v in groups[g]) if x is not None] for g in order if len(groups[g]) >= 2])
    audit["welch"] = welch
    if welch is None: run.limitations.append("Group comparison skipped: fewer than two groups with n>=2.")
  else:
    stats = OrderedDict((c, group_stats_decimals(decimal_series(table["rows"], table["columns"], c))) for c in numeric_cols)
    audit["column_stats"] = {c: {k: (float(v) if isinstance(v, Decimal) else v) for k, v in st.items()} for c, st in stats.items()}
    summary_header = ["column", "n", "mean", "sd", "median", "min", "max", "iqr"]
    audit["welch"] = None
    run.limitations.append("No grouping column detected; column-wise descriptive statistics reported instead.")
  # fmt_num renders None as "" - empty numeric groups never reach float(None).
  summary_rows = [[lab, st["n"], fmt_num(st["mean"]), fmt_num(st["sd"]),
          fmt_num(st["median"]), fmt_num(st["min"]), fmt_num(st["max"]),
          fmt_num(st["iqr"])] for lab, st in stats.items()]
  write_csv_rows(out / run.paths["summary"], summary_header, summary_rows)
  run.ev("summary statistics computed: %d row(s)" % len(summary_rows))
  corr = None
  if len(numeric_cols) >= 2:
    idxs = [table["columns"].index(c) for c in numeric_cols]
    r_mat, n_mat = [], []
    for i, ca in enumerate(numeric_cols):
      r_row, n_row = [], []
      for j in range(len(numeric_cols)):
        pairs = [] if i == j else [(float(a), float(b)) for a, b in ( (to_decimal(r[idxs[i]])[0], to_decimal(r[idxs[j]])[0]) for r in table["rows"]) if a is not None and b is not None]
        r_val = 1.0 if i == j else pearson_r([p[0] for p in pairs], [p[1] for p in pairs])[0]
        r_row.append(round(r_val, 6) if r_val is not None else None)
        n_row.append(len(pairs) if i != j else len(decimal_series(table["rows"], table["columns"], ca)))
      r_mat.append(r_row)
      n_mat.append(n_row)
    corr = {"columns": numeric_cols, "r": r_mat, "n": n_mat, "method": "Pearson r, pairwise complete observations"}
    audit["correlation"] = corr
  regression = None
  if target_col and len(numeric_cols) >= 2:
    pred_cols = [c for c in numeric_cols if c != target_col]
    ti, pidx = table["columns"].index(target_col), [table["columns"].index(c) for c in pred_cols]
    X, y = [], []
    for r in table["rows"]:
      dy, dp = to_decimal(r[ti]), [to_decimal(r[pi]) for pi in pidx]
      if dy[0] is not None and all(d is not None for d, _ in dp):
        X.append([1.0] + [float(d) for d, _ in dp])
        y.append(float(dy[0]))
    regression = regression_summary(X, y, pred_cols)
    if regression is None: run.limitations.append("Regression skipped: complete-case n (%d) too small." % len(y))
    audit["regression"] = regression
    if regression and not regression.get("singular"):
      run.limitations.append("OLS summary with %s as target; association only, no causal claim." % target_col)
  fig_reason, skipped_chart_groups = None, []
  if group_col:
    plot_rows = [r for r in summary_rows if r[2]]
    skipped_chart_groups = [r[0] for r in summary_rows if not r[2]]
    ok, fig_reason = group_figure(run, [r[0] for r in plot_rows], [float(r[2]) for r in plot_rows],
      [float(r[3]) if r[3] else 0.0 for r in plot_rows], [r[1] for r in plot_rows],
      "mean %s\nerror bar = sample SD (n-1)" % value_col, str(group_col), "Group mean +/- sample SD of %s" % value_col)
    run.chart_ok = ok
  elif target_col: fig_reason = "no group column: grouped bar chart needs a group column; scatter chart not attempted"
  if skipped_chart_groups:
    run.limitations.append("Group(s) %r have no valid values and are not drawn in the chart." % skipped_chart_groups)
  if not run.chart_ok:
    audit["figure_error"] = fig_reason or "no plottable structure found"
    run.limitations.append("No chart: %s. Tables/audit are complete; install matplotlib to regenerate." % audit["figure_error"])
  run.check("figure_nonempty", run.chart_ok)
  recompute_ok = True
  if group_col:
    recompute_ok = recompute_group_rows(clean_path, group_col, value_col, [(r[0], r[1], r[2], r[3]) for r in summary_rows])
  else:
    rec_cols = OrderedDict()
    for r in read_csv_dicts(clean_path):
      for c in numeric_cols:
        d = to_decimal(r[c])[0]
        if d is not None: rec_cols.setdefault(c, []).append(d)
    for row in summary_rows:
      xs = rec_cols.get(row[0], [])
      if len(xs) != row[1]: recompute_ok = False
      elif xs and row[2]:
        m = float(sum(xs, Decimal(0)) / len(xs))
        if abs(m - float(row[2])) > 1e-6 * max(1.0, abs(m)): recompute_ok = False
  run.check("summary_recomputed_from_clean_csv", recompute_ok)
  if not recompute_ok:
    run.status = "failed"
    run.limitations.append("Recomputation from clean.csv mismatches summary.csv; status forced to failed.")
  elif run.status != "failed": run.status = "ok" if run.chart_ok else "partial"
  src_note = (("SQLite table `%s` opened read-only (sha256 unchanged); SQL in `sqlite_queries.sql`." % audit.get("sqlite_table"))
        if db_path is not None else ("Table file `%s` (sha256 `%s`, delimiter %s, encoding %s)."
        % (audit["input"]["file"], audit["input"]["sha256"], repr(table.get("delimiter")), table.get("encoding"))))
  sections = [ ("Status and data source", [ "Status: **%s** (mode: single-table multi-step analysis)." % run.status, "", "- Input: %s" % src_note,
      "- Rows: %d raw, %d after exact-duplicate removal; %d column(s)." % (audit["profile"]["rows_raw"], audit["profile"]["rows_clean"], len(table["columns"])),
      "- Value column `%s`; group column `%s`; numeric columns %r." % (value_col, group_col or "(none)", numeric_cols),
      "- Duplicates removed with row indices; missing cells never imputed; clean.csv keeps all deduplicated rows.",
      "- Environment: %s." % env_summary()]),
    ("Summary statistics (unit %s, sample SD n-1)" % (target_unit or source_unit or "raw"), md_table(summary_header, summary_rows))]
  if audit.get("welch"):
    w = audit["welch"]
    key = "t" if "t" in w else "F"
    df_txt = ("%.3f" % w["df"]) if w.get("df") is not None else ("%s/%s" % (w.get("df1"), w.get("df2")))
    sections.append(("Group comparison (Welch)", ["- %s = %s, df = %s, p = %s. %s" % (
      key, ("%.6g" % w[key]) if w.get(key) is not None else "NA", df_txt, ("%.6g" % w["p"]) if w.get("p") is not None else "NA", w["note"])]))
  if corr:
    sections.append(("Pearson correlation (pairwise complete)", md_table([""] + corr["columns"],
      [[corr["columns"][i]] + [("%.4f" % v) if v is not None else "" for v in corr["r"][i]] for i in range(len(corr["columns"]))])))
  if regression and not regression.get("singular"):
    sections.append(("OLS regression on %s" % target_col, md_table(["term", "coef", "SE", "t", "p"],
      [["%s" % t["term"], "%.8g" % t["coef"], "%.8g" % t["se"], "%.4f" % t["t"] if t.get("t") is not None else "",
       "%.6g" % t["p"] if t.get("p") is not None else ""] for t in regression["terms"]]) + [ "- R^2 = %.6f, adjusted R^2 = %.6f, residual SE = %.6g on %d df (n = %d)."
      % (regression["r_squared"], regression["adj_r_squared"], regression["residual_se"], regression["residual_df"], regression["n"])]))
  sections.extend([ ("Limitations", ["- " + x for x in run.limitations]), ("Reproducibility", [ "- Script `%s` v%s copied to the code path; audit `%s`; log `%s`."
      % (Path(run.script).name, VERSION, run.paths["audit"], run.paths["log"]),
      "- Reproduce: `python pipeline.py --case <case.json> --out <out>` (add `--target <col>` for the regression).", "- UTF-8 comma CSV, %d significant digits; JSON UTF-8." % SIG])])
  write_text(out / run.paths["report"], render_report("D4 single-table analysis report (case %s)" % run.cid, sections))
  run.ev("report written")
# main
def list_sqlite_tables(db_path):
  con = sqlite3.connect("file:%s?mode=ro" % Path(db_path).resolve().as_posix(), uri=True)
  try:
    return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') " "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
  finally: con.close()
def discover_data(args, base_dir, cfg):
  if args.db:
    if not os.path.isfile(args.db): raise PipelineError("SQLite database not found: %s" % args.db)
    return args.db, None
  if args.input and Path(args.input).is_file():
    p = Path(args.input)
    if p.suffix.lower() in (".sqlite", ".db", ".sqlite3"): return str(p), None
    if p.suffix.lower() != ".json": return None, str(p)
  if args.input and not Path(args.input).exists(): raise PipelineError("--input path not found: %s" % args.input)
  dbs = sorted(f for f in base_dir.iterdir() if f.is_file() and f.suffix.lower() in (".sqlite", ".db", ".sqlite3"))
  if dbs:
    if len(dbs) == 1: return str(dbs[0]), None
    if cfg.get("db_name") in [f.name for f in dbs]: return str(next(f for f in dbs if f.name == cfg["db_name"])), None
    raise NeedsConfig("multiple SQLite files found (%s); pass --db or db_name" % ", ".join(f.name for f in dbs), {"db_name": [f.name for f in dbs]})
  csvs = sorted(f for f in base_dir.iterdir() if f.is_file() and f.suffix.lower() in (".csv", ".tsv", ".tab", ".txt"))
  if len(csvs) == 1: return None, str(csvs[0])
  if len(csvs) > 1:
    raise NeedsConfig("multiple table files found (%s); pass --input <file>" % ", ".join(f.name for f in csvs))
  return None, None
def main(argv=None):
  ap = argparse.ArgumentParser(description="D4 dual-mode multi-step scientific data analysis pipeline")
  for a, h in (("--case", "case.json path (case_id / output_contract / status words)"), ("--input", "input directory, SQLite file, CSV/TSV file or case.json"),
        ("--db", "SQLite database file"), ("--task", "task.md path (table roles / columns / units)"),
        ("--table", "single-table mode: analyse this SQLite table"),
        ("--group", "single-table mode: grouping column"), ("--value", "value column for group statistics"),
        ("--target", "single-table mode: OLS regression target column"), ("--config", "JSON file overriding schema/config"),
        ("--repeat-policy", "mode A repeated-measurement keys: exclude (strict 1:1, default) or average (per-key mean + within-key SD)"),
        ("--out", "output directory")):
    ap.add_argument(a, help=h, required=(a == "--out"), choices=(("exclude", "average") if a == "--repeat-policy" else None))
  args = ap.parse_args(argv)
  cfg = dict(DEFAULT_CONFIG)
  cfg_load_error = None
  if args.config:
    if os.path.isfile(args.config):
      try:
        cfg.update(read_json(args.config))
      except Exception as exc:
        cfg_load_error = PipelineError("config file could not be read: %s: %s" % (type(exc).__name__, exc))
    else:
      cfg_load_error = PipelineError("config file not found: %s" % args.config)
  for k in ("table", "group", "value", "target", "repeat_policy"):
    if getattr(args, k): cfg[k] = getattr(args, k)
  case, case_path = {}, args.case
  case_load_error = None
  case_id_salvage = None
  if args.input:
    p = Path(args.input)
    if p.is_dir() and not case_path and (p / "case.json").is_file(): case_path = str(p / "case.json")
    elif p.is_file() and p.suffix.lower() == ".json" and not case_path: case_path = str(p)
  if case_path and not os.path.isfile(case_path):
    case_load_error = PipelineError("case file not found: %s" % case_path)
  elif case_path:
    try:
      loaded_case = read_json(case_path)
      if isinstance(loaded_case, dict):
        case = loaded_case
      else:
        case_load_error = PipelineError("invalid case.json: top-level JSON value must be an object, got %s" % type(loaded_case).__name__)
    except Exception as exc:  # JSONDecodeError, OSError, ...: degrade to an empty case, fail honestly later
      case_load_error = PipelineError("invalid case.json: %s: %s" % (type(exc).__name__, exc))
      try:  # honest metadata salvage: keep the literal case_id string if present
        m = re.search(r'"case_id"\s*:\s*"([^"\n]+)"', Path(case_path).read_text(encoding="utf-8", errors="replace"))
        if m: case_id_salvage = m.group(1)
      except OSError:
        pass
  base_dir = (Path(case_path).parent if case_path else Path(args.input) if args.input and Path(args.input).is_dir() else Path.cwd())
  cid = case.get("case_id") or case_id_salvage or next((Path(c).stem for c in (args.db, args.input) if c), Path(case_path).stem if case_path else "case")
  try:
    run = Run(case, args.out, cfg, str(cid), os.path.abspath(__file__))
  except Exception as exc:
    # Run() itself failed before the audit scaffolding existed; write a minimal honest result.json.
    try:
      out_dir = Path(args.out)
      out_dir.mkdir(parents=True, exist_ok=True)
      write_json(out_dir / "result.json", OrderedDict([("case_id", str(cid)), ("status", "failed"),
        ("errors", ["output scaffolding failed: %s: %s" % (type(exc).__name__, exc)]),
        ("limitations", ["Pipeline failed before any analysis; nothing is faked."])]
        + [(k, None) for k in CONTRACT_KEYS] + [("script_version", VERSION), ("inputs", {})]))
    except Exception as exc2:
      print("ERROR: could not write result.json: %s: %s" % (type(exc2).__name__, exc2), file=sys.stderr)
    print("ERROR: run could not be initialised: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
    return 1
  try:
    for p in (args.case, args.input, args.db, args.task, args.config):
      if p: run.roots.append(Path(p).resolve().parent)
    run.roots.append(Path(base_dir).resolve())
    if case_load_error is not None:
      raise PipelineError(scrub_paths(str(case_load_error), run.roots))
    if cfg_load_error is not None:
      cfg_load_error = PipelineError(scrub_paths(str(cfg_load_error), run.roots))
      raise cfg_load_error
    db_path, csv_path = discover_data(args, base_dir, cfg)
    if args.task and os.path.isfile(args.task): task_text = read_text(args.task)
    elif args.task and not os.path.isfile(args.task):
      raise PipelineError("task file not found: %s" % args.task)
    elif (base_dir / "task.md").is_file(): task_text = read_text(base_dir / "task.md")
    else: task_text = ""
    if db_path is not None:
      tables = list_sqlite_tables(db_path)
      if cfg.get("table"): run_mode_b(run, db_path, None, task_text)
      elif len(tables) == 2 or (cfg.get("main_table") and cfg.get("lookup_table")):
        run_mode_a(run, db_path, task_text)
      elif len(tables) == 1:
        cfg.setdefault("table", tables[0])
        run_mode_b(run, db_path, None, task_text)
      else:
        raise NeedsConfig("SQLite database has %d tables (%s); pass --table for single-table analysis "
                 "or --config main_table/lookup_table for alignment" % (len(tables), ", ".join(tables)), {"table": tables})
    elif csv_path is not None: run_mode_b(run, None, csv_path, task_text)
    else: raise PipelineError("no input data file found (pass --db or --input)")
  except NeedsConfig as exc: run.fail_needs_config(exc)
  except (PipelineError, sqlite3.Error, OSError, ValueError) as exc: run.fail(exc)
  except Exception as exc: run.fail(exc)  # last-resort: any unexpected error still yields a valid result.json
  result = finalize(run)
  print(json.dumps({"case_id": result["case_id"], "status": result["status"], "errors": run.errors, "limitations": result["limitations"][:4]}, ensure_ascii=False))
  if run.status in ("ok", "partial"): return 0
  return 2 if run.status == "needs_config" else 1
if __name__ == "__main__": sys.exit(main())
