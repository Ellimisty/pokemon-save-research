#!/usr/bin/env python3
"""Parser/inspector for Pokémon Generation 3 (Ruby/Sapphire/Emerald/FireRed/
LeafGreen) 128 KiB battery saves.

Layout (verified against the pret decompilations — see reference/):
  - 32 flash sectors of 4 KiB: 3968 bytes data + 128 byte footer.
  - Footer: u16 id @0xFF4, u16 checksum @0xFF6, u32 signature @0xFF8
    (must be 0x08012025), u32 counter @0xFFC.
  - Sectors 0-13 = save slot A, 14-27 = slot B (rotated within the slot);
    28-29 Hall of Fame, 30 Trainer Hill, 31 Recorded Battle.
  - Slot with the higher counter is current.
  - Logical blocks reassembled by sector id: sector 0 = SaveBlock2,
    1-4 = SaveBlock1, 5-13 = Pokémon storage.
  - Sector checksum: sum of little-endian u32 words over the chunk, folded
    to 16 bits.  Chunk sizes depend on the game version's struct sizes,
    so they are brute-forced (which doubles as version detection).

Run: python analyze_gen3.py [save ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SAVE_SIZE = 0x20000  # 128 KiB
SECTOR_SIZE = 0x1000
SECTOR_DATA_SIZE = 3968
NUM_SECTORS_PER_SLOT = 14
SIGNATURE = 0x08012025

SPECIES_NAMES = json.loads((Path(__file__).with_name("species_names_gen3.json")).read_text())

# Substruct permutation: personality % 24 -> substruct type at positions 0-3
# (SUBSTRUCT_CASE table in pokeemerald src/pokemon.c).
SUBSTRUCT_PERM = [
    (0,1,2,3),(0,1,3,2),(0,2,1,3),(0,3,1,2),(0,2,3,1),(0,3,2,1),
    (1,0,2,3),(1,0,3,2),(2,0,1,3),(3,0,1,2),(2,0,3,1),(3,0,2,1),
    (1,2,0,3),(1,3,0,2),(2,1,0,3),(3,1,0,2),(2,3,0,1),(3,2,0,1),
    (1,2,3,0),(1,3,2,0),(2,1,3,0),(3,1,2,0),(2,3,1,0),(3,2,1,0),
]

# Cross-version SaveBlock offsets, extracted from the decompilations'
# struct definitions (see reference/*.h).  rse offsets are shared unless noted.
LAYOUTS = {
    "emerald": {
        "sb1": {"party_count": 0x234, "party": 0x238, "money": 0x490, "coins": 0x494,
                "pc_items": 0x498, "bag_items": 0x560, "bag_keyitems": 0x5D8,
                "bag_pokeballs": 0x650, "bag_tmhm": 0x690, "bag_berries": 0x790,
                "flags": 0x1270, "vars": 0x139C},
    },
    "ruby/sapphire": {
        "sb1": {"party_count": 0x234, "party": 0x238, "money": 0x490, "coins": 0x494,
                "pc_items": 0x498, "bag_items": 0x560, "bag_keyitems": 0x5D0,
                "bag_pokeballs": 0x600, "bag_tmhm": 0x640, "bag_berries": 0x740,
                "flags": 0x1220, "vars": 0x1340},
    },
    "firered/leafgreen": {
        "sb1": {"party_count": 0x034, "party": 0x038, "money": 0x290, "coins": 0x294,
                "pc_items": 0x298, "bag_items": 0x310, "bag_keyitems": 0x3B8,
                "bag_pokeballs": 0x430, "bag_tmhm": 0x464, "bag_berries": 0x54C,
                "flags": 0xEE0, "vars": 0x1000},
    },
}


def le16(data, off):
    return data[off] | (data[off + 1] << 8)


def le32(data, off):
    return le16(data, off) | (le16(data, off + 2) << 16)


# ---------------------------------------------------------------------------
# Gen 3 text encoding (charmap.txt): the common ranges.
# ---------------------------------------------------------------------------

G3_CHARS = {}
for i in range(26):
    G3_CHARS[0xBB + i] = chr(ord('A') + i)
    G3_CHARS[0xD5 + i] = chr(ord('a') + i)
for i in range(10):
    G3_CHARS[0xA1 + i] = str(i)
G3_CHARS.update({
    0x00: ' ', 0xAB: '!', 0xAC: '?', 0xAD: '.', 0xAE: '-', 0xB1: "'",
    0xB2: "'", 0xB4: "'", 0xB0: '…', 0xF0: '¥', 0x35: '/', 0x36: ',',
    0x37: '(', 0x38: ')', 0x1B: 'é', 0x2A: 'º', 0x2B: 'ª', 0x51: '<PKMN>',
    0x06: 'ä', 0x08: 'ë', 0x0C: 'Ï', 0x16: 'à', 0x23: 'ó', 0x24: 'ô',
    0xB5: '♂', 0xB6: '♀', 0xB7: '¥' if False else '&', 0xB8: '×',
})


def decode_text(raw: bytes) -> str:
    out = []
    for b in raw:
        if b == 0xFF or b == 0xFE:
            break
        out.append(G3_CHARS.get(b, f"⟨{b:02X}⟩"))
    return "".join(out).rstrip()


# ---------------------------------------------------------------------------
# Sector layer
# ---------------------------------------------------------------------------

def parse_sectors(data: bytes) -> list[dict]:
    sectors = []
    for i in range(32):
        base = i * SECTOR_SIZE
        footer = base + 0xFF4
        sectors.append({
            "index": i,
            "data": data[base:base + SECTOR_DATA_SIZE],
            "id": le16(data, footer),
            "checksum": le16(data, footer + 2),
            "signature": le32(data, footer + 4),
            "counter": le32(data, footer + 8),
        })
    return sectors


def checksum_words(data: bytes) -> list[int]:
    """Prefix sums of the folded u32 checksum, per 4-byte word."""
    out = [0]
    total = 0
    for i in range(0, len(data) - 3, 4):
        total += le32(data, i)
        folded = ((total >> 16) + (total & 0xFFFF)) & 0xFFFF
        out.append(folded)
    return out


def detect_chunk_sizes(sector: dict) -> list[int]:
    """All chunk sizes (multiple of 4) for which the checksum is valid."""
    if sector["signature"] != SIGNATURE:
        return []
    prefixes = checksum_words(sector["data"])
    want = sector["checksum"]
    return [n * 4 for n, folded in enumerate(prefixes) if n > 0 and folded == want]


def select_slot(sectors: list[dict]) -> dict:
    slots = []
    for slot in range(2):
        members = sectors[slot * 14:(slot + 1) * 14]
        signed = [s for s in members if s["signature"] == SIGNATURE]
        counter = max((s["counter"] for s in signed), default=0)
        slots.append({"slot": slot, "counter": counter, "sectors": members})
    current = max(slots, key=lambda s: s["counter"])
    return {"current": current["slot"], "counter": current["counter"],
            "sectors": current["sectors"], "slots": slots}


def assemble_blocks(slot_sectors: list[dict]) -> dict:
    """Concatenate sector data areas by logical sector id."""
    by_id = {s["id"]: s["data"] for s in slot_sectors if s["signature"] == SIGNATURE and s["id"] < 14}
    sb2 = by_id.get(0, bytes(SECTOR_DATA_SIZE))
    sb1 = b"".join(by_id.get(i, bytes(SECTOR_DATA_SIZE)) for i in range(1, 5))
    storage = b"".join(by_id.get(i, bytes(SECTOR_DATA_SIZE)) for i in range(5, 14))
    return {"sb2": sb2, "sb1": sb1, "storage": storage, "ids_present": sorted(by_id)}


# ---------------------------------------------------------------------------
# Pokémon decryption
# ---------------------------------------------------------------------------

def decrypt_boxmon(raw: bytes) -> dict:
    personality = le32(raw, 0)
    ot_id = le32(raw, 4)
    key = personality ^ ot_id
    nickname = decode_text(raw[8:18])
    language = raw[18]
    flags = raw[19]
    ot_name = decode_text(raw[20:27])
    markings = raw[27]
    checksum = le16(raw, 28)

    secure = bytearray(raw[32:80])
    for i in range(0, 48, 4):
        word = le32(secure, i) ^ key
        secure[i:i + 4] = word.to_bytes(4, "little")

    calc = sum(le16(secure, i) for i in range(0, 48, 2)) & 0xFFFF
    # SUBSTRUCT_CASE(n, v1..v4) in the decompilation means: substruct TYPE t
    # is stored at POSITION vt (verified against the macro body in
    # pokeemerald src/pokemon.c — easy to read backwards).
    perm = SUBSTRUCT_PERM[personality % 24]
    subs = {}
    for stype, pos in enumerate(perm):
        subs[stype] = bytes(secure[pos * 12:(pos + 1) * 12])

    s0, s1, s2, s3 = subs[0], subs[1], subs[2], subs[3]
    species = le16(s0, 0)
    iv_bits = le32(s3, 4)
    ivs = [(iv_bits >> (i * 5)) & 0x1F for i in range(6)]
    result = {
        "species": species,
        "species_name": SPECIES_NAMES[species - 1] if 1 <= species <= len(SPECIES_NAMES) else f"#{species}",
        "held_item": le16(s0, 2),
        "experience": le32(s0, 4),
        "pp_bonuses": s0[8],
        "friendship": s0[9],
        "moves": [le16(s1, i * 2) for i in range(4)],
        "pp": list(s1[8:12]),
        "evs": {"hp": s2[0], "attack": s2[1], "defense": s2[2],
                "speed": s2[3], "sp_attack": s2[4], "sp_defense": s2[5]},
        "contest": {"cool": s2[6], "beauty": s2[7], "cute": s2[8],
                    "smart": s2[9], "tough": s2[10], "feel": s2[11]},
        "pokerus": s3[0],
        "met_location": s3[1],
        "met_level": le16(s3, 2) & 0x7F,
        "met_game": (le16(s3, 2) >> 7) & 0xF,
        "pokeball": (le16(s3, 3) >> 3) & 0xF,
        "ivs": {"hp": ivs[0], "attack": ivs[1], "defense": ivs[2],
                "speed": ivs[3], "sp_attack": ivs[4], "sp_defense": ivs[5]},
        "is_egg": bool((iv_bits >> 30) & 1),
        "ability_bit": (iv_bits >> 31) & 1,
        "personality": personality,
        "ot_id": ot_id,
        "ot_name": ot_name,
        "nickname": nickname,
        "language": language,
        "markings": markings,
        "has_species": bool(flags & 2),
        "checksum_ok": calc == checksum,
    }
    return result


def parse_party_mon(raw100: bytes) -> dict:
    mon = decrypt_boxmon(raw100[:80])
    mon["status"] = le32(raw100, 80)
    mon["level"] = raw100[84]
    mon["hp"] = {"current": le16(raw100, 86), "maximum": le16(raw100, 88)}
    mon["stats"] = {"attack": le16(raw100, 90), "defense": le16(raw100, 92),
                    "speed": le16(raw100, 94), "sp_attack": le16(raw100, 96),
                    "sp_defense": le16(raw100, 98)}
    return mon


# ---------------------------------------------------------------------------
# Version detection + high-level parse
# ---------------------------------------------------------------------------

def detect_version(chunk_sizes: dict[int, list[int]], blocks: dict) -> str:
    """Hybrid detection.  Primary: the sector-0 checksum boundary — the
    smallest chunk size whose checksum matches is a fingerprint of the
    SaveBlock2 struct size (Emerald 3884, FRLG 3876, RS ~1396; padding is
    zero-filled so RS saves always match at or below 1396).  Tiebreak:
    whether raw/encrypted money+coins decode into legal ranges."""
    sb1, sb2 = blocks["sb1"], blocks["sb2"]
    size0 = min(chunk_sizes.get(0, [0]))

    def money_ok(key_off, money_off, coins_off):
        key = le32(sb2, key_off) if key_off else 0
        return (le32(sb1, money_off) ^ key) <= 999999 and                (le16(sb1, coins_off) ^ (key & 0xFFFF)) <= 9999

    rs_shape = 0 < size0 <= 0x574 + 4
    em_hit = abs(size0 - 0xF2C) <= 4
    fr_hit = abs(size0 - 0xF24) <= 4

    # exact struct-boundary hits are decisive
    if em_hit and not fr_hit:
        return "emerald"
    if fr_hit and not em_hit:
        return "firered/leafgreen"

    if rs_shape:
        # RS shape, but money probes arbitrate RS vs unlucky small-match
        if money_ok(0xAC, 0x490, 0x494) and not money_ok(0, 0x490, 0x494):
            return "emerald"
        return "ruby/sapphire"

    # fall back to money probes alone
    if money_ok(0xF20, 0x290, 0x294):
        return "firered/leafgreen"
    if money_ok(0xAC, 0x490, 0x494):
        return "emerald"
    if money_ok(0, 0x490, 0x494):
        return "ruby/sapphire"
    return "unknown"


def parse_items(data: bytes, offset: int, count: int, qty_key: int = 0) -> list[dict]:
    # bag quantities are XOR-encrypted with the save encryption key (low 16 bits)
    # in Emerald/FRLG; PC quantities and all of RS are stored raw
    out = []
    for i in range(count):
        item, qty = le16(data, offset + i * 4), le16(data, offset + i * 4 + 2)
        if item:
            out.append({"item": item, "quantity": qty ^ qty_key})
    return out


def parse_save(data: bytes) -> dict:
    sectors = parse_sectors(data)
    slot_info = select_slot(sectors)
    blocks = assemble_blocks(slot_info["sectors"])

    chunk_sizes = {}
    for s in slot_info["sectors"]:
        sizes = detect_chunk_sizes(s)
        if sizes:
            chunk_sizes[s["id"]] = sizes

    version = detect_version(chunk_sizes, blocks)
    layout = LAYOUTS.get(version, LAYOUTS["emerald"])
    sb2, sb1, storage = blocks["sb2"], blocks["sb1"], blocks["storage"]
    L = layout["sb1"]

    if version == "ruby/sapphire":
        enc_key = 0  # RS does not encrypt money/coins
    elif version == "firered/leafgreen":
        enc_key = le32(sb2, 0xF20)
    else:
        enc_key = le32(sb2, 0xAC)
    qty_key = enc_key & 0xFFFF
    money = le32(sb1, L["money"]) ^ enc_key
    coins = le16(sb1, L["coins"]) ^ (enc_key & 0xFFFF if version != "ruby/sapphire" else 0)
    if version == "ruby/sapphire":
        coins = le16(sb1, L["coins"])

    party_count = min(sb1[L["party_count"]], 6)
    party = []
    for i in range(party_count):
        raw = sb1[L["party"] + i * 100: L["party"] + (i + 1) * 100]
        if len(raw) == 100:
            party.append(parse_party_mon(raw))

    boxes = []
    for b in range(14):
        mons = []
        for slot in range(30):
            base = 4 + (b * 30 + slot) * 80
            raw = storage[base:base + 80]
            if len(raw) < 80:
                continue
            mon = decrypt_boxmon(raw)
            if mon["species"] and mon["has_species"]:
                mons.append({**mon, "slot": slot})
        name = decode_text(storage[0x8344 + b * 9: 0x8344 + (b + 1) * 9])
        boxes.append({"number": b + 1, "name": name, "count": len(mons), "pokemon": mons})

    dex_owned = sum(bin(b).count("1") for b in sb2[0x28:0x5C])
    dex_seen = sum(bin(b).count("1") for b in sb2[0x5C:0x90])

    return {
        "version_detected": version,
        "slot": {"current": slot_info["current"], "counter": slot_info["counter"],
                 "sector_ids": blocks["ids_present"],
                 "chunk_sizes": {str(k): v[:3] for k, v in sorted(chunk_sizes.items())}},
        "trainer": {
            "name": decode_text(sb2[0:8]),
            "gender": "female" if sb2[8] else "male",
            "id": le32(sb2, 0xA) & 0xFFFF,
            "secret_id": le16(sb2, 0xC),
            "playtime": {"hours": le16(sb2, 0xE), "minutes": sb2[0x10],
                         "seconds": sb2[0x11], "frames": sb2[0x12]},
            "money": money,
            "coins": coins,
        },
        "pokedex": {"owned": dex_owned, "seen": dex_seen,
                    "national": sb2[0x1A] == 0xDA},
        "position": {"x": le16(sb1, 0), "y": le16(sb1, 2)},
        "party_count": party_count,
        "party": party,
        "boxes": boxes,
        "inventory": {
            "pc": parse_items(sb1, L["pc_items"], 50),
            "items": parse_items(sb1, L["bag_items"], 20, qty_key),
            "key_items": parse_items(sb1, L["bag_keyitems"], 20, qty_key),
            "pokeballs": parse_items(sb1, L["bag_pokeballs"], 16, qty_key),
            "tmhm": parse_items(sb1, L["bag_tmhm"], 64, qty_key),
            "berries": parse_items(sb1, L["bag_berries"], 46, qty_key),
        },
        "progression": {
            "flags_offset": L["flags"],
            "vars_offset": L["vars"],
            "flag_bytes": sb1[L["flags"]:L["flags"] + 0xC0].hex(),
            "vars": [le16(sb1, L["vars"] + i * 2) for i in range(10)],
        },
    }


def summarize(result: dict) -> str:
    t = result["trainer"]
    lines = [
        f"version={result['version_detected']} slot={result['slot']['current']} counter={result['slot']['counter']}",
        f"trainer={t['name']!r} ({t['gender']}) id={t['id']} sid={t['secret_id']} "
        f"time={t['playtime']['hours']}:{t['playtime']['minutes']:02}:{t['playtime']['seconds']:02}",
        f"money={t['money']} coins={t['coins']} dex owned/seen={result['pokedex']['owned']}/{result['pokedex']['seen']}",
        f"party ({result['party_count']}): " + ", ".join(
            f"{m['species_name']} L{m['level']}{'' if m['checksum_ok'] else ' [BAD CHECKSUM]'}" for m in result["party"]),
        f"boxes: " + ", ".join(f"{b['name'] or b['number']}:{b['count']}" for b in result["boxes"] if b["count"]),
        f"bag items={len(result['inventory']['items'])} key={len(result['inventory']['key_items'])} "
        f"balls={len(result['inventory']['pokeballs'])} tmhm={len(result['inventory']['tmhm'])} berries={len(result['inventory']['berries'])}",
    ]
    bad = sum(1 for b in result["boxes"] for m in b["pokemon"] if not m["checksum_ok"])
    lines.append(f"checksum failures in boxes: {bad}")
    return "\n".join(lines)


def main(argv):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    paths = argv[1:] or sorted(str(p) for p in (Path(__file__).parent / "saves").glob("*.sav"))
    for path in paths:
        data = Path(path).read_bytes()[:SAVE_SIZE]
        print(f"===== {Path(path).name} ({len(data)} bytes)")
        try:
            print(summarize(parse_save(data)))
        except Exception as e:
            print(f"  parse error: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
