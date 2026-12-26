#!/usr/bin/env python3
"""Manufacture Pokémon Gen 3 (Ruby/Sapphire/Emerald/FireRed/LeafGreen) .sav
files from a JSON spec, using the same template-mutation approach as the
Gen 1 builder.

Spec format (all sections optional):

{
  "template": "emerald.sav",        // in templates/ or saves/ dir; version
                                    // is auto-detected from the template
  "trainer": {
    "name": "LANCE", "gender": "male", "id": 12345, "secret_id": 54321,
    "money": 500000, "coins": 500,
    "playtime": {"hours": 100, "minutes": 30, "seconds": 0}
  },
  "pokedex": {"owned": [1, 252], "seen": ["treecko", 406]},
  "bag": {
    "items": [["POTION", 10], ["MASTER_BALL", 1]],
    "key_items": [["MACH_BIKE", 1]],
    "pokeballs": [["POKE_BALL", 20]],
    "tmhm": [["TM01", 1], ["HM03", 1]],
    "berries": [["ORAN_BERRY", 5]],
    "pc": [["RARE_CANDY", 99]]
  },
  "party": [
    {
      "species": "rayquaza", "level": 70,
      "moves": ["DRAGON_CLAW", "FLY"],       // default: up to 4, no default moves known — specify
      "ivs": {"hp": 31, ...},                // default 15ish fixed
      "evs": {"attack": 252, ...},           // default 0
      "nature": "adamant",                   // picks personality accordingly
      "personality": 123456789,              // or set directly
      "shiny": false,                        // when picking personality
      "ot": "LANCE", "nickname": "SKY",
      "held_item": "LEFTOVERS",
      "pokeball": "ULTRA_BALL",
      "met_level": 70, "met_location": 69,
      "friendship": 70, "ability_bit": 0,
      "hp": "full"
    }
  ],
  "boxes": {"1": [ ...pokemon specs... ]},
  "position": {"x": 10, "y": 20},
  "progression": {
    "flags": [880, 881],              // flag bit indexes to SET
    "clear_flags": [100],
    "vars": {"0x4000": 1}             // var index -> value (hex or dec key)
  },
  "raw_patches": {"sb1": {"0x490": "ff ff ff ff"},
                  "sb2": {...}, "storage": {...}}
}

Run:
    python gen3_save_builder.py spec.json out.sav
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import analyze_gen3
from analyze_gen3 import (SECTOR_DATA_SIZE, NUM_SECTORS_PER_SLOT, SIGNATURE,
                          SUBSTRUCT_PERM, LAYOUTS, le16, le32, decode_text,
                          parse_sectors, select_slot, assemble_blocks, parse_save)

SAVE_SIZE = 0x20000
SECTOR_SIZE = 0x1000

ROM = json.loads((Path(__file__).with_name("gen3_rom_data.json")).read_text())
SPECIES = {int(k): v for k, v in ROM["species"].items()}
SPECIES_BY_NAME = {v["name"]: k for k, v in SPECIES.items()}
NATURES_LIST = ["hardy", "lonely", "brave", "adamant", "naughty", "bold", "docile",
                "relaxed", "impish", "lax", "timid", "hasty", "serious", "jolly",
                "naive", "modest", "mild", "quiet", "bashful", "rash", "calm",
                "gentle", "sassy", "careful", "quirky"]
NATURE_MODS = {
    0: (None, None), 1: (0, 1), 2: (0, 2), 3: (0, 3), 4: (0, 4),
    5: (1, 0), 6: (None, None), 7: (1, 2), 8: (1, 3), 9: (1, 4),
    10: (2, 0), 11: (2, 1), 12: (None, None), 13: (2, 3), 14: (2, 4),
    15: (3, 0), 16: (3, 1), 17: (3, 2), 18: (None, None), 19: (3, 4),
    20: (4, 0), 21: (4, 1), 22: (4, 2), 23: (4, 3), 24: (None, None),
}

# Text encoding inverse of analyze_gen3.G3_CHARS
ENC = {}
for byte, ch in analyze_gen3.G3_CHARS.items():
    ENC.setdefault(ch, byte)


def encode_text(text: str, length: int) -> bytes:
    # gen3 names fill the field completely at max length (no terminator);
    # shorter names are terminated with 0xFF and zero-padded
    out = bytearray()
    for ch in text[:length]:
        if ch in ENC:
            out.append(ENC[ch])
        elif ch.upper() in ENC and ch != ch.upper():
            out.append(ENC[ch.upper()])
        else:
            raise ValueError(f"cannot encode {ch!r} in gen3 text")
    if len(out) < length:
        out.append(0xFF)
    return bytes(out).ljust(length, b"\x00")


# ---------------------------------------------------------------------------
# Gen 3 mechanics
# ---------------------------------------------------------------------------

def experience_for_level(growth: str, level: int) -> int:
    n = max(1, min(100, level))
    if growth == "GROWTH_SLOW":
        return (5 * n ** 3) // 4
    if growth == "GROWTH_FAST":
        return (4 * n ** 3) // 5
    if growth == "GROWTH_MEDIUM_FAST":
        return n ** 3
    if growth == "GROWTH_MEDIUM_SLOW":
        return max(0, (6 * n ** 3) // 5 - 15 * n * n + 100 * n - 140)
    if growth == "GROWTH_ERRATIC":
        c = n ** 3
        if n <= 50:
            return (100 - n) * c // 50
        if n <= 68:
            return (150 - n) * c // 100
        if n <= 98:
            return ((1911 - 10 * n) // 3) * c // 500
        return (160 - n) * c // 100
    if growth == "GROWTH_FLUCTUATING":
        c = n ** 3
        if n <= 15:
            return ((n + 1) // 3 + 24) * c // 50
        if n <= 36:
            return (n + 14) * c // 50
        return ((n // 2) + 32) * c // 50
    return n ** 3


def gen3_stat(base: int, iv: int, ev: int, level: int, is_hp: bool,
              nature_idx: int, stat_idx: int) -> int:
    core = (2 * base + iv + min(255, ev) // 4) * level // 100
    if is_hp:
        return core + level + 10
    val = core + 5
    up, down = NATURE_MODS[nature_idx]
    if up == stat_idx:
        val = val * 110 // 100
    elif down == stat_idx:
        val = val * 90 // 100
    return val


def resolve_species(species) -> tuple[int, dict]:
    if isinstance(species, str):
        key = species.lower().replace(" ", "-").replace("_", "-")
        if key in SPECIES_BY_NAME:
            return SPECIES_BY_NAME[key], SPECIES[SPECIES_BY_NAME[key]]
        raise ValueError(f"unknown species {species!r}")
    idx = int(species)
    if idx in SPECIES:
        return idx, SPECIES[idx]
    raise ValueError(f"unknown species index {species!r}")


def resolve_move(move) -> int:
    if isinstance(move, str):
        key = move.upper().replace(" ", "_").replace("-", "_")
        entry = ROM["moves"].get(key)
        if entry and entry["id"]:
            return entry["id"]
        raise ValueError(f"unknown move {move!r}")
    return int(move)


def move_pp(move_id: int) -> int:
    for entry in ROM["moves"].values():
        if entry["id"] == move_id:
            return entry["pp"] or 1
    return 20


def resolve_item(item) -> int:
    if isinstance(item, str):
        key = item.upper().replace(" ", "_").replace("-", "_")
        if key in ROM["items"]:
            return ROM["items"][key]
        if ("ITEM_" + key) in ROM["items"]:
            return ROM["items"]["ITEM_" + key]
        raise ValueError(f"unknown item {item!r}")
    return int(item)


def pick_personality(nature: str | None, shiny: bool, ot_id: int, rng: random.Random) -> int:
    """Random personality honouring nature and shininess constraints."""
    nature_idx = NATURES_LIST.index(nature.lower()) if nature else None
    for _ in range(100000):
        p = rng.getrandbits(32)
        if nature_idx is not None and p % 25 != nature_idx:
            continue
        is_shiny = (((ot_id >> 16) ^ (ot_id & 0xFFFF) ^ (p >> 16) ^ (p & 0xFFFF)) < 8)
        if is_shiny != shiny:
            continue
        return p
    raise ValueError("could not find a personality matching the constraints")


def build_boxmon(spec: dict, trainer_name: str, trainer_id32: int,
                 rng: random.Random) -> bytes:
    sidx, sinfo = resolve_species(spec["species"])
    level = int(spec.get("level", 5))
    ot_id = int(spec.get("trainer_id", trainer_id32))
    personality = spec.get("personality")
    if personality is None:
        personality = pick_personality(spec.get("nature"), bool(spec.get("shiny", False)),
                                       ot_id, rng)
    personality = int(personality)
    nature_idx = personality % 25

    ivs_spec = spec.get("ivs", {})
    ivs = [int(ivs_spec.get(k, 15)) & 0x1F
           for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")]
    evs_spec = spec.get("evs", {})
    evs = [int(evs_spec.get(k, 0)) for k in
           ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")]

    moves = [resolve_move(m) for m in list(spec.get("moves", []))[:4]]
    while len(moves) < 4:
        moves.append(0)
    pps = [move_pp(m) if m else 0 for m in moves]

    experience = spec.get("experience")
    if experience is None:
        experience = experience_for_level(sinfo["growth"], level)

    ot_name = spec.get("ot", trainer_name)
    nickname = spec.get("nickname", sinfo["name"].upper()[:10])
    held_item = resolve_item(spec.get("held_item", 0)) if spec.get("held_item") else 0

    # substruct 0: species/held/exp/ppbonus/friendship
    s0 = bytearray(12)
    s0[0:2] = sidx.to_bytes(2, "little")
    s0[2:4] = held_item.to_bytes(2, "little")
    s0[4:8] = int(experience).to_bytes(4, "little")
    s0[8] = int(spec.get("pp_bonuses", 0))
    s0[9] = int(spec.get("friendship", 70))

    # substruct 1: moves/pp
    s1 = bytearray(12)
    for i in range(4):
        s1[i * 2:i * 2 + 2] = moves[i].to_bytes(2, "little")
    s1[8:12] = bytes(pps)

    # substruct 2: evs/contest
    s2 = bytearray(12)
    s2[0:6] = bytes(min(255, e) for e in evs)

    # substruct 3: pokerus/met/ivs/egg/ability
    s3 = bytearray(12)
    s3[0] = int(spec.get("pokerus", 0))
    s3[1] = int(spec.get("met_location", 0))
    ball = resolve_item(spec.get("pokeball", "POKE_BALL")) - 1 + 1 if spec.get("pokeball") else 1
    if isinstance(spec.get("pokeball"), str):
        # ball ids in the ball pocket ordering: master ball = ball type 1 etc.
        ball_lookup = {"MASTER_BALL": 1, "ULTRA_BALL": 2, "GREAT_BALL": 3, "POKE_BALL": 4,
                       "SAFARI_BALL": 5, "NET_BALL": 6, "DIVE_BALL": 7, "NEST_BALL": 8,
                       "REPEAT_BALL": 9, "TIMER_BALL": 10, "LUXURY_BALL": 11, "PREMIER_BALL": 12}
        ball = ball_lookup.get(spec["pokeball"].upper().replace(" ", "_"), 4)
    else:
        ball = int(spec.get("pokeball", 4))
    met16 = (int(spec.get("met_level", level)) & 0x7F) | ((int(spec.get("met_game", 0)) & 0xF) << 7)
    s3[2] = met16 & 0xFF
    s3[3] = ((met16 >> 8) & 0x7F) | ((ball & 0xF) << 3) | ((int(spec.get("ot_gender", 0)) & 1) << 7)
    iv_bits = 0
    for i, v in enumerate(ivs):
        iv_bits |= v << (i * 5)
    if spec.get("is_egg"):
        iv_bits |= 1 << 30
    iv_bits |= (int(spec.get("ability_bit", 0)) & 1) << 31
    s3[4:8] = iv_bits.to_bytes(4, "little")

    # lay out by permutation: substruct TYPE t goes to POSITION perm[t]
    perm = SUBSTRUCT_PERM[personality % 24]
    subs = {0: bytes(s0), 1: bytes(s1), 2: bytes(s2), 3: bytes(s3)}
    plain = bytearray(48)
    for stype, pos in enumerate(perm):
        plain[pos * 12:(pos + 1) * 12] = subs[stype]

    checksum = sum(le16(plain, i) for i in range(0, 48, 2)) & 0xFFFF
    key = personality ^ ot_id
    secure = bytearray(plain)
    for i in range(0, 48, 4):
        secure[i:i + 4] = (le32(secure, i) ^ key).to_bytes(4, "little")

    body = bytearray(80)
    body[0:4] = personality.to_bytes(4, "little")
    body[4:8] = ot_id.to_bytes(4, "little")
    body[8:18] = encode_text(nickname, 10)
    body[18] = int(spec.get("language", 2))  # 2 = english
    flags = 0
    if spec.get("is_bad_egg"):
        flags |= 1
    flags |= 2  # hasSpecies
    if spec.get("is_egg"):
        flags |= 4
    body[19] = flags
    body[20:27] = encode_text(ot_name, 7)
    body[27] = int(spec.get("markings", 0))
    body[28:30] = checksum.to_bytes(2, "little")
    body[32:80] = secure
    return bytes(body), personality


def build_party_mon(spec, trainer_name, trainer_id32, rng):
    body80, personality = build_boxmon(spec, trainer_name, trainer_id32, rng)
    sidx, sinfo = resolve_species(spec["species"])
    level = int(spec.get("level", 5))
    nature_idx = personality % 25
    ivs_spec = spec.get("ivs", {})
    ivs = [int(ivs_spec.get(k, 15)) & 0x1F
           for k in ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")]
    evs_spec = spec.get("evs", {})
    evs = [int(evs_spec.get(k, 0)) for k in
           ("hp", "attack", "defense", "speed", "sp_attack", "sp_defense")]
    base = sinfo["base"]
    max_hp = gen3_stat(base[0], ivs[0], evs[0], level, True, nature_idx, -1)
    stats = [gen3_stat(base[i + 1], ivs[i + 1], evs[i + 1], level, False, nature_idx, i)
             for i in range(5)]
    hp_spec = spec.get("hp", "full")
    hp_cur = max_hp if hp_spec == "full" else min(int(hp_spec), max_hp)

    tail = bytearray(20)
    tail[0:4] = int(spec.get("status", 0)).to_bytes(4, "little")
    tail[4] = level
    tail[5] = 0xFF if spec.get("mail") is None else int(spec["mail"])  # mail: 0xFF = none
    tail[6:8] = hp_cur.to_bytes(2, "little")
    tail[8:10] = max_hp.to_bytes(2, "little")
    for i, st in enumerate(stats):
        tail[10 + i * 2:12 + i * 2] = st.to_bytes(2, "little")
    return body80 + bytes(tail)


# ---------------------------------------------------------------------------
# Save assembly
# ---------------------------------------------------------------------------

def encryption_key_offset(version: str) -> int | None:
    if version == "emerald":
        return 0xAC
    if version == "firered/leafgreen":
        return 0xF20
    return None


def write_items(sb1: bytearray, offset: int, capacity: int, items: list,
                key: int, encrypt_qty: bool):
    region = bytearray(capacity * 4)
    for i, entry in enumerate(items[:capacity]):
        item_id, qty = resolve_item(entry[0]), int(entry[1])
        region[i * 4:i * 4 + 2] = item_id.to_bytes(2, "little")
        region[i * 4 + 2:i * 4 + 4] = (qty ^ (key & 0xFFFF) if encrypt_qty else qty).to_bytes(2, "little")
    sb1[offset:offset + capacity * 4] = region


def species_index_to_national(idx: int) -> int:
    # hoenn species indexes (277+) map to national dex (idx - 25); <=251 unchanged
    return idx - 25 if idx >= 277 else idx


def set_dex(sb2: bytearray, base: int, entries: list):
    for e in entries:
        if isinstance(e, str):
            idx, _ = resolve_species(e)
            national = species_index_to_national(idx)
        else:
            # integer entries are NATIONAL dex numbers, as users know them
            national = int(e)
        bit = national - 1
        if 0 <= bit < 386:
            sb2[base + (bit >> 3)] |= 1 << (bit & 7)


def build_save(spec: dict) -> tuple[bytes, dict]:
    here = Path(__file__).parent
    template_name = spec.get("template", "emerald.sav")
    tp = Path(template_name)
    if not tp.is_absolute():
        for cand in (here / "saves" / template_name, here / "templates" / template_name,
                     here / template_name):
            if cand.exists():
                tp = cand
                break
    data = bytearray(tp.read_bytes()[:SAVE_SIZE])

    sectors = parse_sectors(bytes(data))
    slot_info = select_slot(sectors)
    blocks = assemble_blocks(slot_info["sectors"])
    # detect version using the analyzer
    from analyze_gen3 import detect_version, detect_chunk_sizes
    chunk_sizes = {}
    for s in slot_info["sectors"]:
        sizes = detect_chunk_sizes(s)
        if sizes:
            chunk_sizes[s["id"]] = sizes
    version = detect_version(chunk_sizes, blocks)
    if version not in LAYOUTS:
        raise ValueError(f"unsupported/undetected version {version!r}")
    L = LAYOUTS[version]["sb1"]

    sb2 = bytearray(blocks["sb2"])
    sb1 = bytearray(blocks["sb1"])
    storage = bytearray(blocks["storage"])

    key_off = encryption_key_offset(version)
    enc_key = le32(sb2, key_off) if key_off else 0

    rng = random.Random(spec.get("seed"))

    trainer = spec.get("trainer", {})
    if "name" in trainer:
        sb2[0:8] = encode_text(trainer["name"], 8)
    if "gender" in trainer:
        sb2[8] = 1 if trainer["gender"].lower().startswith("f") else 0
    tid = int(trainer.get("id", le16(sb2, 0xA)))
    sid = int(trainer.get("secret_id", le16(sb2, 0xC)))
    sb2[0xA:0xC] = tid.to_bytes(2, "little")
    sb2[0xC:0xE] = sid.to_bytes(2, "little")
    trainer_id32 = tid | (sid << 16)
    if "playtime" in trainer:
        pt = trainer["playtime"]
        sb2[0xE:0x10] = int(pt.get("hours", 0)).to_bytes(2, "little")
        sb2[0x10] = int(pt.get("minutes", 0))
        sb2[0x11] = int(pt.get("seconds", 0))
        sb2[0x12] = int(pt.get("frames", 0))
    if "money" in trainer:
        sb1[L["money"]:L["money"] + 4] = (int(trainer["money"]) ^ enc_key).to_bytes(4, "little")
    if "coins" in trainer:
        val = int(trainer["coins"]) ^ (enc_key & 0xFFFF) if enc_key else int(trainer["coins"])
        sb1[L["coins"]:L["coins"] + 2] = val.to_bytes(2, "little")

    tname = trainer.get("name", decode_text(bytes(sb2[0:8])) or "PLAYER")

    dex = spec.get("pokedex", {})
    if dex:
        # a pokedex section replaces the template's dex state entirely
        if "owned" in dex:
            sb2[0x28:0x5C] = bytes(0x34)
        if "seen" in dex:
            sb2[0x5C:0x90] = bytes(0x34)
    if "owned" in dex:
        set_dex(sb2, 0x28, dex["owned"])
    if "seen" in dex:
        set_dex(sb2, 0x5C, dex["seen"])

    bag = spec.get("bag", {})
    pockets = [("items", "bag_items", 20, True), ("key_items", "bag_keyitems", 20, True),
               ("pokeballs", "bag_pokeballs", 16, True), ("tmhm", "bag_tmhm", 64, True),
               ("berries", "bag_berries", 46, True), ("pc", "pc_items", 50, False)]
    for key_name, field, capacity, encrypt in pockets:
        if key_name in bag:
            write_items(sb1, L[field], capacity, bag[key_name], enc_key,
                        encrypt and bool(enc_key))

    if "party" in spec:
        mons = spec["party"][:6]
        sb1[L["party_count"]] = len(mons)
        for i in range(6):
            region = sb1[L["party"] + i * 100: L["party"] + (i + 1) * 100]
            blob = build_party_mon(mons[i], tname, trainer_id32, rng) if i < len(mons) else bytes(100)
            sb1[L["party"] + i * 100: L["party"] + (i + 1) * 100] = blob

    if "boxes" in spec:
        # clear all boxes first so counts are consistent
        storage[4:4 + 14 * 30 * 80] = bytes(14 * 30 * 80)
        for box_str, mons in spec["boxes"].items():
            b = int(box_str) - 1
            if not 0 <= b < 14:
                raise ValueError(f"box {box_str} out of range")
            for slot, mon in enumerate(mons[:30]):
                blob, _p = build_boxmon(mon, tname, trainer_id32, rng)
                base = 4 + (b * 30 + slot) * 80
                storage[base:base + 80] = blob
    # auto-dex from owned mons unless disabled
    if spec.get("auto_dex", True):
        scan = []
        if "party" in spec:
            scan.extend(spec["party"])
        for mons in spec.get("boxes", {}).values():
            scan.extend(mons)
        for mon in scan:
            idx, _ = resolve_species(mon["species"])
            national = species_index_to_national(idx)
            set_dex(sb2, 0x28, [national])
            set_dex(sb2, 0x5C, [national])

    pos = spec.get("position", {})
    if "x" in pos:
        sb1[0:2] = int(pos["x"]).to_bytes(2, "little")
    if "y" in pos:
        sb1[2:4] = int(pos["y"]).to_bytes(2, "little")

    prog = spec.get("progression", {})
    for bit in prog.get("flags", []):
        sb1[L["flags"] + (bit >> 3)] |= 1 << (bit & 7)
    for bit in prog.get("clear_flags", []):
        sb1[L["flags"] + (bit >> 3)] &= ~(1 << (bit & 7)) & 0xFF
    for var_str, value in prog.get("vars", {}).items():
        index = int(var_str, 0)
        # var indexes are the 0x4000-based ids; vars[0] corresponds to 0x4000
        idx = index - 0x4000 if index >= 0x4000 else index
        sb1[L["vars"] + idx * 2: L["vars"] + idx * 2 + 2] = int(value).to_bytes(2, "little")

    for region_name, patches in spec.get("raw_patches", {}).items():
        target = {"sb1": sb1, "sb2": sb2, "storage": storage}.get(region_name)
        if target is None:
            raise ValueError(f"unknown raw patch region {region_name!r}")
        for off_str, hexbytes in patches.items():
            off = int(off_str, 0)
            payload = bytes.fromhex(hexbytes)
            target[off:off + len(payload)] = payload

    # ---- write back into sectors -------------------------------------------
    # Chunk contents are contiguous per logical block; bytes past the struct
    # end are zeroed, so the checksum over the full data area equals the
    # checksum the game computes over the true chunk size.
    def chunk(blob: bytes, n: int) -> bytes:
        part = blob[n * SECTOR_DATA_SIZE:(n + 1) * SECTOR_DATA_SIZE]
        return part.ljust(SECTOR_DATA_SIZE, b"\x00")

    chunks = {0: chunk(bytes(sb2), 0)}
    for i in range(1, 5):
        chunks[i] = chunk(bytes(sb1), i - 1)
    for i in range(5, 14):
        chunks[i] = chunk(bytes(storage), i - 5)

    counter = slot_info["counter"] + 1
    # Write BOTH slots: the game picks the valid highest-counter slot, and
    # writing only one leaves a fallback path where a marginal checksum or
    # rotation mismatch silently loads the stale unpatched slot (observed:
    # probe booted the template position instead of the patched one).
    # Both slots carry identical patched data, so either selection is correct.
    all_sectors = parse_sectors(bytes(data))
    for s in all_sectors:
        if s["index"] >= 28:
            continue  # hall-of-fame/trainer-tower sectors are not save slots
        sid = s["id"]
        if sid not in chunks or sid >= 14:
            continue
        base = s["index"] * SECTOR_SIZE
        slot_offset = 0 if s["index"] < 14 else 1
        content = chunks[sid]
        # The game checksums only locations[id].size bytes — the chunk size,
        # not the full data area. Partial chunks (SaveBlock2, the tail chunks
        # of SaveBlock1 and PokemonStorage) therefore need per-id sizes;
        # checksumming the full area invalidates the whole slot, which is
        # what made manufactured saves silently fall back to the unpatched
        # backup slot. Sizes derived empirically from valid game-written saves.
        CHUNK_SIZES = {0: 3876, 1: 3960, 2: 3968, 3: 3952, 4: 3812, 5: 3968,
                       6: 3968, 7: 3968, 8: 3968, 9: 1412, 10: 3444, 11: 3968,
                       12: 3968, 13: 2000}
        chk_size = CHUNK_SIZES.get(sid, SECTOR_DATA_SIZE)
        words_sum = sum(le32(content, w) for w in range(0, chk_size - chk_size % 4, 4))
        folded = ((words_sum >> 16) + (words_sum & 0xFFFF)) & 0xFFFF
        data[base:base + SECTOR_DATA_SIZE] = content
        # zero the unused footer pad
        data[base + SECTOR_DATA_SIZE:base + 0xFF4] = bytes(0xFF4 - SECTOR_DATA_SIZE)
        footer = base + 0xFF4
        data[footer:footer + 2] = sid.to_bytes(2, "little")
        data[footer + 2:footer + 4] = folded.to_bytes(2, "little")
        data[footer + 4:footer + 8] = SIGNATURE.to_bytes(4, "little")
        # primary slot wins the race; backup is one behind
        slot_counter = counter if slot_offset == slot_info["current"] else counter - 1
        data[footer + 8:footer + 12] = slot_counter.to_bytes(4, "little")

    info = {"version": version, "counter": counter, "slot": slot_info["current"]}
    return bytes(data), info


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out_path = Path(argv[2])
    data, info = build_save(spec)
    out_path.write_bytes(data)

    # verify by re-parsing with the independent read path
    result = parse_save(data)
    t = result["trainer"]
    party = ", ".join(f"{m['species_name']} L{m['level']}{'' if m['checksum_ok'] else ' [BAD CKSUM]'}"
                      for m in result["party"])
    print(f"wrote {out_path} ({len(data)} bytes), version={info['version']} counter={info['counter']}")
    print(f"re-parse: version={result['version_detected']} trainer={t['name']!r} "
          f"money={t['money']} coins={t['coins']}")
    print(f"party: {party}")
    print(f"dex owned/seen: {result['pokedex']['owned']}/{result['pokedex']['seen']}")
    bad = sum(1 for b in result["boxes"] for m in b["pokemon"] if not m["checksum_ok"])
    print(f"box checksum failures: {bad}; dex party: {result['party_count']}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
