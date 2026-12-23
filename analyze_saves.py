#!/usr/bin/env python3
"""Inspect raw 32 KiB Pokémon Generation I/II battery saves.

No third-party dependencies. Run from this directory:
    python analyze_saves.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SAVE_SIZE = 0x8000
STRING_LEN = 11  # international games; Japanese saves use 6

# Gen 1 stores species in an internal order. Index is the internal byte;
# value is the National Dex number. Table verified against PKHeX.
GEN1_INTERNAL_TO_NATIONAL = [
    0, 112, 115, 32, 35, 21, 100, 34, 80, 2, 103, 108, 102, 88, 94, 29,
    31, 104, 111, 131, 59, 151, 130, 90, 72, 92, 123, 120, 9, 127, 114, 0,
    0, 58, 95, 22, 16, 79, 64, 75, 113, 67, 122, 106, 107, 24, 47, 54, 96,
    76, 0, 126, 0, 125, 82, 109, 0, 56, 86, 50, 128, 0, 0, 0, 83, 48, 149,
    0, 0, 0, 84, 60, 124, 146, 144, 145, 132, 52, 98, 0, 0, 0, 37, 38, 25,
    26, 0, 0, 147, 148, 140, 141, 116, 117, 0, 0, 27, 28, 138, 139, 39, 40,
    133, 136, 135, 134, 66, 41, 23, 46, 61, 62, 13, 14, 15, 0, 85, 57, 51,
    49, 87, 0, 0, 10, 11, 12, 68, 0, 55, 97, 42, 150, 143, 129, 0, 0, 89,
    0, 99, 91, 0, 101, 36, 110, 53, 105, 0, 93, 63, 65, 17, 18, 121, 1, 3,
    73, 0, 118, 119, 0, 0, 0, 0, 77, 78, 19, 20, 33, 30, 74, 137, 142, 0,
    81, 0, 0, 4, 7, 5, 8, 6, 0, 0, 0, 0, 43, 44, 45, 69, 70, 71,
] + [0] * 105

SPECIAL_CHARS = {
    0x70: "@", 0x71: "#", 0x72: "“", 0x73: "”", 0x75: "…",
    0x79: "┌", 0x7A: "─", 0x7B: "┐", 0x7C: "│", 0x7D: "└", 0x7E: "┘",
    0x7F: " ", 0x9A: "(", 0x9B: ")", 0x9C: ":", 0x9D: ";",
    0x9E: "[", 0x9F: "]", 0xBA: "à", 0xBB: "è", 0xBC: "é", 0xBD: "ù",
    0xBE: "À", 0xBF: "Á", 0xC0: "Ä", 0xC1: "Ö", 0xC2: "Ü", 0xC3: "ä",
    0xC4: "ö", 0xC5: "ü", 0xC6: "È", 0xC7: "É", 0xC8: "Ì", 0xC9: "Í",
    0xCA: "Ñ", 0xCB: "Ò", 0xCC: "Ó", 0xCD: "Ù", 0xCE: "Ú", 0xCF: "á",
    0xD0: "ì", 0xD1: "í", 0xD2: "ñ", 0xD3: "ò", 0xD4: "ó", 0xD5: "ú",
    0xD6: "º", 0xDE: "←", 0xDF: "'", 0xE0: "’", 0xE1: "{", 0xE2: "}",
    0xE3: "-", 0xE6: "?", 0xE7: "!", 0xE8: "․", 0xE9: "&", 0xEA: "%",
    0xEB: "→", 0xEC: "▷", 0xED: "▶", 0xEE: "▼", 0xEF: "♂", 0xF0: "¥",
    0xF1: "×", 0xF2: ".", 0xF3: "/", 0xF4: ",", 0xF5: "♀",
}


def load_species_names() -> list[str]:
    path = Path(__file__).with_name("species_names.json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return [f"species-{i}" for i in range(252)]


SPECIES_NAMES = load_species_names()


def species_name(national: int) -> str:
    if 1 <= national < len(SPECIES_NAMES) + 1:
        return SPECIES_NAMES[national - 1].replace("-", " ").title().replace(" ", "-")
    return f"#{national}"


def decode_text(raw: bytes) -> str:
    chars: list[str] = []
    for b in raw:
        if b in (0x00, 0x50):
            break
        if 0x80 <= b <= 0x99:
            chars.append(chr(ord("A") + b - 0x80))
        elif 0xA0 <= b <= 0xB9:
            chars.append(chr(ord("a") + b - 0xA0))
        elif 0xF6 <= b <= 0xFF:
            chars.append(str(b - 0xF6))
        elif b == 0x5D:
            chars.append("*")
            break
        elif b in SPECIAL_CHARS:
            chars.append(SPECIAL_CHARS[b])
        else:
            chars.append(f"⟨{b:02X}⟩")
    return "".join(chars)


def be16(data: bytes, offset: int) -> int:
    return (data[offset] << 8) | data[offset + 1]


def le16(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8)


def be24(data: bytes, offset: int) -> int:
    return (data[offset] << 16) | (data[offset + 1] << 8) | data[offset + 2]


def bcd(data: bytes, offset: int, length: int) -> int:
    value = 0
    for b in data[offset:offset + length]:
        value = value * 100 + (b >> 4) * 10 + (b & 0xF)
    return value


def complement_checksum(data: bytes) -> int:
    return (~sum(data)) & 0xFF


def bit_count(data: bytes, count: int) -> int:
    total = 0
    for index in range(count):
        total += (data[index >> 3] >> (index & 7)) & 1
    return total


def parse_standard_pouch(data: bytes, offset: int, capacity: int, key_items: bool = False) -> dict:
    count = min(data[offset], capacity)
    entries = []
    for i in range(count):
        if key_items:
            entries.append({"item": data[offset + 1 + i], "quantity": 1})
        else:
            entries.append({"item": data[offset + 1 + i * 2], "quantity": data[offset + 2 + i * 2]})
    terminator_at = offset + 1 + (count if key_items else count * 2)
    return {"count": count, "capacity": capacity, "entries": entries,
            "terminator_valid": data[terminator_at] == 0xFF}


def parse_tmhm_pouch(data: bytes, offset: int) -> dict:
    quantities = data[offset:offset + 57]
    return {"count": sum(q != 0 for q in quantities), "capacity": 57,
            "quantities": list(quantities)}


def parse_pokemon_list(data: bytes, offset: int, capacity: int, body_size: int,
                       generation: int, party: bool) -> dict:
    declared = data[offset]
    count = min(declared, capacity)
    body_start = offset + capacity + 2
    ot_start = body_start + body_size * capacity
    nickname_start = ot_start + STRING_LEN * capacity
    markers = list(data[offset + 1:offset + 1 + capacity])
    pokemon = []
    for i in range(count):
        body = data[body_start + i * body_size:body_start + (i + 1) * body_size]
        ot = data[ot_start + i * STRING_LEN:ot_start + (i + 1) * STRING_LEN]
        nick = data[nickname_start + i * STRING_LEN:nickname_start + (i + 1) * STRING_LEN]
        pokemon.append(parse_pokemon(body, ot, nick, generation, party))
    header_valid = declared <= capacity and all(
        (mark not in (0x00, 0xFF)) == (i < declared)
        for i, mark in enumerate(markers)
    )
    return {"declared_count": declared, "count": count, "capacity": capacity,
            "markers": markers, "pokemon": pokemon,
            "final_marker": data[offset + 1 + capacity],
            "header_valid": header_valid}


def parse_pokemon(body: bytes, ot_raw: bytes, nick_raw: bytes, generation: int, party: bool) -> dict:
    if generation == 1:
        internal = body[0]
        national = GEN1_INTERNAL_TO_NATIONAL[internal]
        result = {
            "species_internal": internal,
            "species": national,
            "name": species_name(national),
            "level": body[0x21] if party else body[3],
            "status": body[4],
            "types": [body[5], body[6]],
            "catch_rate_or_time_capsule_item": body[7],
            "moves": list(body[8:12]),
            "trainer_id": be16(body, 0x0C),
            "experience": be24(body, 0x0E),
            "evs": {"hp": be16(body, 0x11), "attack": be16(body, 0x13),
                    "defense": be16(body, 0x15), "speed": be16(body, 0x17),
                    "special": be16(body, 0x19)},
            "dvs": {"attack": body[0x1B] >> 4, "defense": body[0x1B] & 0xF,
                    "speed": body[0x1C] >> 4, "special": body[0x1C] & 0xF},
            "pp": [body[0x1D] & 0x3F, body[0x1E] & 0x3F, body[0x1F] & 0x3F, body[0x20] & 0x3F],
        }
        if party:
            result["hp"] = {"current": be16(body, 1), "maximum": be16(body, 0x22)}
            result["stats"] = {"attack": be16(body, 0x24), "defense": be16(body, 0x26),
                               "speed": be16(body, 0x28), "special": be16(body, 0x2A)}
    else:
        national = body[0]
        result = {
            "species": national,
            "name": species_name(national),
            "held_item": body[1],
            "moves": list(body[2:6]),
            "trainer_id": be16(body, 6),
            "experience": be24(body, 8),
            "evs": {"hp": be16(body, 0x0B), "attack": be16(body, 0x0D),
                    "defense": be16(body, 0x0F), "speed": be16(body, 0x11),
                    "special": be16(body, 0x13)},
            "dvs": {"attack": body[0x15] >> 4, "defense": body[0x15] & 0xF,
                    "speed": body[0x16] >> 4, "special": body[0x16] & 0xF},
            "pp": [body[0x17] & 0x3F, body[0x18] & 0x3F, body[0x19] & 0x3F, body[0x1A] & 0x3F],
            "friendship": body[0x1B],
            "pokerus": body[0x1C],
            "caught_data": be16(body, 0x1D),
            "level": body[0x1F],
        }
        if party:
            result["status"] = body[0x20]
            result["hp"] = {"current": be16(body, 0x22), "maximum": be16(body, 0x24)}
            result["stats"] = {"attack": be16(body, 0x26), "defense": be16(body, 0x28),
                               "speed": be16(body, 0x2A), "special_attack": be16(body, 0x2C),
                               "special_defense": be16(body, 0x2E)}
    result["ot"] = decode_text(ot_raw)
    result["nickname"] = decode_text(nick_raw)
    return result


def gen1_checksum(data: bytes) -> tuple[int, int, bool]:
    calculated = complement_checksum(data[0x2598:0x3523])
    stored = data[0x3523]
    return calculated, stored, calculated == stored


def gen2_checksum(data: bytes, version: str) -> dict:
    if version == "crystal":
        end, first, second = 0x2B82, 0x2D0D, 0x1F0D
    else:
        end, first, second = 0x2D68, 0x2D69, 0x7E6D
    calculated = sum(data[0x2009:end + 1]) & 0xFFFF
    stored1 = le16(data, first)
    stored2 = le16(data, second)
    return {"range": [0x2009, end], "calculated": calculated,
            "stored_primary": stored1, "stored_backup": stored2,
            "primary_valid": calculated == stored1,
            "backup_valid": calculated == stored2,
            "offsets": [first, second]}


def gen2_checksum_status(data: bytes, version: str) -> bool:
    c = gen2_checksum(data, version)
    return c["primary_valid"] and c["backup_valid"]


def parse_gen1(data: bytes) -> dict:
    calculated, stored, valid = gen1_checksum(data)
    box_size = 0x462
    boxes = []
    box_checksums = []
    for bank_index, base in enumerate((0x4000, 0x6000)):
        all_calc = complement_checksum(data[base:base + 6 * box_size])
        all_pos = base + 6 * box_size
        individual = []
        for i in range(6):
            box_offset = base + i * box_size
            calc = complement_checksum(data[box_offset:box_offset + box_size])
            pos = all_pos + 1 + i
            individual.append({"calculated": calc, "stored": data[pos], "valid": calc == data[pos]})
        box_checksums.append({
            "bank": bank_index + 2,
            "all_boxes": {"calculated": all_calc, "stored": data[all_pos], "valid": all_calc == data[all_pos]},
            "individual": individual,
        })
        for i in range(6):
            box_offset = base + i * box_size
            parsed = parse_pokemon_list(data, box_offset, 20, 33, 1, False)
            boxes.append({"number": bank_index * 6 + i + 1, "offset": box_offset, **parsed})

    current_raw = data[0x284C]
    current_index = current_raw & 0x7F
    active_box = parse_pokemon_list(data, 0x30C0, 20, 33, 1, False)
    party = parse_pokemon_list(data, 0x2F2C, 6, 44, 1, True)
    starter = data[0x29C3]
    version_hint = "yellow" if starter == 0x54 or (starter == 0 and data[0x271C] != 0) else "red/blue"

    return {
        "generation": 1,
        "regional_layout": "international",
        "version_hint": version_hint,
        "size": len(data),
        "checksum": {"calculated": calculated, "stored": stored, "valid": valid,
                     "range": [0x2598, 0x3522], "offset": 0x3523},
        "trainer": {
            "name": decode_text(data[0x2598:0x25A3]),
            "rival_name": decode_text(data[0x25F6:0x2601]),
            "id": be16(data, 0x2605),
            "money": bcd(data, 0x25F3, 3),
            "coins": bcd(data, 0x2850, 2),
            "badges": data[0x2602],
            "badge_count": data[0x2602].bit_count(),
            "playtime": {"hours": data[0x2CED], "maxed": data[0x2CEE] != 0,
                         "minutes": data[0x2CEF], "seconds": data[0x2CF0],
                         "frames": data[0x2CF1]},
            "pikachu_friendship": data[0x271C],
        },
        "pokedex": {
            "owned": bit_count(data[0x25A3:0x25B6], 151),
            "seen": bit_count(data[0x25B6:0x25C9], 151),
        },
        "inventory": {
            "bag": parse_standard_pouch(data, 0x25C9, 20),
            "pc": parse_standard_pouch(data, 0x27E6, 50),
        },
        "current_box": {
            "index_zero_based": current_index,
            "number": current_index + 1,
            "initialized": bool(current_raw & 0x80),
            "active_copy": active_box,
            "matches_stored_copy": current_index < 12 and data[0x30C0:0x30C0 + box_size] == data[(0x4000 if current_index < 6 else 0x6000) + (current_index % 6) * box_size:(0x4000 if current_index < 6 else 0x6000) + (current_index % 6) * box_size + box_size],
        },
        "party": party,
        "boxes": boxes,
        "box_checksums": box_checksums,
        "stored_box_count": sum(x["count"] for x in boxes),
        # In Gen 1 the current box cache inside the main save is authoritative;
        # the banked copy of that same box is only updated when changing boxes.
        "effective_box_count": sum(x["count"] for x in boxes) - boxes[current_index]["count"] + active_box["count"],
    }


def parse_gen2(data: bytes, version: str) -> dict:
    crystal = version == "crystal"
    if crystal:
        offs = {"time": 0x2052, "money": 0x23DC, "badges": 0x23E5,
                "current_box": 0x2700, "box_names": 0x2703, "party": 0x2865,
                "dex_caught": 0x2A27, "dex_seen": 0x2A47, "active_box": 0x2D10,
                "tmhm": 0x23E7, "items": 0x2420, "key": 0x244A, "balls": 0x2465,
                "pc": 0x247F, "gender": 0x3E3D}
    else:
        offs = {"time": 0x2053, "money": 0x23DB, "badges": 0x23E4,
                "current_box": 0x2724, "box_names": 0x2727, "party": 0x288A,
                "dex_caught": 0x2A4C, "dex_seen": 0x2A6C, "active_box": 0x2D6C,
                "tmhm": 0x23E6, "items": 0x241F, "key": 0x2449, "balls": 0x2464,
                "pc": 0x247E, "gender": None}

    box_size = 0x44E
    stride = box_size + 2
    boxes = []
    for i in range(14):
        box_offset = (0x4000 + i * stride) if i < 7 else (0x6000 + (i - 7) * stride)
        parsed = parse_pokemon_list(data, box_offset, 20, 32, 2, False)
        boxes.append({"number": i + 1, "offset": box_offset, **parsed})

    current_index = data[offs["current_box"]]
    active_box = parse_pokemon_list(data, offs["active_box"], 20, 32, 2, False)
    party = parse_pokemon_list(data, offs["party"], 6, 48, 2, True)
    stored_offset = boxes[current_index]["offset"] if current_index < len(boxes) else None
    mirror_matches = False if stored_offset is None else data[offs["active_box"]:offs["active_box"] + box_size] == data[stored_offset:stored_offset + box_size]
    badges = le16(data, offs["badges"])

    result = {
        "generation": 2,
        "regional_layout": "international",
        "version_hint": version,
        "size": len(data),
        "checksum": gen2_checksum(data, version),
        "validity_markers": {
            "primary": [data[0x2008], data[offs["active_box"] - 1]],
            "expected": [99, 127],
        },
        "trainer": {
            "name": decode_text(data[0x200B:0x2016]),
            "rival_name": decode_text(data[0x2021:0x202C]),
            "id": be16(data, 0x2009),
            "money": be24(data, offs["money"]),
            "coins": be16(data, offs["money"] + 7),
            "johto_badges": badges & 0xFF,
            "kanto_badges": badges >> 8,
            "badge_count": badges.bit_count(),
            "gender": None if offs["gender"] is None else data[offs["gender"]],
            "playtime": {"hours": be16(data, offs["time"]),
                         "minutes": data[offs["time"] + 2],
                         "seconds": data[offs["time"] + 3]},
        },
        "pokedex": {
            "owned": bit_count(data[offs["dex_caught"]:offs["dex_caught"] + 32], 251),
            "seen": bit_count(data[offs["dex_seen"]:offs["dex_seen"] + 32], 251),
        },
        "inventory": {
            "tmhm": parse_tmhm_pouch(data, offs["tmhm"]),
            "items": parse_standard_pouch(data, offs["items"], 20),
            "key_items": parse_standard_pouch(data, offs["key"], 26, True),
            "balls": parse_standard_pouch(data, offs["balls"], 12),
            "pc": parse_standard_pouch(data, offs["pc"], 50),
        },
        "current_box": {
            "index_zero_based": current_index,
            "number": current_index + 1 if current_index < 14 else None,
            "active_copy": active_box,
            "matches_stored_copy": mirror_matches,
        },
        "box_names": [decode_text(data[offs["box_names"] + i * 9:offs["box_names"] + (i + 1) * 9]) for i in range(14)],
        "party": party,
        "boxes": boxes,
        "stored_box_count": sum(x["count"] for x in boxes),
        # Gen 2 treats the banked box list as authoritative on load; the active
        # box copy is normally synchronized during save but is not checksummed.
        "effective_box_count": sum(x["count"] for x in boxes),
    }

    if crystal:
        primary_len = 0xB7A
        result["backup"] = {
            "primary_copy_range": [0x2009, 0x2B82],
            "backup_range": [0x1209, 0x1B82],
            "copy_matches": data[0x2009:0x2009 + primary_len] == data[0x1209:0x1209 + primary_len],
            "markers": {"primary": [data[0x2008], data[0x2D0F]],
                        "backup": [data[0x1208], data[0x1F0F]],
                        "expected": [99, 127]},
        }
    return result


def detect_and_parse(data: bytes) -> dict:
    raw = data[:SAVE_SIZE]
    if len(raw) != SAVE_SIZE:
        raise ValueError(f"expected at least {SAVE_SIZE} bytes, got {len(data)}")

    # A valid main checksum is the strongest practical discriminator. Gen 1
    # and Gen 2 overlap very little in their meaningful offsets.
    if gen1_checksum(raw)[2]:
        out = parse_gen1(raw)
    elif gen2_checksum_status(raw, "crystal"):
        out = parse_gen2(raw, "crystal")
    elif gen2_checksum_status(raw, "gold/silver"):
        out = parse_gen2(raw, "gold/silver")
    else:
        # Fall back to the least implausible checksum for diagnostics.
        candidates = [
            ("gen1", abs(gen1_checksum(raw)[0] - gen1_checksum(raw)[1])),
            ("gen2-crystal", abs(gen2_checksum(raw, "crystal")["calculated"] - gen2_checksum(raw, "crystal")["stored_primary"])),
            ("gen2-gold/silver", abs(gen2_checksum(raw, "gold/silver")["calculated"] - gen2_checksum(raw, "gold/silver")["stored_primary"])),
        ]
        kind = min(candidates, key=lambda x: x[1])[0]
        if kind == "gen1":
            out = parse_gen1(raw)
        elif kind == "gen2-crystal":
            out = parse_gen2(raw, "crystal")
        else:
            out = parse_gen2(raw, "gold/silver")
        out["warning"] = "No primary checksum validated; parsed using closest candidate."

    if len(data) > SAVE_SIZE:
        out["trailing_bytes"] = len(data) - SAVE_SIZE
        out["trailing_note"] = "Probably emulator real-time-clock state; first 32 KiB are the SRAM save."
    return out


def compact_party(party: dict) -> list[str]:
    return [f"{p['name']} Lv.{p['level']}" for p in party["pokemon"]]


def summarize(path: Path, result: dict) -> str:
    trainer = result["trainer"]
    play = trainer["playtime"]
    box_counts = [x["count"] for x in result["boxes"]]
    lines = [
        f"{path.name}: Gen {result['generation']} {result['version_hint']} ({result['regional_layout']})",
        f"  trainer={trainer['name']!r} id={trainer['id']} money={trainer['money']} badges={trainer['badge_count']} time={play['hours']}:{play['minutes']:02}:{play['seconds']:02}",
        f"  checksum={'valid' if result['checksum'].get('valid', result['checksum'].get('primary_valid') and result['checksum'].get('backup_valid')) else 'INVALID'}; dex owned/seen={result['pokedex']['owned']}/{result['pokedex']['seen']}",
        f"  party={result['party']['count']}: " + ", ".join(compact_party(result["party"])),
        f"  boxes: current={result['current_box']['number']} effective_total={result['effective_box_count']} banked_total={result['stored_box_count']} counts={box_counts}",
    ]
    if result["generation"] == 1:
        valid_box_checks = sum(1 for bank in result["box_checksums"] for x in bank["individual"] if x["valid"])
        lines.append(f"  box checksums: {valid_box_checks}/12 individual valid; active-current-copy matches bank={result['current_box']['matches_stored_copy']} (mismatch is normal)")
    else:
        lines.append(f"  active box mirror matches stored={result['current_box']['matches_stored_copy']} (Gen 2 mirrors can legitimately desynchronize)")
        if "backup" in result:
            lines.append(f"  crystal backup copy matches={result['backup']['copy_matches']}")
    if "warning" in result:
        lines.append("  WARNING: " + result["warning"])
    return "\n".join(lines)


def main() -> int:
    root = Path(__file__).parent
    paths = sorted((root / "saves").glob("*.sav")) if (root / "saves").is_dir() else []
    if len(sys.argv) > 1:
        paths = [Path(x) for x in sys.argv[1:]]
    if not paths:
        print("No .sav files found. Put them in saves/ or pass paths as arguments.", file=sys.stderr)
        return 2

    all_results = {}
    for path in paths:
        data = path.read_bytes()
        result = detect_and_parse(data)
        all_results[path.name] = result
        print(summarize(path, result))
        print()

    out = root / "analysis_report.json"
    out.write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    print(f"Wrote {out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
