import sys, json
sys.path.insert(0, '.')
from analyze_gen4 import parse_save
from pathlib import Path

base = {}
for name, sp in (("infernape", 392), ("crobat", 169), ("bibarel", 400)):
    j = json.loads(Path(f'reference/pokeplatinum-sparse/res/pokemon/{name}/data.json').read_text(encoding='utf-8'))
    bs = j["base_stats"]
    base[sp] = [bs["hp"], bs["attack"], bs["defense"], bs["speed"], bs["special_attack"], bs["special_defense"]]

r = parse_save(Path('saves/platinum_vivek.sav').read_bytes())
names = ["hp", "attack", "defense", "speed", "sp_attack", "sp_defense"]
for mon in r["party"]:
    bs = base[mon["species"]]
    nat = mon["personality"] % 25
    plus, minus = nat // 5, nat % 5
    out = {}
    for i, key in enumerate(names):
        iv = mon["ivs"][key]
        ev = mon["evs"][key]
        if key == "hp":
            val = ((2 * bs[0] + iv + ev // 4) * mon["level"]) // 100 + mon["level"] + 10
        else:
            val = ((2 * bs[i] + iv + ev // 4) * mon["level"]) // 100 + 5
            idx = i - 1
            if idx == plus and plus != minus:
                val = val * 11 // 10
            elif idx == minus and plus != minus:
                val = val * 9 // 10
        out[key] = val
    actual = dict(mon["stats"]); actual["hp"] = mon["max_hp"]
    diffs = {k: (out[k], actual[k]) for k in out if out[k] != actual[k]}
    status = 'EXACT' if not diffs else str(diffs)
    print(f"{mon['nickname']} L{mon['level']} nature{nat}: {status}")
