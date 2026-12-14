"""Read-only, partial contract checker. No default answers are generated."""
import json
import sys
from pathlib import Path


def reject_constant(value):
    raise ValueError(f"Nonstandard JSON {value}")


def unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate key {k}")
        out[k] = v
    return out


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"),
                      object_pairs_hook=unique, parse_constant=reject_constant)


def inspect(case_file, result_file):
    case = read(case_file)
    result = read(result_file)
    root = Path(result_file).resolve().parent
    if not isinstance(result, dict) or "case_id" not in case or result.get("case_id") != case["case_id"]:
        raise ValueError("case_id missing or incorrect")
    spec = case["output_contract"]
    if isinstance(spec, list) and all(isinstance(x, str) for x in spec):
        props = dict.fromkeys(spec, {})
    elif isinstance(spec, dict) and isinstance(spec.get("properties"), dict):
        props = dict(spec["properties"])
        props.update({k: {} for k in spec.get("required", []) if k not in props})
    elif isinstance(spec, dict):
        props = spec
    else:
        raise ValueError("Read contract manually: unsupported layout")
    errors = []
    for field, rule in props.items():
        if field not in result:
            errors.append("Missing root field " + field)
            continue
        if not isinstance(rule, dict):
            continue
        value = result[field]
        kind = rule.get("type")
        types = {"number":(float,int), "integer":(int,), "string":(str,), "path":(str,),
                 "object":(dict,), "array":(list,), "boolean":(bool,)}
        if isinstance(kind, str) and kind in types and type(value) not in types[kind]:
            errors.append(f"Invalid type for {field}, expected {kind}")
        elif kind == "path":
            if isinstance(rule.get("value"), str) and value != rule["value"]:
                errors.append("Expected path " + rule["value"])
            target = (root / value).resolve()
            if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size == 0:
                errors.append("Invalid or missing output file " + field)
        if "enum" in rule and value not in rule["enum"]:
            errors.append("Not in enum " + field)
    if errors:
        raise ValueError("\n".join(errors))
    print("Checked case ID and recognized top-level fields:", list(props))
    print("Manually check nested fields, content and workorder.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: python contract.py CASE.json RESULT.json")
    inspect(*sys.argv[1:])
