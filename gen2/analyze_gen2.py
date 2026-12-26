#!/usr/bin/env python3
"""Parse Pokemon Gen 2 (Gold/Silver/Crystal) 32 KiB .sav/.srm files.

Validated against real saves. International versions (GS and Crystal layouts);
Japanese/Korean offsets exist in the offset tables but are untested.

Format references: pokecrystal ram/sram.asm + ram/wram.asm (authoritative),
cross-checked with PKHeX SAV2/SAV2Offsets.
"""
import sys
from pathlib import Path

SAVE_SIZE = 0x8000

# international offset tables (from PKHeX SAV2Offsets, verified against pokecrystal)
LAYOUTS = {
    "gold/silver": {
        "options": 0x2000, "trainer": 0x2009, "rival": 0x2021,
        "time_played": 0x2053, "money": 0x23DB, "johto_badges": 0x23E4,
        "box_index": 0x2724, "box_names": 0x2727, "party": 0x288A,
        "dex_caught": 0x2A4C, "dex_seen": 0x2A6C, "cur_box": 0x2D6C,
        "gender": None, "checksum_end": 0x2D68, "checksum_pos": 0x2D69,
        "checksum_pos2": 0x7E6D, "event_flags": 0x2724 - 0x105,
        "pouch_tmhm": 0x23E6, "pouch_item": 0x241F, "pouch_key": 0x2449,
        "pouch_ball": 0x2464, "pouch_pc": 0x247E,
        "boxes_split": 7, "boxes_base1": 0x4000, "boxes_base2": 0x6000,
    },
    "crystal": {
        "options": 0x2000, "trainer": 0x2009, "rival": 0x2021,
        "time_played": 0x2052, "money": 0x23DC, "johto_badges": 0x23E5,
        "box_index": 0x2700, "box_names": 0x2703, "party": 0x2865,
        "dex_caught": 0x2A27, "dex_seen": 0x2A47, "cur_box": 0x2D10,
        "gender": 0x3E3D, "checksum_end": 0x2B82, "checksum_pos": 0x2D0D,
        "checksum_pos2": 0x1F0D, "event_flags": 0x2700 - 0x100,
        "pouch_tmhm": 0x23E7, "pouch_item": 0x2420, "pouch_key": 0x244A,
        "pouch_ball": 0x2465, "pouch_pc": 0x247F,
        "boxes_split": 7, "boxes_base1": 0x4000, "boxes_base2": 0x6000,
    },
}

NAME_LENGTH = 11      # gen2 uses NAME_LENGTH=11 for OT names (!= PLAYER_NAME_LENGTH=8)
PLAYER_NAME_LENGTH = 8
MON_NAME_LENGTH = 11  # 10 chars + terminator
MONS_PER_BOX = 20
NUM_BOXES = 14
BOX_STRUCT_SIZE = 32
PARTY_STRUCT_SIZE = 48
# box list: count(1) + species(21) + 20*32 mons + 20*8 OTs + 20*11 nicks
BOX_LIST_SIZE = 1 + (MONS_PER_BOX + 1) + MONS_PER_BOX * BOX_STRUCT_SIZE + \
                MONS_PER_BOX * NAME_LENGTH + MONS_PER_BOX * MON_NAME_LENGTH

# gen2 text encoding (same base as gen1)
CHARS = {}
CHARS.update({0x80 + i: chr(ord('A') + i) for i in range(26)})
CHARS.update({0xA0 + i: chr(ord('a') + i) for i in range(26)})  # 0xa0-0xb9 a-z
CHARS.update({0xF6 + i: str(i) for i in range(10)})
CHARS.update({0x50: None})  # terminator
PUNCT = {0xF4: ',', 0x9D: ';', 0xE0: "'", 0xE3: '-', 0xE6: '?', 0xE7: '!',
         0xEF: '(m)', 0xF5: '(f)', 0xE8: '.', 0xF3: '/', 0xF0: '$',
         0x9A: '(', 0x9B: ')', 0x7F: ' '}
CHARS.update(PUNCT)


def decode_text(raw: bytes) -> str:
    out = []
    for b in raw:
        if b == 0x50:
            break
        ch = CHARS.get(b)
        if ch:
            out.append(ch)
        elif b == 0x00:
            break
    return ''.join(out)


def le16(d, o):
    return d[o] | (d[o + 1] << 8)


def be16(d, o):
    return (d[o] << 8) | d[o + 1]


def checksum(data, layout):
    return sum(data[layout["trainer"]:layout["checksum_end"] + 1]) & 0xFFFF


def detect_version(data):
    """Crystal vs Gold/Silver by checksum validity."""
    results = {}
    for ver, layout in LAYOUTS.items():
        expect = checksum(data, layout)
        a1 = le16(data, layout["checksum_pos"])
        a2 = le16(data, layout["checksum_pos2"])
        results[ver] = (expect == a1, expect == a2, expect, a1, a2)
    for ver, (ok1, ok2, *_rest) in results.items():
        if ok1 or ok2:
            return ver, results
    return "unknown", results


def parse_boxmon(raw):
    species = raw[0]
    if species == 0 or species == 0xFF:
        return None
    return {
        "species": species,
        "item": raw[1],
        "moves": list(raw[2:6]),
        "id": be16(raw, 6),
        "exp": int.from_bytes(raw[8:11], "big"),
        "stat_exp": [be16(raw, 11 + i * 2) for i in range(5)],
        "dvs": be16(raw, 21),
        "pp": list(raw[23:27]),
        "happiness": raw[27],
        "pokerus": raw[28],
        "caught_level": raw[29] & 0x3F,
        "caught_time": raw[29] >> 6,
        "caught_location": raw[30],
        "level": raw[31],
    }


def parse_party_mon(raw):
    base = parse_boxmon(raw[:32])
    if base is None:
        return None
    base.update({
        "status": raw[32],
        "hp": be16(raw, 34),
        "max_hp": be16(raw, 36),
        "stats": {"attack": be16(raw, 38), "defense": be16(raw, 40),
                  "speed": be16(raw, 42), "sp_attack": be16(raw, 44),
                  "sp_defense": be16(raw, 46)},
    })
    return base


def parse_save(data):
    ver, detect_info = detect_version(data)
    if ver == "unknown":
        ver = "crystal"  # fall back
    L = LAYOUTS[ver]

    trainer_name = decode_text(data[L["trainer"] + 2: L["trainer"] + 2 + PLAYER_NAME_LENGTH])
    trainer_id = be16(data, L["trainer"])
    money = int.from_bytes(data[L["money"]:L["money"] + 3], "big")
    badges = data[L["johto_badges"]:L["johto_badges"] + 2]

    # party: count + species list + 6 party structs + OTs + nicknames
    pofs = L["party"]
    party_count = data[pofs]
    party = []
    for i in range(min(party_count, 6)):
        mon = parse_party_mon(data[pofs + 8 + i * PARTY_STRUCT_SIZE: pofs + 8 + (i + 1) * PARTY_STRUCT_SIZE])
        if mon:
            ot = decode_text(data[pofs + 8 + 6 * PARTY_STRUCT_SIZE + i * NAME_LENGTH:
                                  pofs + 8 + 6 * PARTY_STRUCT_SIZE + (i + 1) * NAME_LENGTH])
            nick = decode_text(data[pofs + 8 + 6 * PARTY_STRUCT_SIZE + 6 * NAME_LENGTH + i * MON_NAME_LENGTH:
                                    pofs + 8 + 6 * PARTY_STRUCT_SIZE + 6 * NAME_LENGTH + (i + 1) * MON_NAME_LENGTH])
            mon["ot"] = ot
            mon["nickname"] = nick
            party.append(mon)

    # boxes
    boxes = []
    for b in range(NUM_BOXES):
        if b < L["boxes_split"]:
            base = L["boxes_base1"] + b * (BOX_LIST_SIZE + 2)
        else:
            base = L["boxes_base2"] + (b - L["boxes_split"]) * (BOX_LIST_SIZE + 2)
        count = min(data[base], MONS_PER_BOX)
        mons = []
        for i in range(count):
            mon = parse_boxmon(data[base + 1 + 21 + i * BOX_STRUCT_SIZE:
                                    base + 1 + 21 + (i + 1) * BOX_STRUCT_SIZE])
            if mon:
                otofs = base + 1 + 21 + MONS_PER_BOX * BOX_STRUCT_SIZE + i * NAME_LENGTH
                nickofs = base + 1 + 21 + MONS_PER_BOX * BOX_STRUCT_SIZE + MONS_PER_BOX * NAME_LENGTH + i * MON_NAME_LENGTH
                mon["ot"] = decode_text(data[otofs:otofs + NAME_LENGTH])
                mon["nickname"] = decode_text(data[nickofs:nickofs + MON_NAME_LENGTH])
                mons.append(mon)
        name = decode_text(data[L["box_names"] + b * 9: L["box_names"] + (b + 1) * 9])
        boxes.append({"number": b + 1, "name": name, "count": count, "pokemon": mons})

    dex_caught = sum(bin(x).count("1") for x in data[L["dex_caught"]:L["dex_caught"] + 32])
    dex_seen = sum(bin(x).count("1") for x in data[L["dex_seen"]:L["dex_seen"] + 32])

    # playtime: cap byte, hours dw(big endian?), minutes, seconds, frames
    tp = L["time_played"]
    # hours are stored big-endian directly at the offset (validated against
    # real saves: silver midgame reads 15:37, crystal completionist 223:06)
    playtime = {"cap": data[tp - 1], "hours": be16(data, tp),
                "minutes": data[tp + 2], "seconds": data[tp + 3]}

    expect = checksum(data, L)
    valid = expect == le16(data, L["checksum_pos"]) or expect == le16(data, L["checksum_pos2"])

    return {
        "version": ver,
        "checksum_valid": valid,
        "detect_info": {k: v[:2] for k, v in detect_info.items()},
        "trainer": {"name": trainer_name, "id": trainer_id, "money": money,
                    "playtime": playtime,
                    "gender": ("female" if data[L["gender"]] else "male") if L["gender"] else "n/a",
                    "badges_johto": bin(badges[0]).count("1"),
                    "badges_kanto": bin(badges[1]).count("1")},
        "party": party,
        "party_count": party_count,
        "boxes": boxes,
        "pokedex": {"caught": dex_caught, "seen": dex_seen},
        "event_flags_offset": L["event_flags"],
    }


def summarize(r):
    t = r["trainer"]
    lines = [
        f"version={r['version']} checksum={'VALID' if r['checksum_valid'] else 'INVALID'}",
        f"trainer={t['name']!r} id={t['id']} money={t['money']} "
        f"time={t['playtime']['hours']}:{t['playtime']['minutes']:02} "
        f"badges={t['badges_johto']}+{t['badges_kanto']} dex={r['pokedex']['caught']}/{r['pokedex']['seen']}",
        f"party({r['party_count']}): " + ", ".join(
            f"{m['nickname'] or m['species']}(#{m['species']} L{m['level']})" for m in r["party"]),
        "boxes: " + ", ".join(f"{b['name'] or b['number']}:{b['count']}" for b in r["boxes"] if b["count"]),
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "saves/crystal.srm"
    data = Path(target).read_bytes()[:SAVE_SIZE]
    print(summarize(parse_save(data)))
