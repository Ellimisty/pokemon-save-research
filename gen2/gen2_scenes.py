#!/usr/bin/env python3
"""Gen 2 Phase 2 — scene state machine analysis.

For each map with scenes: extract the scene table (value -> script), all
setscene write values, coord-event trigger values, and checkscene read values.
Validate trigger consistency: every trigger value must be a written value
(or the initial scene 0). Analyze monotonicity and resting.
"""
import json, re
from pathlib import Path
from collections import defaultdict

db = json.loads(Path("gen2_scripts_db.json").read_text())

# map constant (CHERRYGROVE_CITY) -> file stem (CherrygroveCity)
def const_to_stem(const):
    return "".join(p.capitalize() for p in const.split("_"))

stems = set(db["maps"].keys())
const_map = {}
# normalize by stripping underscores entirely — collision-free in practice
for stem in stems:
    const_map[stem.upper()] = stem
mtxt = (Path("reference/pokecrystal-sparse/constants/map_constants.asm")).read_text()
for m in re.finditer(r"map_const\s+([A-Z0-9_]+)", mtxt):
    const = m.group(1)
    squashed = const.replace("_", "").upper()
    for stem in stems:
        if stem.upper() == squashed or stem.replace("_", "").upper() == squashed:
            const_map[const] = stem
            break

def resolve_map(name):
    if name in stems:
        return name
    return const_map.get(name.upper(), name)

# gather per-map scene info
results = {}
problems = []

# first pass: collect ALL writes keyed by resolved target map
all_writes = defaultdict(list)  # target map stem -> [write dicts]
unresolved_map_writes = []
for src_map, m in db["maps"].items():
    for w in m["scene_writes"]:
        target = resolve_map(w["map"])
        if target in stems:
            all_writes[target].append(w)
        else:
            unresolved_map_writes.append(w["map"])

for mapname, m in db["maps"].items():
    if not m["scenes"]:
        continue
    consts = {sc["const"]: sc["value"] for sc in m["scenes"]}
    table_scripts = {sc["value"]: sc["script"] for sc in m["scenes"] if sc["script"]}

    # writes: resolve value_const through this map's constants
    writes = defaultdict(list)  # value -> [scripts]
    unresolved = []
    for w in all_writes.get(mapname, []):
        c = w["value_const"]
        if c in consts:
            writes[consts[c]].append(w["script"])
        else:
            unresolved.append(c)
    # reads: checkscene comparisons inside scripts — capture compared values
    # (edges with compare source checkscene and a numeric-ish value)
    read_vals = set()
    for label, s in m["scripts"].items():
        for e in s["compares"]:
            if e.get("compare") and e["compare"].get("source") == "checkscene" and e.get("value"):
                try:
                    read_vals.add(int(e["value"], 0))
                except (ValueError, TypeError):
                    pass
    # coord event triggers: scene const -> value
    triggers = []
    for ce in m["coord_events"]:
        if ce["scene"] in consts:
            triggers.append({"value": consts[ce["scene"]], "script": ce["script"],
                             "x": ce["x"], "y": ce["y"]})
        else:
            unresolved.append(ce["scene"])

    written_vals = sorted(writes.keys())
    trigger_vals = sorted({t["value"] for t in triggers})
    # validation: triggers must be initial (0) or written
    bad_triggers = [v for v in trigger_vals if v != 0 and v not in written_vals]
    if bad_triggers:
        problems.append({"map": mapname, "bad_triggers": bad_triggers,
                         "written": written_vals})
    # monotonicity: is every write value >= all trigger values it could follow?
    # rough proxy: writes are monotonic if max write >= all table values
    results[mapname] = {
        "n_scenes": len(consts),
        "written_values": written_vals,
        "trigger_values": trigger_vals,
        "read_values": sorted(read_vals),
        "table_values": sorted(table_scripts.keys()),
        "unresolved_consts": sorted(set(unresolved)),
        "writes_per_value": {str(k): len(v) for k, v in writes.items()},
    }

# cross-map writes (setmapscene)
cross = [w for mm in db["maps"].values() for w in mm["scene_writes"] if w.get("cross_map")]

print(f"maps with scenes: {len(results)}")
print(f"trigger inconsistencies: {len(problems)}")
for p in problems[:10]:
    print(" ", p)
n_multi = sum(1 for r in results.values() if len(r["written_values"]) > 1)
print(f"maps with multi-value scene writes: {n_multi}")

# value-count distribution
from collections import Counter
dist = Counter(len(r["table_values"]) for r in results.values())
print("table size distribution:", dict(sorted(dist.items())))

# raw product estimate
import math
log10 = sum(math.log10(max(1, len(r["table_values"]))) for r in results.values())
print(f"raw scene product: 10^{log10:.1f} over {len(results)} maps")
# counting only maps with >1 table entry
log10w = sum(math.log10(len(r["table_values"])) for r in results.values() if len(r["table_values"]) > 1)
print(f"  (multi-entry maps only: 10^{log10w:.1f})")

Path("gen2_scene_analysis.json").write_text(json.dumps({
    "maps": results, "problems": problems, "cross_map_writes": cross,
}, indent=1))
print("wrote gen2_scene_analysis.json")
