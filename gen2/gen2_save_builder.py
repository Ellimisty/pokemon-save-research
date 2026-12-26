#!/usr/bin/env python3
"""Build Pokemon Gen 2 (Gold/Silver/Crystal) saves from a JSON spec.

Mirrors the Gen 1/Gen 3 builders: template-mutation approach. Load a real save
as a template, apply the spec, recompute the checksum. Anything unspecified
inherits template state.

Usage: python gen2_save_builder.py spec.json out.sav [--template saves/crystal.srm]

Spec format (all sections optional):
{
  "version": "crystal" | "gold/silver",   # must match template layout
  "trainer": {"name": "GOLD", "id": 12345, "money": 50000,
              "badges_johto": 255, "badges_kanto": 255, "gender": 1,
              "playtime_hours": 100, "playtime_minutes": 30},
  "party": [ mon, ... ],                  # up to 6
  "boxes": {"1": [mon, ...], ...},        # box numbers 1-14, up to 20 each
  "dex_caught": [1, 4, 7, ...],           # national dex numbers
  "dex_seen": [...],
  "event_flags": {"12": true, ...}        # raw event flag bit indices
}

mon = {
  "species": "TYPHLOSION" or 157,         # name or national dex number
  "level": 50, "exp": 125000,             # exp defaults to exact level minimum
  "moves": ["FLAMETHROWER", ...] or [id], # up to 4; pp defaults to max
  "dvs": {"attack": 15, ...} or 15 for perfect,
  "stat_exp": {"hp": 0, ...} or int for all five,
  "item": 0,
  "ot": "GOLD", "id": 12345,              # OT name/id default to trainer
  "nickname": "INFERNO",                  # default: species name
  "happiness": 255, "pokerus": 0,
  "caught_level": 5, "caught_time": 1, "caught_location": 0,
  "hp": "max", "status": 0
}
"""
import json, math, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from analyze_gen2 import LAYOUTS, NAME_LENGTH, MON_NAME_LENGTH, PLAYER_NAME_LENGTH, \
    MONS_PER_BOX, BOX_STRUCT_SIZE, PARTY_STRUCT_SIZE

DATA = json.loads((Path(__file__).parent / "gen2_data.json").read_text())
SPECIES = {int(k): v for k, v in DATA["species"].items()}
MOVES = {int(k): v for k, v in DATA["moves"].items()}
SPECIES_BY_NAME = {v["name"]: k for k, v in SPECIES.items()}
MOVES_BY_NAME = {v["name"]: k for k, v in MOVES.items()}

# growth_rate num/den n^3 + c2 n^2 + c1 n - sub  (from data/growth_rates.asm)
GROWTH = {
    "GROWTH_MEDIUM_FAST":   (1, 1, 0, 0, 0),
    "GROWTH_SLIGHTLY_FAST": (3, 4, 10, 0, 30),
    "GROWTH_SLIGHTLY_SLOW": (3, 4, 20, 0, 70),
    "GROWTH_MEDIUM_SLOW":   (6, 5, -15, 100, 140),
    "GROWTH_FAST":          (4, 5, 0, 0, 0),
    "GROWTH_SLOW":          (5, 4, 0, 0, 0),
}


def exp_for_level(growth, level):
    num, den, c2, c1, sub = GROWTH[growth]
    n = max(1, level)
    return max(0, (num * n ** 3) // den + c2 * n * n + c1 * n - sub)


def stat_exp_term(ev):
    # exact engine quirk: ceil-sqrt capped at 255 in a byte register, then >>2
    return min(255, math.ceil(math.sqrt(min(65535, max(0, ev))))) >> 2


def gen2_stat(base, dv, ev, level, is_hp):
    core = (base + dv) * 2 + stat_exp_term(ev)
    val = (core * level) // 100 + 5
    return val + level + 5 if is_hp else val


def encode_text(text, length):
    table = {}
    table.update({chr(ord('A') + i): 0x80 + i for i in range(26)})
    table.update({chr(ord('a') + i): 0xA0 + i for i in range(26)})
    table.update({str(i): 0xF6 + i for i in range(10)})
    table.update({",": 0xF4, "'": 0xE0, "-": 0xE3, "?": 0xE6, "!": 0xE7,
                  ".": 0xE8, "/": 0xF3, "(": 0x9A, ")": 0x9B, " ": 0x7F})
    if len(text) >= length:
        # names at max length fill the field with no terminator
        return bytes(table.get(ch, 0x7F) for ch in text[:length])
    out = bytearray([0x50] * length)
    for i, ch in enumerate(text[:length - 1]):
        out[i] = table.get(ch, 0x7F)
    return bytes(out)


def species_id(s):
    if isinstance(s, int):
        return s
    return SPECIES_BY_NAME[s.upper()]


def move_id(m):
    if isinstance(m, int):
        return m
    name = m.upper()
    if name in MOVES_BY_NAME:
        return MOVES_BY_NAME[name]
    # PSYCHIC is named PSYCHIC_M in the disassembly (type-name collision)
    if name + "_M" in MOVES_BY_NAME:
        return MOVES_BY_NAME[name + "_M"]
    raise KeyError(name)


def build_mon(spec, trainer):
    sid = species_id(spec["species"])
    sp = SPECIES[sid]
    level = spec.get("level", 5)
    growth = sp["growth"]

    exp = spec.get("exp", exp_for_level(growth, level))

    dvspec = spec.get("dvs", 15)
    if isinstance(dvspec, int):
        dvvals = {k: dvspec for k in ("attack", "defense", "speed", "special")}
    else:
        dvvals = {k: dvspec.get(k, 15) for k in ("attack", "defense", "speed", "special")}
    dvbytes = (dvvals["attack"] << 12) | (dvvals["defense"] << 8) | \
              (dvvals["speed"] << 4) | dvvals["special"]

    sespec = spec.get("stat_exp", 0)
    if isinstance(sespec, int):
        se = [sespec] * 5
    else:
        se = [sespec.get(k, 0) for k in ("hp", "attack", "defense", "speed", "special")]

    moves = [move_id(m) for m in spec.get("moves", [])][:4]
    moves += [0] * (4 - len(moves))
    pp = [MOVES[m]["pp"] if m else 0 for m in moves]

    bs = sp["stats"]
    hpiv = ((dvvals["attack"] & 1) << 3) | ((dvvals["defense"] & 1) << 2) | \
           ((dvvals["speed"] & 1) << 1) | (dvvals["special"] & 1)
    stats = {
        "hp": gen2_stat(bs[0], hpiv, se[0], level, True),
        "attack": gen2_stat(bs[1], dvvals["attack"], se[1], level, False),
        "defense": gen2_stat(bs[2], dvvals["defense"], se[2], level, False),
        "speed": gen2_stat(bs[3], dvvals["speed"], se[3], level, False),
        "sp_attack": gen2_stat(bs[4], dvvals["special"], se[4], level, False),
        "sp_defense": gen2_stat(bs[5], dvvals["special"], se[4], level, False),
    }

    # box struct (32 bytes)
    box = bytearray(32)
    box[0] = sid
    box[1] = spec.get("item", 0)
    box[2:6] = bytes(moves)
    tid = spec.get("id", trainer.get("id", 0))
    box[6:8] = tid.to_bytes(2, "big")
    box[8:11] = exp.to_bytes(3, "big")
    for i in range(5):
        box[11 + i * 2: 13 + i * 2] = se[i].to_bytes(2, "big")
    box[21:23] = dvbytes.to_bytes(2, "big")
    box[23:27] = bytes(pp)
    box[27] = spec.get("happiness", 255)
    box[28] = spec.get("pokerus", 0)
    box[29] = ((spec.get("caught_time", 1) & 3) << 6) | (spec.get("caught_level", level) & 0x3F)
    box[30] = spec.get("caught_location", 0)
    box[31] = level

    # party extension (16 bytes)
    party_ext = bytearray(16)
    party_ext[0] = spec.get("status", 0)
    hp = stats["hp"] if spec.get("hp", "max") == "max" else spec["hp"]
    party_ext[2:4] = hp.to_bytes(2, "big")
    party_ext[4:6] = stats["hp"].to_bytes(2, "big")
    party_ext[6:8] = stats["attack"].to_bytes(2, "big")
    party_ext[8:10] = stats["defense"].to_bytes(2, "big")
    party_ext[10:12] = stats["speed"].to_bytes(2, "big")
    party_ext[12:14] = stats["sp_attack"].to_bytes(2, "big")
    party_ext[14:16] = stats["sp_defense"].to_bytes(2, "big")

    ot = encode_text(spec.get("ot", trainer.get("name", "DEVIN")), NAME_LENGTH)
    nick = encode_text(spec.get("nickname", sp["name"]), MON_NAME_LENGTH)
    return bytes(box), bytes(party_ext), ot, nick, sid


def build(spec, template_bytes):
    data = bytearray(template_bytes[:0x8000])
    version = spec.get("version", "crystal")
    L = LAYOUTS[version]

    trainer_spec = spec.get("trainer", {})
    t = L["trainer"]
    if "name" in trainer_spec:
        data[t + 2: t + 2 + PLAYER_NAME_LENGTH] = encode_text(trainer_spec["name"], PLAYER_NAME_LENGTH)
    if "id" in trainer_spec:
        data[t: t + 2] = trainer_spec["id"].to_bytes(2, "big")
    if "money" in trainer_spec:
        data[L["money"]: L["money"] + 3] = trainer_spec["money"].to_bytes(3, "big")
    if "badges_johto" in trainer_spec:
        data[L["johto_badges"]] = trainer_spec["badges_johto"]
    if "badges_kanto" in trainer_spec:
        data[L["johto_badges"] + 1] = trainer_spec["badges_kanto"]
    if "gender" in trainer_spec and L["gender"]:
        data[L["gender"]] = trainer_spec["gender"]
    tp = L["time_played"]
    if "playtime_hours" in trainer_spec:
        data[tp: tp + 2] = trainer_spec["playtime_hours"].to_bytes(2, "big")
    if "playtime_minutes" in trainer_spec:
        data[tp + 2] = trainer_spec["playtime_minutes"]

    # party
    if "party" in spec:
        entries = [build_mon(m, trainer_spec) for m in spec["party"][:6]]
        pofs = L["party"]
        count = len(entries)
        data[pofs] = count
        for i in range(7):
            data[pofs + 1 + i] = entries[i][4] if i < count else (0xFF if i == count else 0)
        structs = pofs + 8
        for i in range(6):
            if i < count:
                data[structs + i * PARTY_STRUCT_SIZE: structs + (i + 1) * PARTY_STRUCT_SIZE] = entries[i][0] + entries[i][1]
            else:
                data[structs + i * PARTY_STRUCT_SIZE: structs + (i + 1) * PARTY_STRUCT_SIZE] = bytes(PARTY_STRUCT_SIZE)
        ots = structs + 6 * PARTY_STRUCT_SIZE
        for i in range(6):
            data[ots + i * NAME_LENGTH: ots + (i + 1) * NAME_LENGTH] = entries[i][2] if i < count else bytes(NAME_LENGTH)
        nicks = ots + 6 * NAME_LENGTH
        for i in range(6):
            data[nicks + i * MON_NAME_LENGTH: nicks + (i + 1) * MON_NAME_LENGTH] = entries[i][3] if i < count else bytes(MON_NAME_LENGTH)

    # boxes
    if "boxes" in spec:
        box_size = 0x450
        for bstr, mons in spec["boxes"].items():
            b = int(bstr) - 1
            entries = [build_mon(m, trainer_spec) for m in mons[:MONS_PER_BOX]]
            if b < L["boxes_split"]:
                base = L["boxes_base1"] + b * box_size
            else:
                base = L["boxes_base2"] + (b - L["boxes_split"]) * box_size
            count = len(entries)
            data[base] = count
            for i in range(MONS_PER_BOX + 1):
                data[base + 1 + i] = entries[i][4] if i < count else (0xFF if i == count else 0)
            structs = base + 1 + MONS_PER_BOX + 1
            for i in range(MONS_PER_BOX):
                if i < count:
                    data[structs + i * BOX_STRUCT_SIZE: structs + (i + 1) * BOX_STRUCT_SIZE] = entries[i][0]
                else:
                    data[structs + i * BOX_STRUCT_SIZE: structs + (i + 1) * BOX_STRUCT_SIZE] = bytes(BOX_STRUCT_SIZE)
            ots = structs + MONS_PER_BOX * BOX_STRUCT_SIZE
            for i in range(MONS_PER_BOX):
                data[ots + i * NAME_LENGTH: ots + (i + 1) * NAME_LENGTH] = entries[i][2] if i < count else bytes(NAME_LENGTH)
            nicks = ots + MONS_PER_BOX * NAME_LENGTH
            for i in range(MONS_PER_BOX):
                data[nicks + i * MON_NAME_LENGTH: nicks + (i + 1) * MON_NAME_LENGTH] = entries[i][3] if i < count else bytes(MON_NAME_LENGTH)

    # dex
    for key, offkey in (("dex_caught", "dex_caught"), ("dex_seen", "dex_seen")):
        if key in spec:
            arr = bytearray(32)
            for n in spec[key]:
                arr[(n - 1) // 8] |= 1 << ((n - 1) % 8)
            data[L[offkey]: L[offkey] + 32] = arr

    # event flags
    if "event_flags" in spec:
        base = L["event_flags"]
        for bitstr, val in spec["event_flags"].items():
            bit = int(bitstr)
            if val:
                data[base + bit // 8] |= 1 << (bit % 8)
            else:
                data[base + bit // 8] &= ~(1 << (bit % 8)) & 0xFF

    # checksum: recompute and write both copies
    csum = sum(data[L["trainer"]: L["checksum_end"] + 1]) & 0xFFFF
    data[L["checksum_pos"]: L["checksum_pos"] + 2] = csum.to_bytes(2, "little")
    data[L["checksum_pos2"]: L["checksum_pos2"] + 2] = csum.to_bytes(2, "little")
    return bytes(data)


def main():
    args = sys.argv[1:]
    template_path = "saves/crystal.srm"
    if "--template" in args:
        i = args.index("--template")
        template_path = args[i + 1]
        del args[i:i + 2]
    spec = json.loads(Path(args[0]).read_text())
    template = Path(template_path).read_bytes()
    out = build(spec, template)
    Path(args[1]).write_bytes(out)
    print(f"built {args[1]} ({len(out)} bytes)")


if __name__ == "__main__":
    main()
