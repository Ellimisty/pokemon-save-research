#!/usr/bin/env python3
"""Validate Gen 2 stat formula against real saves — same discipline as Gen 1/Gen 3."""
import math, re
from pathlib import Path
from analyze_gen2 import parse_save, LAYOUTS

# extract base stats from pokecrystal
BASE = Path("reference/pokecrystal-sparse/data/pokemon/base_stats")
base_stats = {}  # dex number -> [hp, atk, def, spd, sat, sdf]
for f in sorted(BASE.glob("*.asm")):
    lines = f.read_text().splitlines()
    dex = None
    for i, ln in enumerate(lines):
        m = re.match(r"\s*db\s+[A-Z0-9_]+\s+;\s*(\d+)", ln)
        if m and dex is None:
            dex = int(m.group(1))
        m2 = re.match(r"\s*db\s+(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\s*$", ln)
        if m2 and dex and dex not in base_stats:
            base_stats[dex] = [int(x) for x in m2.groups()]
print(f"extracted base stats for {len(base_stats)} species")

def calc_stats(mon):
    bs = base_stats.get(mon["species"])
    if not bs: return None
    # DVs: 4 nibbles packed in 2 bytes: atk/def/spd/spc (high nibble first)
    dv = mon["dvs"]
    atkiv = (dv >> 12) & 0xF; defiv = (dv >> 8) & 0xF
    spdiv = (dv >> 4) & 0xF; spciv = dv & 0xF
    # hp iv derived from low bits of other ivs
    hpiv = ((atkiv & 1) << 3) | ((defiv & 1) << 2) | ((spdiv & 1) << 1) | (spciv & 1)
    level = mon["level"]
    se = mon["stat_exp"]  # hp, atk, def, spd, spc (spc shared in gen2?)
    ivs = [hpiv, atkiv, defiv, spdiv, spciv]
    out = {}
    names = ["hp", "attack", "defense", "speed", "sp_attack"]
    for i, key in enumerate(names):
        b = bs[0] if key == "hp" else bs[["attack","defense","speed","sp_attack"].index(key)+1]
        stat_term = math.isqrt(se[i]) // 4  # floor(sqrt(se))/4 — actually ceil? gen1: floor((sqrt(se-1)+1)/4)? use ceil(sqrt)/4
        # gen1/2 formula: stat = floor((base+iv)*2 + floor(ceil(sqrt(se))/4)) * level/100 + 5 (+level+5 for hp)
        ev_term = math.ceil(math.sqrt(se[i])) // 4 if se[i] else 0
        core = (b + ivs[i]) * 2 + ev_term
        val = (core * level) // 100 + 5
        if key == "hp":
            val += level + 5
        out[key] = val
    out["sp_defense"] = out["sp_attack"]  # spc shared unless separated — gen2 uses same DV/statexp for both
    return out

for save in ["saves/crystal.srm", "saves/silver.srm"]:
    data = Path(save).read_bytes()
    r = parse_save(data)
    print(f"== {save}")
    ok = bad = 0
    for mon in r["party"]:
        calc = calc_stats(mon)
        if not calc: continue
        actual = dict(mon["stats"]); actual["hp"] = mon["max_hp"]
        diffs = {k: (calc[k], actual[k]) for k in calc if calc[k] != actual.get(k)}
        if diffs:
            bad += 1
            print(f"  {mon['nickname'] or mon['species']} L{mon['level']}: MISMATCH {diffs}")
        else:
            ok += 1
    print(f"  {ok} exact, {bad} mismatch")
