#!/usr/bin/env python3
"""Build Pokemon Gen 4 (Platinum) saves from a JSON spec.

Same template-mutation design as the Gen 1/2/3 builders. Loads a real save as
a template, applies the spec, rewrites BOTH partitions with correct footers,
counters and CRC16-CCITT checksums.

Usage: python gen4_save_builder.py spec.json out.sav [--template saves/platinum_vivek.sav]

mon = {
  "species": "INFERNAPE" or 392, "level": 50, "exp": 117360,
  "moves": ["FLAMETHROWER", ...] or [ids],   # pp defaults to max
  "ivs": {"hp": 31, ...} or 31,              # missing keys default 31
  "evs": {"hp": 0, ...} or int for all six,
  "nature": 10,                              # personality generated to match
  "item": 0, "ability": 0, "ot": "VIVEK", "ot_id": 0x01AE0134,
  "nickname": "INFERNO", "hp": "max", "status": 0,
  "met_level": 5, "personality": 0xDEADBEEF  # explicit override
}
"""
import json, math, struct, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from analyze_gen4 import (PT, STORED, PARTY_MON, BOXES, MONS_PER_BOX, PARTITION,
                          crc16_ccitt, crypt_array, unshuffle, BLOCK_POSITION,
                          u16, u32, load_charset)

DATA = json.loads((Path(__file__).parent / "gen4_data.json").read_text())
SPECIES = {int(k): v for k, v in DATA["species"].items()}
MOVES = {int(k): v for k, v in DATA["moves"].items()}
SPECIES_BY_NAME = {}
for k, v in SPECIES.items():
    SPECIES_BY_NAME.setdefault(v["name"], k)
MOVES_BY_NAME = {}
for k, v in MOVES.items():
    MOVES_BY_NAME.setdefault(v["name"], k)

INVERT = [0, 1, 2, 4, 3, 5, 6, 7, 12, 18, 13, 19, 8, 10, 14, 20,
          16, 22, 9, 11, 15, 21, 17, 23, 0, 1, 2, 4, 3, 5, 6, 7]

# growth rates: same formulas since gen1 (num/den n^3 + c2 n^2 + c1 n - sub)
GROWTH = {
    "EXP_RATE_MEDIUM_FAST": (1, 1, 0, 0, 0),
    "EXP_RATE_ERRATIC": None,  # piecewise — handled specially
    "EXP_RATE_FLUCTUATING": None,
    "EXP_RATE_MEDIUM_SLOW": (6, 5, -15, 100, 140),
    "EXP_RATE_FAST": (4, 5, 0, 0, 0),
    "EXP_RATE_SLOW": (5, 4, 0, 0, 0),
    # gen3+ names for slightly fast/slow became erratic/fluctuating? no —
    # gen4 rates: medium fast, erratic, fluctuating, medium slow, fast, slow
}


def exp_for_level(growth, level):
    n = max(1, level)
    if growth == "EXP_RATE_ERRATIC":
        if n <= 50:
            return n ** 3 * (100 - n) // 50
        if n <= 68:
            return n ** 3 * (150 - n) // 100
        if n <= 98:
            return n ** 3 * ((1911 - 10 * n) // 3) // 500
        return n ** 3 * (160 - n) // 100
    if growth == "EXP_RATE_FLUCTUATING":
        if n <= 15:
            return n ** 3 * ((n + 1) // 3 + 24) // 50
        if n <= 36:
            return n ** 3 * (n + 14) // 50
        return n ** 3 * (n // 2 + 32) // 50
    num, den, c2, c1, sub = GROWTH.get(growth, GROWTH["EXP_RATE_MEDIUM_SLOW"])
    return max(0, (num * n ** 3) // den + c2 * n * n + c1 * n - sub)


def gen4_stat(base, iv, ev, level, is_hp, nature_mod=1.0):
    val = ((2 * base + iv + ev // 4) * level) // 100
    if is_hp:
        return val + level + 10
    val += 5
    if nature_mod > 1:
        return val * 11 // 10
    if nature_mod < 1:
        return val * 9 // 10
    return val


def shuffle_fwd(shuf, sv):
    """Forward shuffle — inverse of analyze_gen4.unshuffle (uses invert table)."""
    inv = INVERT[sv]
    blocks = [shuf[i * 32:(i + 1) * 32] for i in range(4)]
    order = BLOCK_POSITION[inv * 4: inv * 4 + 4]
    perm = [0, 1, 2, 3]
    slot = [0, 1, 2, 3]
    for i in range(3):
        desired = order[i]
        j = slot[desired]
        if j == i:
            continue
        blocks[i], blocks[j] = blocks[j], blocks[i]
        perm[i], perm[j] = perm[j], perm[i]
        slot[perm[i]] = i
        slot[perm[j]] = j
    return b"".join(blocks)


def encrypt45(canonical):
    """Encrypt a canonical 136/236-byte pokemon struct. Inverse of decrypt45."""
    data = bytearray(canonical)
    pv = struct.unpack("<I", data[0:4])[0]
    chk = struct.unpack("<H", data[6:8])[0]
    sv = (pv >> 13) & 31
    body = shuffle_fwd(bytes(data[8:STORED]), sv)
    body = crypt_array(body, chk)
    out = bytes(data[:8]) + body
    if len(data) > STORED:
        out += crypt_array(bytes(data[STORED:PARTY_MON]), pv)
    return out


def encode_text(text, maxlen):
    table = load_charset()
    rev = {}
    for i, c in enumerate(table):
        if c and chr(c) not in rev:
            rev[chr(c)] = i
    out = [0] * maxlen
    for i, ch in enumerate(text[:maxlen]):
        out[i] = rev.get(ch, 0)
    # terminator after last char if room
    if len(text) < maxlen:
        out[len(text)] = 0xFFFF
    return b"".join(struct.pack("<H", c) for c in out)


def species_id(s):
    if isinstance(s, int):
        return s
    key = s.upper().replace(" ", "").replace("-", "").replace("_", "")
    if key in SPECIES_BY_NAME:
        return SPECIES_BY_NAME[key]
    raise KeyError(s)


def move_id(m):
    if isinstance(m, int):
        return m
    key = m.upper().replace(" ", "").replace("-", "").replace("_", "")
    if key in MOVES_BY_NAME:
        return MOVES_BY_NAME[key]
    raise KeyError(m)


def find_personality(nature):
    """Smallest personality with the requested nature (pv % 25)."""
    return nature  # pv = nature satisfies pv % 25 == nature trivially


def build_mon(spec, trainer):
    sid = species_id(spec["species"])
    sp = SPECIES[sid]
    level = spec.get("level", 5)
    exp = spec.get("exp", exp_for_level(sp["growth"], level))

    ivspec = spec.get("ivs", 31)
    if isinstance(ivspec, int):
        ivs = {k: ivspec for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")}
    else:
        ivs = {k: ivspec.get(k, 31) for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")}
    iv32 = (ivs["hp"] | (ivs["attack"] << 5) | (ivs["defense"] << 10) |
            (ivs["speed"] << 15) | (ivs["sp_attack"] << 20) | (ivs["sp_defense"] << 25))
    if "nickname" in spec:
        iv32 |= 0x80000000  # is-nicknamed bit

    evspec = spec.get("evs", 0)
    if isinstance(evspec, int):
        evs = {k: evspec for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")}
    else:
        evs = {k: evspec.get(k, 0) for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")}

    nature = spec.get("nature", 0)
    pv = spec.get("personality", find_personality(nature))
    plus, minus = nature // 5, nature % 5

    moves = [move_id(m) for m in spec.get("moves", [])][:4]
    moves += [0] * (4 - len(moves))
    pp = [MOVES[m]["pp"] if m else 0 for m in moves]

    bs = sp["stats"]
    keys = ["hp", "attack", "defense", "speed", "sp_attack", "sp_defense"]
    stats = {}
    for i, key in enumerate(keys):
        if key == "hp":
            stats[key] = gen4_stat(bs[0], ivs["hp"], evs["hp"], level, True)
        else:
            idx = i - 1
            mod = 1.1 if idx == plus and plus != minus else (0.9 if idx == minus and plus != minus else 1.0)
            stats[key] = gen4_stat(bs[i], ivs[key], evs[key], level, False, mod)

    canonical = bytearray(PARTY_MON)
    struct.pack_into("<I", canonical, 0, pv)
    # sanity u16 at 4 stays 0; checksum computed below
    struct.pack_into("<H", canonical, 8, sid)
    struct.pack_into("<H", canonical, 0x0A, spec.get("item", 0))
    otid = spec.get("ot_id", trainer.get("id", 0))
    struct.pack_into("<I", canonical, 0x0C, otid)
    struct.pack_into("<I", canonical, 0x10, exp)
    canonical[0x14] = spec.get("friendship", 70)
    canonical[0x15] = spec.get("ability", 0)
    canonical[0x17] = spec.get("language", 2)  # english
    evorder = ["hp", "attack", "defense", "speed", "sp_attack", "sp_defense"]
    for i, key in enumerate(evorder):
        canonical[0x18 + i] = min(255, evs[key])
    for i, mv in enumerate(moves):
        struct.pack_into("<H", canonical, 0x28 + i * 2, mv)
        canonical[0x30 + i] = pp[i]
    struct.pack_into("<I", canonical, 0x38, iv32)
    nick = encode_text(spec.get("nickname", sp["name"]), 11)
    canonical[0x48: 0x48 + 22] = nick[:22]
    ot = encode_text(spec.get("ot", trainer.get("name", "DEVIN")), 8)
    canonical[0x68: 0x68 + 16] = ot[:16]
    canonical[0x84] = spec.get("met_level", level) & 0x7F

    # checksum: u16 sum of all 64 u16s in the 128-byte body
    csum = 0
    for i in range(8, STORED, 2):
        csum = (csum + u16(canonical, i)) & 0xFFFF
    struct.pack_into("<H", canonical, 6, csum)

    # party extension
    struct.pack_into("<I", canonical, 0x88, spec.get("status", 0))
    canonical[0x8C] = level
    hp = stats["hp"] if spec.get("hp", "max") == "max" else spec["hp"]
    struct.pack_into("<H", canonical, 0x8E, hp)
    struct.pack_into("<H", canonical, 0x90, stats["hp"])
    struct.pack_into("<H", canonical, 0x92, stats["attack"])
    struct.pack_into("<H", canonical, 0x94, stats["defense"])
    struct.pack_into("<H", canonical, 0x96, stats["speed"])
    struct.pack_into("<H", canonical, 0x98, stats["sp_attack"])
    struct.pack_into("<H", canonical, 0x9A, stats["sp_defense"])

    return encrypt45(canonical)


def rewrite_block(data, offset, size, footer_size, counter):
    """Recompute footer fields + CRC for one block copy in-place."""
    base = offset + size - footer_size
    struct.pack_into("<I", data, base + 4, counter)
    blk = bytes(data[offset: offset + size - footer_size])
    crc = crc16_ccitt(blk)
    struct.pack_into("<H", data, offset + size - 2, crc)


def build(spec, template_bytes):
    data = bytearray(template_bytes[:0x80000])
    L = PT
    gsize, ssize = L["general_size"], L["storage_size"]

    # operate on partition 0 canonical offsets, then mirror to partition 1
    # (both copies identical: game accepts either — same lesson as gen3)
    trainer_spec = spec.get("trainer", {})
    t = L["trainer"]
    for part in (0, PARTITION):
        G = part  # general block base in file
        if "id" in trainer_spec:
            struct.pack_into("<I", data, G + t, trainer_spec["id"])
        if "name" in trainer_spec:
            data[G + t + 4: G + t + 4 + 16] = encode_text(trainer_spec["name"], 8)
        if "money" in trainer_spec:
            struct.pack_into("<I", data, G + t + 0x14, trainer_spec["money"])
        if "badges" in trainer_spec:
            data[G + t + 0x1A] = trainer_spec["badges"]
        if "playtime_hours" in trainer_spec:
            struct.pack_into("<H", data, G + t + 0x22, trainer_spec["playtime_hours"])
        if "playtime_minutes" in trainer_spec:
            data[G + t + 0x24] = trainer_spec["playtime_minutes"]

        if "party" in spec:
            pofs = G + L["party"]
            mons = spec["party"][:6]
            struct.pack_into("<I", data, pofs - 4, len(mons))
            for i in range(6):
                start = pofs + i * PARTY_MON
                if i < len(mons):
                    data[start: start + PARTY_MON] = build_mon(mons[i], trainer_spec)
                else:
                    data[start: start + PARTY_MON] = bytes(PARTY_MON)

        if "boxes" in spec:
            sofs = part + gsize + 4
            boxsize = MONS_PER_BOX * STORED
            for bstr, mons in spec["boxes"].items():
                b = int(bstr) - 1
                entries = [build_mon(m, trainer_spec)[:STORED] for m in mons[:MONS_PER_BOX]]
                for i in range(MONS_PER_BOX):
                    start = sofs + b * boxsize + i * STORED
                    if i < len(entries):
                        data[start: start + STORED] = entries[i]
                    else:
                        data[start: start + STORED] = bytes(STORED)

        if "vars" in spec:
            vw = L["event_work"]
            for kstr, val in spec["vars"].items():
                struct.pack_into("<H", data, G + vw + int(kstr) * 2, val)
        if "flags" in spec:
            vf = L["event_flag"]
            for bitstr, val in spec["flags"].items():
                bit = int(bitstr)
                if val:
                    data[G + vf + bit // 8] |= 1 << (bit % 8)
                else:
                    data[G + vf + bit // 8] &= ~(1 << (bit % 8)) & 0xFF

    # counters: read current max, bump by 1, write both partitions identically
    c0 = u32(data, 0 + gsize - 0x14 + 4)
    c1 = u32(data, PARTITION + gsize - 0x14 + 4)
    counter = max(c0, c1) + 1
    for part in (0, PARTITION):
        rewrite_block(data, part, gsize, L["footer_size"], counter)
        rewrite_block(data, part + gsize, ssize, L["footer_size"], counter)
    return bytes(data)


def main():
    args = sys.argv[1:]
    template_path = "saves/platinum_vivek.sav"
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
