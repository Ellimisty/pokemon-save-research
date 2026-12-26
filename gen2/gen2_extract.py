#!/usr/bin/env python3
"""Gen 2 script extraction — Phase 1 of progression counting.

Parses pokecrystal map .asm files (macro-assembler source) into a structured
database: scene tables, scene writes/reads, event flag writes/reads, trainer
flag bindings, object visibility flags, coord-event triggers, control flow.

Output: gen2_scripts_db.json
"""
import json, re, sys
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).parent / "reference" / "pokecrystal-sparse"
MAPS = ROOT / "maps"

# macro arities for control-flow reconstruction
COND_OPS = {"ifequal": 1, "ifnotequal": 1, "iftrue": 1, "iffalse": 1,
            "ifgreater": 1, "ifless": 1}
JUMP_OPS = {"sjump", "jump", "farjumptext", "memjump"}  # unconditional-ish
COMPARE_SOURCES = {"checkevent": 1, "checkscene": 0, "setval": 1, "random": 1,
                   "checktime": 1, "checkmapgroup": 1, "checkmoney": 2,
                   "checkitem": 1, "checkflagengine": 1}


def parse_label_blocks(lines):
    """Split file into (label, [body lines]) — top-level labels only."""
    blocks = []
    cur_label, cur_body = None, []
    for ln in lines:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(?:;.*)?$", ln)
        if m:
            if cur_label:
                blocks.append((cur_label, cur_body))
            cur_label, cur_body = m.group(1), []
        elif cur_label is not None:
            cur_body.append(ln)
    if cur_label:
        blocks.append((cur_label, cur_body))
    return blocks


def macro_lines(body):
    """Yield (macro, args) tuples from script body lines."""
    for ln in body:
        ln = ln.split(";")[0].strip()
        if not ln or ln.endswith(":") or ln.startswith("."):
            continue
        m = re.match(r"^([a-z][a-z0-9_]*)\s*(.*)$", ln)
        if m:
            macro = m.group(1)
            rest = m.group(2).strip()
            args = [a.strip() for a in rest.split(",")] if rest else []
            yield macro, args


def parse_map_file(path):
    lines = path.read_text(errors="replace").splitlines()
    text = "\n".join(lines)
    out = {"file": path.name, "scenes": [], "callbacks": [], "coord_events": [],
           "object_events": [], "warp_events": [], "bg_events": [],
           "scripts": {}, "flag_writes": [], "flag_reads": [], "scene_writes": [],
           "scene_reads": [], "trainers": []}

    # --- scene table ---
    in_scenes = False
    scene_pos = 0
    for ln in lines:
        s = ln.split(";")[0].strip()
        if s.startswith("def_scene_scripts"):
            in_scenes = True
            scene_pos = 0
            continue
        if in_scenes:
            if s.startswith("def_callbacks") or s.startswith("def_warp_events") or \
               s.startswith("def_coord_events") or s.startswith("def_bg_events") or \
               s.startswith("def_object_events"):
                in_scenes = False
                continue
            m = re.match(r"scene_script\s+([A-Za-z0-9_]+)\s*,\s*(SCENE_[A-Z0-9_]+)", s)
            if m:
                out["scenes"].append({"script": m.group(1), "const": m.group(2),
                                      "value": scene_pos})
                scene_pos += 1
            elif re.match(r"scene_const\s+(SCENE_[A-Z0-9_]+)", s):
                out["scenes"].append({"script": None,
                                      "const": re.match(r"scene_const\s+(SCENE_[A-Z0-9_]+)", s).group(1),
                                      "value": scene_pos})
                scene_pos += 1

    # --- coord events ---
    for ln in lines:
        s = ln.split(";")[0].strip()
        m = re.match(r"coord_event\s+(\d+)\s*,\s*(\d+)\s*,\s*(SCENE_[A-Z0-9_]+)\s*,\s*([A-Za-z0-9_]+)", s)
        if m:
            out["coord_events"].append({"x": int(m.group(1)), "y": int(m.group(2)),
                                        "scene": m.group(3), "script": m.group(4)})

    # --- object events ---
    for ln in lines:
        s = ln.split(";")[0].strip()
        m = re.match(r"object_event\s+(.+)$", s)
        if m:
            args = [a.strip() for a in m.group(1).split(",")]
            if len(args) >= 13:
                out["object_events"].append({
                    "sprite": args[2], "type": args[9], "sight": args[10],
                    "script": args[11], "flag": args[12],
                    "h1": args[6], "h2": args[7]})

    # --- script blocks ---
    blocks = parse_label_blocks(lines)
    mapname = path.stem
    for label, body in blocks:
        script = {"flags_set": [], "flags_cleared": [], "flags_read": [],
                  "scene_writes": [], "scene_reads": [], "trainers": [],
                  "edges": [], "compares": []}
        pending_compare = None
        for macro, args in macro_lines(body):
            if macro == "setevent" and args:
                script["flags_set"].append(args[0])
                out["flag_writes"].append({"flag": args[0], "op": "set", "script": label})
            elif macro == "clearevent" and args:
                script["flags_cleared"].append(args[0])
                out["flag_writes"].append({"flag": args[0], "op": "clear", "script": label})
            elif macro == "checkevent" and args:
                script["flags_read"].append(args[0])
                out["flag_reads"].append({"flag": args[0], "script": label})
                pending_compare = {"source": "checkevent", "target": args[0]}
            elif macro == "checkscene":
                script["scene_reads"].append({"type": "current"})
                pending_compare = {"source": "checkscene"}
            elif macro == "setscene" and args:
                script["scene_writes"].append({"value_const": args[0]})
                out["scene_writes"].append({"map": mapname, "value_const": args[0], "script": label})
            elif macro == "setmapscene" and len(args) >= 2:
                out["scene_writes"].append({"map": args[0], "value_const": args[1],
                                            "script": label, "cross_map": True})
            elif macro == "trainer" and len(args) >= 3:
                script["trainers"].append({"group": args[0], "id": args[1], "flag": args[2]})
                out["trainers"].append({"group": args[0], "id": args[1], "flag": args[2],
                                        "script": label, "map": mapname})
            elif macro in COND_OPS and args:
                target = args[-1]
                val = args[0] if len(args) > 1 else None
                edge = {"op": macro, "target": target, "value": val,
                        "compare": pending_compare}
                script["edges"].append(edge)
                script["compares"].append(edge)
                pending_compare = None
            elif macro in JUMP_OPS and args:
                script["edges"].append({"op": "jump", "target": args[0], "compare": None})
            elif macro in COMPARE_SOURCES:
                pending_compare = {"source": macro, "target": args[0] if args else None}
        out["scripts"][label] = script
    return out


def main():
    db = {"maps": {}, "event_flags": {}, "scenes": {}, "trainers": []}
    all_flags = defaultdict(lambda: {"set": 0, "clear": 0, "read": 0, "scripts_set": set()})
    scene_data = defaultdict(lambda: {"consts": {}, "writes": [], "reads": 0})

    files = sorted(MAPS.glob("*.asm"))
    for path in files:
        parsed = parse_map_file(path)
        mapname = path.stem
        db["maps"][mapname] = parsed
        for w in parsed["flag_writes"]:
            all_flags[w["flag"]][w["op"]] += 1
            all_flags[w["flag"]]["scripts_set"].add(w["script"])
        for r in parsed["flag_reads"]:
            all_flags[r["flag"]]["read"] += 1
        db["trainers"].extend(parsed["trainers"])
        # scene constants bind to numeric values via table position
        for sc in parsed["scenes"]:
            scene_data[mapname]["consts"][sc["const"]] = sc["value"]
        for sw in parsed["scene_writes"]:
            scene_data[sw["map"]]["writes"].append(sw)

    db["event_flags"] = {k: {"set": v["set"], "clear": v["clear"], "read": v["read"],
                             "n_scripts": len(v["scripts_set"])}
                         for k, v in all_flags.items()}
    db["scenes"] = {m: {"consts": v["consts"],
                        "write_values": sorted({w["value_const"] for w in v["writes"]})}
                    for m, v in scene_data.items()}

    # ---- completeness measurements ----
    # load full event flag constant list
    evtxt = (ROOT / "constants/event_flags.asm").read_text()
    const_flags = re.findall(r"^\s+const\s+(EVENT_[A-Z0-9_]+)", evtxt, re.M)
    written = {f for f, v in db["event_flags"].items() if v["set"] or v["clear"]}
    read_only = {f for f in const_flags if f in db["event_flags"] and f not in written}
    never_touched = [f for f in const_flags if f not in db["event_flags"]]
    unwritten_read = [f for f in const_flags
                      if db["event_flags"].get(f, {}).get("read", 0) > 0 and f not in written]

    print(f"map files: {len(files)}, script labels: {sum(len(m['scripts']) for m in db['maps'].values())}")
    print(f"event flags in constants: {len(const_flags)}")
    print(f"  written somewhere: {len(written & set(const_flags))}")
    print(f"  read but never written: {len(unwritten_read)}")
    print(f"  never touched at all: {len(never_touched)}")
    print(f"trainer bindings: {len(db['trainers'])}")
    n_scenes = sum(len(m['scenes']) for m in db['maps'].values())
    print(f"scene table entries: {n_scenes} across {len(db['scenes'])} maps")
    n_obj_flags = len({o['flag'] for mm in db['maps'].values() for o in mm['object_events'] if o['flag'].startswith('EVENT')})
    print(f"distinct object visibility flags: {n_obj_flags}")

    # serialize with unwritten analysis
    db["analysis"] = {
        "unwritten_read": sorted(unwritten_read),
        "never_touched": sorted(never_touched),
    }

    def defaultify(o):
        if isinstance(o, set):
            return sorted(o)
        raise TypeError

    Path("gen2_scripts_db.json").write_text(json.dumps(db, indent=1, default=defaultify))
    print("wrote gen2_scripts_db.json")


if __name__ == "__main__":
    main()
