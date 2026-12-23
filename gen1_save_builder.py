#!/usr/bin/env python3
"""Manufacture Pokémon Red/Blue/Yellow .sav files from a JSON spec.

Approach: template mutation. Start from a known-valid save, overwrite the
fields the spec describes, recompute every checksum, and verify the result
by re-parsing it with analyze_saves.py.

Spec format (all sections optional):

{
  "template": "red.sav",                  // default: red.sav next to this file
  "story": "post_surge",                  // milestone preset: zeroes ALL
    // progression state, then sets cumulative landmark bits/badges/towns,
    // grants key items, empties boxes.  Milestones: new_game, got_starter,
    // got_pokedex, post_brock, post_misty, post_surge, post_erika, post_fuji,
    // post_koga, post_sabrina, post_blaine, post_giovanni, champion.
    // Aliases: brock/misty/surge/.../league/post_game.
  "trainer": {
    "name": "RED", "rival_name": "BLUE", "id": 12345,
    "money": 999999, "coins": 500,
    "badges": [0, 1, 2, 3, 4, 5, 6, 7],   // badge indexes, or bitmask int
    "playtime": {"hours": 12, "minutes": 34, "seconds": 56}
  },
  "pokedex": {"owned": [1, 4, 7], "seen": [1, 2, 4, 7, 150]},
  "bag":  [["MASTER_BALL", 1], [67, 20]], // item id or ITEM_* name
  "pc":   [["RARE_CANDY", 99]],
  "party": [
    {
      "species": "charizard",             // name or national dex number
      "level": 50,
      "moves": ["FLAMETHROWER"],          // default: level-1 learnset
      "dvs": {"attack": 15, "defense": 15, "speed": 15, "special": 15},
      "evs": {"hp": 0, ...},              // stat experience, default 0
      "experience": 125000,               // default: minimum for level
      "ot": "RED", "nickname": "ZARD",    // default: trainer / species name
      "hp": "full"                        // or a number; default full
    }
  ],
  "boxes": {"1": [ ...pokemon specs... ], "3": []},
  "position": {"map": 0, "x": 5, "y": 6, "last_map": 0},
  "progression": {
    "event_flags": [762, 863],            // bit indexes into wEventFlags
    "clear_event_flags": [10],
    "script_bytes": {"0": 3},             // index into wGameProgressFlags
    "hidden_items": [0, 5], "hidden_coins": [2], "towns": [0, 1],
    "starter": "charmander"               // also sets rival starter
  },
  "pikachu_friendship": 255,
  "raw_patches": {"0x29D6": "ff"}         // offset -> hex bytes, last word
}

Run:
    python gen1_save_builder.py spec.json out.sav [--pokered D:/pret/pokered]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import analyze_saves

SAVE_SIZE = 0x8000
STRING_LEN = 11

# ---------------------------------------------------------------------------
# Disassembly data extraction (moves, base stats, growth rates, constants)
# ---------------------------------------------------------------------------

def _parse_const_list(path: Path, start_marker: str = "const_def") -> dict[str, int]:
    """Parse an RGBDS const block into name -> value."""
    text = path.read_text(encoding="utf-8", errors="replace")
    out: dict[str, int] = {}
    value = 0
    started = False
    for line in text.splitlines():
        line = line.split(";")[0].strip()
        if not started:
            if line.startswith(start_marker):
                started = True
            continue
        dm = re.match(r"DEF\s+(\S+)\s+EQU\s+const_value\s*$", line)
        if dm:
            out[dm.group(1)] = value
            value += 1
            continue
        m = re.match(r"const(?:_next\s+(\S+)|\s+(\S+))", line)
        if m:
            if m.group(1) is not None:
                token = m.group(1)
                value = int(token[1:], 16) if token.startswith("$") else int(token, 0)
            else:
                out[m.group(2)] = value
                value += 1
        elif line.startswith("const_def"):
            value = 0
        elif not line or line.startswith("DEF") or line.startswith(";"):
            continue
    return out


def load_rom_data(pokered: Path) -> dict:
    cache = Path(__file__).with_name("gen1_rom_data.json")
    key = str(pokered)
    if cache.exists() and not (pokered / "data/pokemon/base_stats.asm").exists():
        # No disassembly available: use the shipped extraction cache as-is.
        cached = json.loads(cache.read_text(encoding="utf-8"))
        cached["species"] = {int(k): v for k, v in cached["species"].items()}
        return cached
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("source") == key:
            cached["species"] = {int(k): v for k, v in cached["species"].items()}
            return cached

    move_consts = _parse_const_list(pokered / "constants/move_constants.asm")
    type_consts = _parse_const_list(pokered / "constants/type_constants.asm")
    item_consts = _parse_const_list(pokered / "constants/item_constants.asm")

    # moves.asm: `move NAME, EFFECT, POWER, TYPE, ACC, PP` in id order (from 1)
    moves: dict[str, dict] = {}
    for line in (pokered / "data/moves/moves.asm").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*move\s+(\w+),\s*\w+,\s*(\d+),\s*(\w+),\s*(\d+),\s*(\d+)", line)
        if m:
            name, power, typ, _acc, pp = m.groups()
            moves[name] = {"id": move_consts.get(name), "power": int(power),
                           "type": type_consts.get(typ), "pp": int(pp)}

    # base stats: the table is indexed by POKEDEX order (see GetMonHeader's
    # IndexToPokedex conversion); Mew is stored outside the table.
    includes = re.findall(r'INCLUDE "data/pokemon/base_stats/(\w+)\.asm"',
                          (pokered / "data/pokemon/base_stats.asm").read_text(encoding="utf-8"))
    includes.append("mew")
    species: dict[int, dict] = {}
    for national, fname in enumerate(includes, start=1):
        text = (pokered / f"data/pokemon/base_stats/{fname}.asm").read_text(encoding="utf-8")
        stats_m = re.search(r"db\s+(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\s*\n\s*;\s*hp", text)
        types_m = re.search(r"db\s+(\w+),\s*(\w+)\s*; type", text)
        catch_m = re.search(r"db\s+(\d+)\s*; catch rate", text)
        moves_m = re.search(r"db\s+([\w, ]+)\s*; level 1 learnset", text)
        growth_m = re.search(r"db\s+(GROWTH_\w+)\s*; growth rate", text)
        if not all((stats_m, types_m, catch_m, moves_m, growth_m)):
            raise ValueError(f"could not parse base stats for {fname}")
        species[national] = {
            "file": fname,
            "base": [int(x) for x in stats_m.groups()],
            "types": [type_consts.get(types_m.group(1)), type_consts.get(types_m.group(2))],
            "catch_rate": int(catch_m.group(1)),
            "level1_moves": [x.strip() for x in moves_m.group(1).split(",")],
            "growth": growth_m.group(1),
        }

    # HM02-05 and the TM## aliases are macro-generated in the disassembly and
    # don't appear as literal const lines; synthesize them from the anchors.
    if "HM01" in item_consts:
        for i in range(2, 6):
            item_consts.setdefault(f"HM0{i}", item_consts["HM01"] + i - 1)
    if "TM01" in item_consts:
        for i in range(2, 51):
            item_consts.setdefault(f"TM{i:02d}", item_consts["TM01"] + i - 1)

    data = {"source": key, "moves": moves, "species": species,
            "item_ids": item_consts,
            "growth": {"GROWTH_MEDIUM_FAST": 0, "GROWTH_SLIGHTLY_FAST": 1,
                       "GROWTH_SLIGHTLY_SLOW": 2, "GROWTH_MEDIUM_SLOW": 3,
                       "GROWTH_FAST": 4, "GROWTH_SLOW": 5}}
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


# ---------------------------------------------------------------------------
# Gen 1 mechanics
# ---------------------------------------------------------------------------

# [numerator, denominator, n² coeff, n coeff, subtract], from data/growth_rates.asm
GROWTH_FORMULAS = {
    "GROWTH_MEDIUM_FAST": (1, 1, 0, 0, 0),
    "GROWTH_SLIGHTLY_FAST": (3, 4, 10, 0, 30),
    "GROWTH_SLIGHTLY_SLOW": (3, 4, 20, 0, 70),
    "GROWTH_MEDIUM_SLOW": (6, 5, -15, 100, 140),
    "GROWTH_FAST": (4, 5, 0, 0, 0),
    "GROWTH_SLOW": (5, 4, 0, 0, 0),
}


def experience_for_level(growth: str, level: int) -> int:
    num, den, c2, c1, sub = GROWTH_FORMULAS[growth]
    n = max(1, level)
    return max(0, (num * n ** 3) // den + c2 * n * n + c1 * n - sub)


def stat_exp_term(ev: int) -> int:
    # gen 1 (home/move_mon.asm): ceil(sqrt(ev)) computed in a byte register,
    # saturating at 255, then shifted right twice.  Max EV therefore yields
    # 255>>2 = 63, not 64 — a real quirk of the original engine.
    ev = min(65535, max(0, ev))
    import math
    return min(255, math.ceil(math.sqrt(ev))) >> 2


def gen1_stat(base: int, dv: int, ev: int, level: int, is_hp: bool) -> int:
    core = ((base + dv) * 2 + stat_exp_term(ev)) * level // 100
    return core + level + 10 if is_hp else core + 5


NATIONAL_TO_INTERNAL = {n: i for i, n in enumerate(analyze_saves.GEN1_INTERNAL_TO_NATIONAL)}


def resolve_species(species, rom: dict) -> tuple[int, int, dict]:
    """Return (internal, national, base_stats)."""
    names = analyze_saves.SPECIES_NAMES
    if isinstance(species, str):
        key = species.lower().replace(" ", "-").replace("_", "-")
        if key in names:
            national = names.index(key) + 1
        else:
            raise ValueError(f"unknown species name {species!r}")
    else:
        national = int(species)
    internal = NATIONAL_TO_INTERNAL.get(national, 0)
    if internal == 0 or national not in rom["species"]:
        raise ValueError(f"species {species!r} (national {national}) has no base stats")
    return internal, national, rom["species"][national]


def encode_text(text: str, length: int = STRING_LEN) -> bytes:
    out = bytearray()
    for ch in text[:length - 1]:
        if "A" <= ch <= "Z":
            out.append(0x80 + ord(ch) - ord("A"))
        elif "a" <= ch <= "z":
            out.append(0xA0 + ord(ch) - ord("a"))
        elif ch.isdigit():
            out.append(0xF6 + int(ch))
        elif ch == " ":
            out.append(0x7F)
        elif ch == "-":
            out.append(0xE3)
        elif ch == ".":
            out.append(0xF2)
        elif ch == "!":
            out.append(0xE7)
        elif ch == "?":
            out.append(0xE6)
        elif ch == "'":
            out.append(0xE0)
        else:
            raise ValueError(f"cannot encode character {ch!r} in Gen 1 text")
    out.append(0x50)
    return bytes(out).ljust(length, b"\x00")


def encode_bcd(value: int, length: int) -> bytes:
    digits = f"{value:0{length * 2}d}"[-length * 2:]
    return bytes(int(digits[i:i + 2], 16) for i in range(0, length * 2, 2))


def resolve_move(move, rom: dict) -> tuple[int, int]:
    """Return (move id, base pp)."""
    if isinstance(move, str):
        entry = rom["moves"].get(move.upper())
        if entry is None or entry["id"] is None:
            raise ValueError(f"unknown move {move!r}")
        return entry["id"], entry["pp"]
    move_id = int(move)
    for entry in rom["moves"].values():
        if entry["id"] == move_id:
            return move_id, entry["pp"]
    return move_id, 20  # unknown id: manufacture with a plausible PP


def resolve_item(item, rom: dict) -> int:
    if isinstance(item, str):
        key = item.upper()
        if key in rom["item_ids"]:
            return rom["item_ids"][key]
        raise ValueError(f"unknown item {item!r}")
    return int(item)


def build_pokemon_body(spec: dict, rom: dict, trainer_name: str, trainer_id: int,
                       party: bool) -> tuple[bytes, str, str, int]:
    """Build the 33/44-byte struct. Returns (body, ot, nickname, internal)."""
    internal, _national, base = resolve_species(spec["species"], rom)
    level = int(spec.get("level", 5))
    if not 1 <= level <= 100:
        raise ValueError(f"level {level} out of range")

    dvs_spec = spec.get("dvs", {})
    dv_atk = int(dvs_spec.get("attack", 9)) & 0xF
    dv_def = int(dvs_spec.get("defense", 8)) & 0xF
    dv_spd = int(dvs_spec.get("speed", 8)) & 0xF
    dv_spc = int(dvs_spec.get("special", 8)) & 0xF

    evs_spec = spec.get("evs", {})
    evs = [int(evs_spec.get(k, 0)) for k in ("hp", "attack", "defense", "speed", "special")]

    move_specs = spec.get("moves")
    if move_specs is None:
        move_specs = [m for m in base["level1_moves"] if m != "NO_MOVE"]
    move_ids, pps = [], []
    for mv in list(move_specs)[:4]:
        move_id, pp = resolve_move(mv, rom)
        move_ids.append(move_id)
        pps.append(pp)
    while len(move_ids) < 4:
        move_ids.append(0)
        pps.append(0)

    experience = spec.get("experience")
    if experience is None:
        experience = experience_for_level(base["growth"], level)
    experience = int(experience)

    stats = {
        "hp": gen1_stat(base["base"][0], ((dv_atk & 1) << 3) | ((dv_def & 1) << 2)
                        | ((dv_spd & 1) << 1) | (dv_spc & 1), evs[0], level, True),
        "attack": gen1_stat(base["base"][1], dv_atk, evs[1], level, False),
        "defense": gen1_stat(base["base"][2], dv_def, evs[2], level, False),
        "speed": gen1_stat(base["base"][3], dv_spd, evs[3], level, False),
        "special": gen1_stat(base["base"][4], dv_spc, evs[4], level, False),
    }
    hp_spec = spec.get("hp", "full")
    hp_current = stats["hp"] if hp_spec == "full" else min(int(hp_spec), stats["hp"])

    ot = spec.get("ot", trainer_name)
    nickname = spec.get("nickname")
    if nickname is None:
        nickname = analyze_saves.species_name(_national).upper()[:10]
    tid = int(spec.get("trainer_id", trainer_id))

    body = bytearray(44 if party else 33)
    body[0] = internal
    body[1:3] = hp_current.to_bytes(2, "big")
    body[3] = level
    body[4] = int(spec.get("status", 0))
    body[5] = base["types"][0] or 0
    body[6] = base["types"][1] or 0
    body[7] = base["catch_rate"]
    body[8:12] = bytes(move_ids)
    body[0x0C:0x0E] = tid.to_bytes(2, "big")
    body[0x0E:0x11] = experience.to_bytes(3, "big")
    for i, ev in enumerate(evs):
        body[0x11 + i * 2:0x13 + i * 2] = ev.to_bytes(2, "big")
    body[0x1B] = (dv_atk << 4) | dv_def
    body[0x1C] = (dv_spd << 4) | dv_spc
    body[0x1D:0x21] = bytes(pps)
    if party:
        body[0x21] = level
        body[0x22:0x24] = stats["hp"].to_bytes(2, "big")
        body[0x24:0x26] = stats["attack"].to_bytes(2, "big")
        body[0x26:0x28] = stats["defense"].to_bytes(2, "big")
        body[0x28:0x2A] = stats["speed"].to_bytes(2, "big")
        body[0x2A:0x2C] = stats["special"].to_bytes(2, "big")
    return bytes(body), ot, nickname, internal


def build_pokemon_list(specs: list[dict], capacity: int, body_size: int, party: bool,
                       rom: dict, trainer_name: str, trainer_id: int) -> bytes:
    if len(specs) > capacity:
        raise ValueError(f"too many pokemon ({len(specs)} > {capacity})")
    entries = [build_pokemon_list_entry(s, rom, trainer_name, trainer_id, party)
               for s in specs]
    bodies = b"".join(e[0] for e in entries).ljust(body_size * capacity, b"\x00")
    ots = b"".join(encode_text(e[1]) for e in entries).ljust(STRING_LEN * capacity, b"\x00")
    nicks = b"".join(encode_text(e[2]) for e in entries).ljust(STRING_LEN * capacity, b"\x00")
    markers = bytes([e[3] for e in entries]) + b"\x00" * (capacity - len(entries))
    return bytes([len(entries)]) + markers + b"\xff" + bodies + ots + nicks


def build_pokemon_list_entry(spec, rom, trainer_name, trainer_id, party):
    body, ot, nick, internal = build_pokemon_body(spec, rom, trainer_name, trainer_id, party)
    return body, ot, nick, internal


# ---------------------------------------------------------------------------
# Save assembly
# ---------------------------------------------------------------------------

BOX_SIZE = 0x462
BOX_BASES = [(0x4000, 0x5A4C), (0x6000, 0x7A4C)]  # (bank base, checksum pos)


def complement_checksum(data: bytes | bytearray) -> int:
    return (~sum(data)) & 0xFF


def write_pouches(data: bytearray, items: list, offset: int, capacity: int, rom: dict):
    entries = [(resolve_item(i, rom), int(q)) for i, q in items][:capacity]
    data[offset] = len(entries)
    pos = offset + 1
    for item_id, qty in entries:
        if not 1 <= qty <= 99:
            raise ValueError(f"item quantity {qty} out of range")
        data[pos] = item_id
        data[pos + 1] = qty
        pos += 2
    data[pos] = 0xFF


def set_flag_bits(data: bytearray, base: int, indexes: list[int], value: bool):
    for index in indexes:
        byte = base + (index >> 3)
        mask = 1 << (index & 7)
        if value:
            data[byte] |= mask
        else:
            data[byte] &= ~mask & 0xFF


def build_save(spec: dict, rom: dict, saves_dir: Path) -> bytearray:
    template_name = spec.get("template", "red.sav")
    template_path = Path(template_name)
    if not template_path.is_absolute():
        for candidate in (saves_dir / "templates" / template_name,
                          saves_dir / "saves" / template_name,
                          saves_dir / template_name):
            if candidate.exists():
                template_path = candidate
                break
        else:
            template_path = saves_dir / "templates" / template_name
    raw = template_path.read_bytes()
    if len(raw) != SAVE_SIZE:
        raise ValueError(f"template {template_path} is {len(raw)} bytes, expected {SAVE_SIZE}")
    data = bytearray(raw)

    # Story presets run first: they zero all progression state and set the
    # cumulative landmark bits; explicit spec sections can then override.
    story_items: list[str] = []
    pokered = spec.get("_pokered")
    if "story" in spec:
        import gen1_story
        info = gen1_story.apply_story(data, spec["story"], Path(pokered or "D:/pret/pokered"))
        story_items = info["key_items"]
        spec["_story_info"] = info

    trainer = spec.get("trainer", {})
    tname = trainer.get("name")
    if tname is not None:
        data[0x2598:0x25A3] = encode_text(tname)
    rname = trainer.get("rival_name")
    if rname is not None:
        data[0x25F6:0x2601] = encode_text(rname)
    trainer_name = tname or analyze_saves.decode_text(bytes(data[0x2598:0x25A3]))
    tid = int(trainer.get("id", analyze_saves.be16(bytes(data), 0x2605)))
    if "id" in trainer:
        data[0x2605:0x2607] = tid.to_bytes(2, "big")
    if "money" in trainer:
        data[0x25F3:0x25F6] = encode_bcd(min(int(trainer["money"]), 999999), 3)
    if "coins" in trainer:
        data[0x2850:0x2852] = encode_bcd(min(int(trainer["coins"]), 9999), 2)
    if "badges" in trainer:
        badges = trainer["badges"]
        data[0x2602] = badges if isinstance(badges, int) else sum(1 << b for b in badges)
    if "playtime" in trainer:
        pt = trainer["playtime"]
        data[0x2CED] = int(pt.get("hours", 0)) & 0xFF
        data[0x2CEF] = int(pt.get("minutes", 0)) & 0xFF
        data[0x2CF0] = int(pt.get("seconds", 0)) & 0xFF
        data[0x2CF1] = int(pt.get("frames", 0)) & 0xFF

    dex = spec.get("pokedex", {})
    for key, base in (("owned", 0x25A3), ("seen", 0x25B6)):
        if key in dex:
            data[base:base + 19] = bytes(19)
            for national in dex[key]:
                index = int(national) - 1
                data[base + (index >> 3)] |= 1 << (index & 7)

    if "bag" in spec or story_items:
        user_items = [list(x) for x in spec.get("bag", [])]
        have = {resolve_item(i, rom) for i, _q in user_items}
        merged = [[item, 1] for item in story_items if resolve_item(item, rom) not in have]
        write_pouches(data, merged + user_items, 0x25C9, 20, rom)
    if "pc" in spec:
        write_pouches(data, spec["pc"], 0x27E6, 50, rom)

    if "party" in spec:
        blob = build_pokemon_list(spec["party"], 6, 44, True, rom, trainer_name, tid)
        data[0x2F2C:0x2F2C + len(blob)] = blob

    if "boxes" in spec or "current_box" in spec:
        for box_str, mons in spec.get("boxes", {}).items():
            number = int(box_str)
            if not 1 <= number <= 12:
                raise ValueError(f"box number {number} out of range")
            blob = build_pokemon_list(mons, 20, 33, False, rom, trainer_name, tid)
            base = (0x4000 + (number - 1) * BOX_SIZE) if number <= 6 \
                else (0x6000 + (number - 7) * BOX_SIZE)
            data[base:base + BOX_SIZE] = blob.ljust(BOX_SIZE, b"\x00")[:BOX_SIZE]

    # sync the active-box mirror with its banked copy
    current = data[0x284C] & 0x7F
    if "current_box" in spec:
        current = int(spec["current_box"]) - 1
        data[0x284C] = 0x80 | current
    if current < 12:
        base = (0x4000 + current * BOX_SIZE) if current < 6 \
            else (0x6000 + (current - 6) * BOX_SIZE)
        data[0x30C0:0x30C0 + BOX_SIZE] = data[base:base + BOX_SIZE]

    pos = spec.get("position", {})
    if "map" in pos:
        data[0x260A] = int(pos["map"]) & 0xFF
    if "x" in pos:
        data[0x260E] = int(pos["x"]) & 0xFF
    if "y" in pos:
        data[0x260D] = int(pos["y"]) & 0xFF
    if "last_map" in pos:
        data[0x2611] = int(pos["last_map"]) & 0xFF

    prog = spec.get("progression", {})
    if "event_flags" in prog:
        set_flag_bits(data, 0x29F3, prog["event_flags"], True)
    if "clear_event_flags" in prog:
        set_flag_bits(data, 0x29F3, prog["clear_event_flags"], False)
    for index_str, value in prog.get("script_bytes", {}).items():
        index = int(index_str)
        if not 0 <= index < 200:
            raise ValueError(f"script byte index {index} out of range")
        data[0x289C + index] = int(value) & 0xFF
    if "hidden_items" in prog:
        set_flag_bits(data, 0x299C, prog["hidden_items"], True)
    if "hidden_coins" in prog:
        set_flag_bits(data, 0x29AA, prog["hidden_coins"], True)
    if "towns" in prog:
        set_flag_bits(data, 0x29B7, prog["towns"], True)
    if "starter" in prog:
        internal, national, _ = resolve_species(prog["starter"], rom)
        data[0x29C3] = internal
        # rival takes the starter strong against yours (gen 1 triangle)
        trio = {1: 4, 4: 7, 7: 1}  # bulba->char->squirtle national ordering
        rival = trio.get(national)
        if rival:
            data[0x29C1] = NATIONAL_TO_INTERNAL.get(rival, 0)

    if "pikachu_friendship" in spec:
        data[0x271C] = int(spec["pikachu_friendship"]) & 0xFF

    for offset_str, hexbytes in spec.get("raw_patches", {}).items():
        offset = int(offset_str, 0)
        payload = bytes.fromhex(hexbytes)
        data[offset:offset + len(payload)] = payload

    # Auto-dex: any species present in party/boxes is at least owned+seen.
    if spec.get("auto_dex", True):
        def scan_list(base: int, capacity: int):
            count = min(data[base], capacity)
            for i in range(count):
                internal = data[base + 1 + i]
                national = analyze_saves.GEN1_INTERNAL_TO_NATIONAL[internal]
                if 1 <= national <= 151:
                    bit = national - 1
                    data[0x25A3 + (bit >> 3)] |= 1 << (bit & 7)
                    data[0x25B6 + (bit >> 3)] |= 1 << (bit & 7)
        scan_list(0x2F2C, 6)
        scan_list(0x30C0, 20)
        for i in range(12):
            scan_list((0x4000 + i * BOX_SIZE) if i < 6 else (0x6000 + (i - 6) * BOX_SIZE), 20)

    # Recompute every checksum: main, per-box, per-bank.
    data[0x3523] = complement_checksum(data[0x2598:0x3523])
    for bank_base, cksum_pos in BOX_BASES:
        for i in range(6):
            box = data[bank_base + i * BOX_SIZE: bank_base + (i + 1) * BOX_SIZE]
            data[cksum_pos + 1 + i] = complement_checksum(box)
        data[cksum_pos] = complement_checksum(data[bank_base:bank_base + 6 * BOX_SIZE])
    # The main checksum covers part of the tail too; redo it after all writes.
    data[0x3523] = complement_checksum(data[0x2598:0x3523])
    return data


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    spec_path, out_path = Path(argv[1]), Path(argv[2])
    pokered = Path(argv[argv.index("--pokered") + 1]) if "--pokered" in argv \
        else Path("D:/pret/pokered")
    rom = load_rom_data(pokered)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["_pokered"] = str(pokered)
    data = build_save(spec, rom, Path(__file__).parent)
    out_path.write_bytes(bytes(data))

    result = analyze_saves.detect_and_parse(bytes(data))
    valid = result["checksum"]["valid"] if result["generation"] == 1 else False
    boxes_ok = all(c["valid"] for bank in result.get("box_checksums", [])
                   for c in bank["individual"]) if result["generation"] == 1 else False
    all_boxes_ok = all(b["all_boxes"]["valid"] for b in result.get("box_checksums", [])) \
        if result["generation"] == 1 else False
    party = analyze_saves.compact_party(result["party"])
    print(f"wrote {out_path} ({len(data)} bytes)")
    print(f"re-parse: gen {result['generation']} {result['version_hint']}, "
          f"main checksum {'VALID' if valid else 'INVALID'}, "
          f"box checksums {'VALID' if boxes_ok and all_boxes_ok else 'INVALID'}")
    print(f"trainer={result['trainer']['name']!r} id={result['trainer']['id']} "
          f"money={result['trainer']['money']} badges={result['trainer']['badge_count']}")
    print(f"party: {party}")
    print(f"dex owned/seen: {result['pokedex']['owned']}/{result['pokedex']['seen']}")
    story = spec.get("_story_info")
    if story:
        print(f"story '{spec['story']}': {story['events_set']} landmark bits, "
              f"badges {story['badges']}, towns {story['towns']}, items {story['key_items']}")
    if not valid or not boxes_ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
