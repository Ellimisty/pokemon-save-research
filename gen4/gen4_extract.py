#!/usr/bin/env python3
"""Gen 4 script extraction — Phase 1 of progression counting (Platinum).

Parses pokeplatinum res/field/maps/*/scripts.s (clean assembler source) plus
events.json sidecars into a structured database: flag/var writes and reads,
conditional guards, control flow, trainer bindings, object visibility flags,
script entry tables.

Output: gen4_scripts_db.json
"""
import json, re
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).parent / "reference" / "pokeplatinum-sparse"
MAPS = ROOT / "res" / "field" / "maps"

COND_OPS = {"GoToIfEq", "GoToIfNe", "GoToIfLt", "GoToIfLe", "GoToIfGt", "GoToIfGe",
            "GoToIfSet", "GoToIfUnset", "CallIfEq", "CallIfNe", "CallIfLt", "CallIfLe",
            "CallIfGt", "CallIfGe", "CallIfSet", "CallIfUnset"}
VARWRITE_OPS = {"SetVar", "AddVar", "SubVar", "SetVarFromVar", "AddVarFromVar",
                "SubVarFromVar", "SetVarRandom", "SetVarFromResult"}
FLAGWRITE_OPS = {"SetFlag", "ClearFlag", "SetTrainerFlag"}


def parse_args(rest):
    return [a.strip() for a in rest.split(",")] if rest.strip() else []


def parse_scripts_file(path):
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    entries = []
    scripts = {}
    cur_label, cur_body = None, []

    def flush():
        if cur_label is not None:
            scripts[cur_label] = cur_body[:]

    for ln in lines:
        s = ln.split("//")[0].split(";")[0].rstrip()
        stripped = s.strip()
        m = re.match(r"ScriptEntry\s+([A-Za-z0-9_]+)\s*$", stripped)
        if m:
            entries.append(m.group(1))
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*$", stripped)
        if m:
            flush()
            cur_label, cur_body = m.group(1), []
            continue
        m = re.match(r"^\.([A-Za-z0-9_]+):\s*$", stripped)
        if m and cur_label:
            # local label — treat as part of parent script flow
            cur_body.append(("label", m.group(1)))
            continue
        if cur_label and stripped:
            mm = re.match(r"^([A-Za-z][A-Za-z0-9_]*)\s*(.*)$", stripped)
            if mm:
                cur_body.append((mm.group(1), parse_args(mm.group(2))))
    flush()
    return entries, scripts


def analyze_script(body):
    out = {"flags_set": [], "flags_cleared": [], "trainer_flags": [],
           "var_writes": [], "reads": [], "edges": []}
    pending_cmp = None
    for item in body:
        if item[0] == "label":
            continue
        op, args = item
        if op == "SetFlag" and args:
            out["flags_set"].append(args[0])
        elif op == "ClearFlag" and args:
            out["flags_cleared"].append(args[0])
        elif op == "SetTrainerFlag" and args:
            out["trainer_flags"].append(args[0])
            out["flags_set"].append(args[0])
        elif op in ("SetVar", "SetVarFromVar") and len(args) >= 2:
            out["var_writes"].append({"var": args[0], "value": args[1], "op": op})
        elif op in ("AddVar", "SubVar", "AddVarFromVar", "SubVarFromVar", "SetVarRandom") and args:
            out["var_writes"].append({"var": args[0], "value": args[1] if len(args) > 1 else None, "op": op})
        elif op in COND_OPS and args:
            target = args[-1]
            edge = {"op": op, "target": target}
            if len(args) >= 3:  # var comparison: op VAR, value, target
                edge["var"] = args[0]
                edge["value"] = args[1]
                out["reads"].append({"kind": "var", "var": args[0], "op": op, "value": args[1]})
            elif len(args) == 2:  # flag check: op FLAG, target
                edge["flag"] = args[0]
                out["reads"].append({"kind": "flag", "flag": args[0], "op": op})
            out["edges"].append(edge)
        elif op in ("GoTo", "Call", "Jump", "CallEnd") and args:
            out["edges"].append({"op": "jump", "target": args[0]})
    return out


def main():
    db = {"maps": {}, "flags": {}, "vars": {}, "trainers": []}
    flag_stats = defaultdict(lambda: {"set": 0, "clear": 0, "read": 0})
    var_stats = defaultdict(lambda: {"write": 0, "read": 0, "values": set()})

    files = sorted(MAPS.glob("*/scripts.s"))
    total_labels = 0
    for path in files:
        mapname = path.parent.name
        entries, scripts = parse_scripts_file(path)
        total_labels += len(scripts)
        mapinfo = {"entries": entries, "scripts": {}, "events": {}}
        evpath = path.parent / "events.json"
        if evpath.exists():
            try:
                mapinfo["events"] = json.loads(evpath.read_text())
            except json.JSONDecodeError:
                mapinfo["events"] = {}
        for label, body in scripts.items():
            a = analyze_script(body)
            mapinfo["scripts"][label] = a
            for f in a["flags_set"]:
                flag_stats[f]["set"] += 1
            for f in a["flags_cleared"]:
                flag_stats[f]["clear"] += 1
            for t in a["trainer_flags"]:
                db["trainers"].append({"flag": t, "script": label, "map": mapname})
            for w in a["var_writes"]:
                var_stats[w["var"]]["write"] += 1
                if w["value"] and re.match(r"^\d+$", str(w["value"])):
                    var_stats[w["var"]]["values"].add(int(w["value"]))
            for r in a["reads"]:
                if r["kind"] == "var":
                    var_stats[r["var"]]["read"] += 1
                else:
                    flag_stats[r["flag"]]["read"] += 1
        db["maps"][mapname] = mapinfo

    db["flags"] = {k: dict(v) for k, v in flag_stats.items()}
    db["vars"] = {k: {"write": v["write"], "read": v["read"], "values": sorted(v["values"])}
                  for k, v in var_stats.items()}

    # completeness: cross-reference constants
    vf_lines = (ROOT / "generated/vars_flags.txt").read_text().splitlines()
    consts = []
    for ln in vf_lines:
        m = re.match(r"^(FLAG_[A-Z0-9_x]+|VAR_[A-Z0-9_x]+)\b", ln.strip())
        if m:
            consts.append(m.group(1))
    all_flags = {c for c in consts if c.startswith("FLAG_") and "MAP_LOCAL" not in c}
    all_vars = {c for c in consts if c.startswith("VAR_") and "MAP_LOCAL" not in c}

    written_flags = {f for f, v in flag_stats.items() if v["set"] or v["clear"]}
    read_flags = {f for f, v in flag_stats.items() if v["read"]}
    written_vars = {v for v, s in var_stats.items() if s["write"]}
    read_vars = {v for v, s in var_stats.items() if s["read"]}

    print(f"script files: {len(files)}, labels: {total_labels}")
    print(f"flag constants (non-local): {len(all_flags)}")
    print(f"  script-written: {len(written_flags & all_flags)}  read-not-written: {len((read_flags - written_flags) & all_flags)}")
    print(f"var constants (non-local): {len(all_vars)}")
    print(f"  script-written: {len(written_vars & all_vars)}  read-not-written: {len((read_vars - written_vars) & all_vars)}")
    print(f"  distinct vars written: {len(written_vars)}, read: {len(read_vars)}")
    print(f"trainer flag writes (SetTrainerFlag): {len(db['trainers'])}")

    db["analysis"] = {
        "unwritten_read_flags": sorted((read_flags - written_flags) & all_flags),
        "unwritten_read_vars": sorted((read_vars - written_vars) & all_vars),
        "never_touched_flags": sorted(all_flags - written_flags - read_flags),
    }
    Path("gen4_scripts_db.json").write_text(json.dumps(db, indent=1))
    print("wrote gen4_scripts_db.json")


if __name__ == "__main__":
    main()
