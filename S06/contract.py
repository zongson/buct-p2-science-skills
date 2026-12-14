"""Normalize common production specs without silently dropping unfamiliar checks."""
import json
import re
from pathlib import Path

NAMES = {
    "format": "file_format output_format type",
    "width_mm": "physical_width_mm target_width_mm",
    "height_mm": "physical_height_mm target_height_mm",
    "width_px": "pixel_width width_pixels",
    "height_px": "pixel_height height_pixels",
    "dpi": "resolution_dpi target_dpi raster_dpi resolution",
    "min_dpi": "minimum_dpi min_resolution_dpi",
    "color_mode": "color_space colour_mode mode colorspace colour_space",
    "compression": "tiff_compression compression_method",
    "fonts_embedded": "embed_fonts embed_all_fonts font_embedding embedded_fonts fonts_must_be_embedded require_embedded_fonts fonts_embedded_required",
    "min_line_width_pt": "min_linewidth_pt min_linewidth min_line_width minimum_line_width_pt min_stroke_pt minimum_linewidth_pt",
    "min_font_size_pt": "min_font_pt minimum_font_size_pt min_font_size",
    "font_family": "font_name font",
    "transparent": "allow_transparency transparency transparency_allowed transparent_background preserve_transparency",
    "vector": "require_vector vector_required preserve_vector keep_vector vector_graphics",
    "max_file_size_mb": "max_size_mb max_filesize_mb file_size_limit_mb max_file_mb",
    "max_file_size_bytes": "max_size_bytes max_bytes file_size_limit_bytes",
    "max_file_size_kb": "max_size_kb max_kb",
    "file_name": "filename output_filename",
    "no_type3": "forbid_type3 no_type3_fonts forbid_type3_fonts",
    "min_image_dpi": "min_raster_dpi min_effective_dpi",
    "no_clipping": "no_cropping",
    "no_missing_glyphs": "glyphs_ok",
    "readable": "renderable"
}
ALIAS = {a: k for k, names in NAMES.items() for a in [k, *names.split()]}
IGNORE = {"case_id", "id", "title", "description", "notes", "output_contract",
          "task", "name", "script", "plot_script", "instructions", "input_files",
          "size_tolerance_mm", "tolerance_mm", "dpi_tolerance", "tolerance_dpi"}
BOOL = {"fonts_embedded", "vector", "transparent", "no_type3", "no_clipping",
        "no_missing_glyphs", "readable"}


def normalize(k, v):
    if k == "format":
        return {"TIF":"TIFF"}.get(str(v).upper().strip("."), str(v).upper().strip("."))
    if k == "color_mode":
        s = str(v).upper()
        return {"GREY":"L", "GRAY":"L", "GREYSCALE":"L", "GRAYSCALE":"L", "SRGB":"RGB"}.get(s, s)
    if k == "compression":
        s = str(v).lower().replace("tiff_", "")
        return {"none":"raw", "uncompressed":"raw", "adobe_deflate":"deflate", "zip":"deflate",
                "zlib":"deflate", "no compression":"raw"}.get(s, s)
    if k in BOOL:
        s = str(v).lower()
        if s in ("true", "yes", "required", "embed", "embedded", "preserve", "all", "1"):
            return True
        if s in ("false", "no", "forbidden", "disallow", "none", "flatten", "flattened", "opaque", "0"):
            return False
    if k.endswith(("_mb", "_kb", "_bytes", "_mm", "_pt", "_px", "dpi")):
        return float(v)
    return v


def parse(config):
    values, checks = {}, []

    def walk(obj, prefix=""):
        for raw, v in obj.items():
            k = raw.lower().strip().replace("-", "_")
            name = prefix + raw
            if k in IGNORE or v is None:
                continue
            if isinstance(v, dict) and "required" in v and "value" not in v and not isinstance(v["required"], bool):
                v = v["required"]
            if isinstance(v, dict) and "value" in v:
                if k in ("width", "height"):
                    k += "_" + v.get("unit", "mm").lower()
                v = v["value"]
            if isinstance(v, dict):
                walk(v, name + ".")
                continue
            if k in ("width", "height") and obj.get("unit"):
                k += "_" + str(obj["unit"]).lower()
            if k == "unit" and ("width" in obj or "height" in obj):
                continue
            if k in ("width_in", "height_in", "width_inches", "height_inches", "width_cm", "height_cm"):
                v = float(v)*(10 if k.endswith("_cm") else 25.4)
                k = k.split("_")[0]+"_mm"
            key = ALIAS.get(k, k)
            if k in ("no_transparency", "flatten_transparency", "flatten_alpha", "forbid_transparency"):
                key, v = "transparent", not normalize("transparent", v)
            if k == "allow_type3":
                key, v = "no_type3", not normalize("no_type3", v)
            norm = normalize(key, v)
            if key in values and values[key] != norm:
                raise ValueError(f"conflicting requirements for {key}")
            values[key] = norm
            checks.append((name, key, obj[raw], norm))
    walk(config)
    values.setdefault("format", normalize("format", Path(values["file_name"]).suffix))
    return values, checks


def preflight(config, checks, facts):
    out = {}
    mm = float(config.get("size_tolerance_mm", config.get("tolerance_mm", 0.1)))
    dd = float(config.get("dpi_tolerance", config.get("tolerance_dpi", 0.1)))
    mandatory = {"readable":True, "nonblank":True, "no_clipping":True, "no_missing_glyphs":True}
    for key, value in mandatory.items():
        if not any(k == key for _,k,_,_ in checks):
            checks.append((key, key, value, value))
    for name, key, req, target in checks:
        got = facts.get(key)
        note = None
        if got is None:
            passed = False
            if key in ("dpi", "min_dpi", "min_image_dpi") and facts.get("image_count") == 0 and facts.get("vector"):
                passed, note = True, "No bitmap in this vector file. There is no intrinsic raster DPI."
            else:
                note = "Not measured or unsupported. Inspect and extend before accepting."
        elif key.startswith("max_"):
            passed = got <= target
        elif key.startswith("min_"):
            passed = got >= target-1e-4
        elif key.endswith("_mm"):
            passed = abs(got-target) <= mm+1e-7
        elif key == "dpi":
            passed = all(abs(n-target) <= dd for n in facts.get("dpi_xy", [got]))
        elif key == "font_family":
            plain = lambda s: re.sub("[^a-z0-9]", "", s.lower())
            passed = bool(got) and all(plain(target) in plain(x) for x in got)
        elif name.split(".")[-1] in ("allow_transparency", "transparency_allowed") and target is True:
            passed = True
        else:
            passed = got == target
        row = {"required": req, "measured": got, "pass": bool(passed)}
        if req != target:
            row["normalized_required"] = target
        if key != name:
            row["metric"] = key
        if note:
            row["note"] = note
        out[name] = row
    return {"checks":out, "all_pass":all(x["pass"] for x in out.values()), "evidence":facts}


def write_result(out, case_path, mapping, success):
    if not case_path.is_file():
        return
    case = json.loads(case_path.read_text("utf-8-sig"))
    status = {"case_id": case.get("case_id"), "status":"success" if success else "partial"}
    contract = case.get("output_contract") or {}
    for k in contract:
        v = contract[k] if isinstance(contract, dict) else None
        val = v.get("value") if isinstance(v, dict) else v
        if val in mapping.values():
            status[k] = val
        elif k in mapping:
            status[k] = mapping[k]
        elif k not in status:
            status["status"] = "partial"
    (out/"result.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf8")
