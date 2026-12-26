#!/usr/bin/env python3
"""Extract species/move/growth data from pokecrystal into a JSON cache
so the builder works standalone (same pattern as gen1/gen3)."""
import json, re
from pathlib import Path

ROOT = Path("reference/pokecrystal-sparse")

# --- species: dex number, base stats, growth rate ---
base = {}
for f in sorted((ROOT / "data/pokemon/base_stats").glob("*.asm")):
    lines = f.read_text().splitlines()
    dex = stats = growth = None
    for ln in lines:
        m = re.match(r"\s*db\s+([A-Z0-9_]+)\s+;\s*(\d+)", ln)
        if m and dex is None:
            dex = int(m.group(2))
        m2 = re.match(r"\s*db\s+(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\s*$", ln)
        if m2 and stats is None:
            stats = [int(x) for x in m2.groups()]
        m3 = re.search(r"db\s+(GROWTH_\w+)", ln)
        if m3 and growth is None:
            growth = m3.group(1)
    if dex and stats:
        base[dex] = {"name": f.stem.upper(), "stats": stats, "growth": growth}

# --- moves: id, name, pp ---
# move constants in order define ids
mv_consts = []
txt = (ROOT / "constants/move_constants.asm").read_text()
for m in re.finditer(r"^\s+const\s+([A-Z0-9_]+)\s+", txt, re.M):
    mv_consts.append(m.group(1))
moves = {}
mtxt = (ROOT / "data/moves/moves.asm").read_text()
for m in re.finditer(r"^\s+move\s+([A-Z0-9_]+),\s*\S+,\s*\d+,\s*\w+,\s*\d+,\s*(\d+),", mtxt, re.M):
    name, pp = m.group(1), int(m.group(2))
    if name in mv_consts:
        moves[mv_consts.index(name) + 1] = {"name": name, "pp": pp}

# --- growth formulas ---
growth = {
    "GROWTH_MEDIUM_FAST": "n^3",
    "GROWTH_SLIGHTLY_FAST": "3/4 n^3 + 10 n^2 - 30",  # check exact below
    "GROWTH_SLIGHTLY_SLOW": "3/4 n^3 + 10 n^2 - 70",
    "GROWTH_MEDIUM_SLOW": "6/5 n^3 - 15 n^2 + 100 n - 140",
    "GROWTH_FAST": "4/5 n^3",
    "GROWTH_SLOW": "5/4 n^3",
}

out = {"species": base, "moves": moves, "growth": growth}
Path("gen2_data.json").write_text(json.dumps(out))
print(f"species={len(base)} moves={len(moves)}")
missing = [d for d in range(1, 252) if str(d) not in base]
print("missing dex:", missing[:10])
