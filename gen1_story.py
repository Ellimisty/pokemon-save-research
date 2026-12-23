#!/usr/bin/env python3
"""Story-milestone presets for Gen 1 save manufacture.

A milestone represents "the player has just finished X".  Applying one:

1. zeroes ALL progression state (event flags, hidden item/coin flags, town
   flags, badges, script bytes) — because the template may be a post-game
   save and leftover bits would be incoherent;
2. sets the cumulative landmark bits/items/badges/towns for every milestone
   up to and including the chosen one, in canonical game order.

Scope: landmark progression only — mandatory story beats, key items, gyms,
and the major scripted sequences.  Optional content (hidden items, optional
trainers, fossils, in-game trades) is left clear, which is itself a coherent
reachable state: the player simply skipped it.  Bits set inside transient
scene states are omitted deliberately — they are clear again in any resting
state (see GEN1_PROGRESSION_COUNTING.md).
"""

from __future__ import annotations

import re
from pathlib import Path

# Town-visited bit indexes follow the city map ordering (BuildFlyLocationsList
# iterates map numbers 0..NUM_CITY_MAPS-1).
TOWNS = {
    "pallet": 0, "viridian": 1, "pewter": 2, "cerulean": 3, "lavender": 4,
    "vermilion": 5, "celadon": 6, "fuchsia": 7, "cinnabar": 8, "indigo": 9,
    "saffron": 10,
}

# Badge byte bit order (wBadgeFlags / save offset 0x2602).
BADGES = {
    "boulder": 0, "cascade": 1, "thunder": 2, "rainbow": 3,
    "soul": 4, "marsh": 5, "volcano": 6, "earth": 7,
}

# Ordered cumulative milestones.  Each entry: events (bit names), badges,
# towns, items (key items/HMs that should be in the bag), script_bytes
# (wXxxCurScript name -> resting value).
MILESTONES: list[tuple[str, str, dict]] = [
    ("new_game", "no progress at all", {
        "towns": ["pallet"],
    }),
    ("got_starter", "chosen starter in Oak's lab", {
        "events": [
            "EVENT_OAK_APPEARED_IN_PALLET",
            "EVENT_FOLLOWED_OAK_INTO_LAB",
            "EVENT_FOLLOWED_OAK_INTO_LAB_2",
            "EVENT_GOT_STARTER",
            "EVENT_BATTLED_RIVAL_IN_OAKS_LAB",
        ],
        "towns": ["pallet"],
        "script_bytes": {"wOaksLabCurScript": 10, "wPalletTownCurScript": 1},
    }),
    ("got_pokedex", "delivered Oak's parcel, received Pokédex", {
        "events": [
            "EVENT_GOT_OAKS_PARCEL",
            "EVENT_OAK_GOT_PARCEL",
            "EVENT_GOT_POKEDEX",
            "EVENT_GOT_TOWN_MAP",
        ],
        "items": ["TOWN_MAP"],
        "towns": ["pallet", "viridian"],
        "script_bytes": {"wViridianMartCurScript": 2},
    }),
    ("post_brock", "defeated Brock (Boulder Badge)", {
        "events": ["EVENT_BEAT_BROCK"],
        "badges": ["boulder"],
        "towns": ["pewter"],
    }),
    ("post_misty", "defeated Misty, helped Bill (Cascade Badge)", {
        "events": [
            "EVENT_BEAT_CERULEAN_RIVAL",
            "EVENT_BEAT_CERULEAN_ROCKET_THIEF",
            "EVENT_BEAT_MISTY",
            "EVENT_MET_BILL",
            "EVENT_BILL_SAID_USE_CELL_SEPARATOR",
            "EVENT_USED_CELL_SEPARATOR_ON_BILL",
            "EVENT_MET_BILL_2",
            "EVENT_LEFT_BILLS_HOUSE_AFTER_HELPING",
            "EVENT_GOT_SS_TICKET",
        ],
        "items": ["S_S_TICKET"],
        "badges": ["cascade"],
        "towns": ["cerulean"],
        "script_bytes": {"wBillsHouseCurScript": 3},
    }),
    ("post_surge", "SS Anne departed, defeated Lt. Surge (Thunder Badge)", {
        "events": [
            "EVENT_RUBBED_CAPTAINS_BACK",
            "EVENT_GOT_HM01",
            "EVENT_SS_ANNE_LEFT",
            "EVENT_WALKED_PAST_GUARD_AFTER_SS_ANNE_LEFT",
            "EVENT_BEAT_LT_SURGE",
        ],
        "items": ["HM01"],
        "badges": ["thunder"],
        "towns": ["vermilion"],
    }),
    ("post_erika", "defeated Erika (Rainbow Badge)", {
        "events": ["EVENT_BEAT_ERIKA"],
        "badges": ["rainbow"],
        "towns": ["lavender", "celadon"],
    }),
    ("post_fuji", "cleared Pokémon Tower, rescued Mr. Fuji", {
        "events": [
            "EVENT_FOUND_ROCKET_HIDEOUT",
            "EVENT_ROCKET_DROPPED_LIFT_KEY",
            "EVENT_BEAT_ROCKET_HIDEOUT_GIOVANNI",
            "EVENT_BEAT_POKEMON_TOWER_RIVAL",
            "EVENT_BEAT_GHOST_MAROWAK",
            "EVENT_RESCUED_MR_FUJI",
            "EVENT_RESCUED_MR_FUJI_2",
            "EVENT_GOT_POKE_FLUTE",
        ],
        "items": ["SILPH_SCOPE", "LIFT_KEY"],
        "towns": ["lavender"],
    }),
    ("post_koga", "defeated Koga, Safari Zone secrets (Soul Badge)", {
        "events": [
            "EVENT_BEAT_KOGA",
            "EVENT_GAVE_GOLD_TEETH",
            "EVENT_GOT_HM04",
            "EVENT_GOT_HM03",
            "EVENT_GOT_HM02",
            "EVENT_BEAT_ROUTE12_SNORLAX",
        ],
        "items": ["HM02", "HM03", "HM04", "SILPH_SCOPE", "LIFT_KEY"],
        "badges": ["soul"],
        "towns": ["fuchsia"],
    }),
    ("post_sabrina", "liberated Silph Co, defeated Sabrina (Marsh Badge)", {
        "events": [
            "EVENT_BEAT_SILPH_CO_RIVAL",
            "EVENT_BEAT_SILPH_CO_GIOVANNI",
            "EVENT_GOT_MASTER_BALL",
            "EVENT_BEAT_SABRINA",
        ],
        "items": ["CARD_KEY", "MASTER_BALL"],
        "badges": ["marsh"],
        "towns": ["saffron"],
    }),
    ("post_blaine", "cleared Pokémon Mansion, defeated Blaine (Volcano Badge)", {
        "events": [
            "EVENT_BEAT_BLAINE",
            "EVENT_CINNABAR_GYM_GATE0_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE1_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE2_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE3_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE4_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE5_UNLOCKED",
            "EVENT_CINNABAR_GYM_GATE6_UNLOCKED",
        ],
        "badges": ["volcano"],
        "towns": ["cinnabar"],
    }),
    ("post_giovanni", "defeated Giovanni in Viridian (Earth Badge)", {
        "events": [
            "EVENT_VIRIDIAN_GYM_OPEN",
            "EVENT_BEAT_VIRIDIAN_GYM_GIOVANNI",
        ],
        "badges": ["earth"],
    }),
    ("champion", "beat the Elite Four and the rival (Hall of Fame)", {
        "events": [
            "EVENT_BEAT_LORELEIS_ROOM_TRAINER_0",
            "EVENT_BEAT_BRUNOS_ROOM_TRAINER_0",
            "EVENT_BEAT_AGATHAS_ROOM_TRAINER_0",
            "EVENT_BEAT_LANCES_ROOM_TRAINER_0",
            "EVENT_BEAT_LANCE",
            "EVENT_BEAT_CHAMPION_RIVAL",
        ],
        "towns": ["indigo"],
        "hall_of_fame": 1,
    }),
]

ALIASES = {
    "start": "new_game", "starter": "got_starter", "pokedex": "got_pokedex",
    "brock": "post_brock", "misty": "post_misty", "surge": "post_surge",
    "erika": "post_erika", "fuji": "post_fuji", "koga": "post_koga",
    "sabrina": "post_sabrina", "blaine": "post_blaine",
    "giovanni": "post_giovanni", "league": "champion", "post_game": "champion",
}


def _asm_int(token: str) -> int:
    return int(token[1:], 16) if token.startswith("$") else int(token, 0)


def _fallback_tables() -> dict:
    import json
    path = Path(__file__).with_name("gen1_story_data.json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def parse_event_constants(pokered: Path) -> dict[str, int]:
    """Map EVENT_* name -> bit index in wEventFlags."""
    if not (pokered / "constants/event_constants.asm").exists():
        return _fallback_tables().get("events", {})
    out: dict[str, int] = {}
    value = 0
    for line in (pokered / "constants/event_constants.asm").read_text(encoding="utf-8").splitlines():
        line = line.split(";")[0].strip()
        m = re.match(r"const\s+(EVENT_\w+)$", line)
        if m:
            out[m.group(1)] = value
            value += 1
        elif line.startswith("const_def"):
            value = 0
        elif line.startswith("const_skip"):
            parts = line.split()
            value += _asm_int(parts[1]) if len(parts) > 1 else 1
        elif line.startswith("const_next"):
            value = _asm_int(line.split()[1])
    return out


def parse_script_byte_layout(pokered: Path) -> dict[str, int]:
    """Map wXxxCurScript name -> byte index within wGameProgressFlags."""
    if not (pokered / "ram/wram.asm").exists():
        return _fallback_tables().get("scripts", {})
    lines = (pokered / "ram/wram.asm").read_text(encoding="utf-8").splitlines()
    out: dict[str, int] = {}
    in_section = False
    offset = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("wGameProgressFlags::"):
            in_section = True
            continue
        if in_section and stripped.startswith("wGameProgressFlagsEnd::"):
            break
        if not in_section:
            continue
        m = re.match(r"(w\w+CurScript)::\s*(?:db)?", stripped)
        if m:
            out[m.group(1)] = offset
            if stripped.endswith("db"):
                offset += 1
            continue
        if stripped == "db":
            offset += 1
        elif stripped.startswith("ds "):
            offset += int(stripped.split()[1])
    return out


def milestone_names() -> list[str]:
    return [key for key, _desc, _data in MILESTONES]


def resolve_milestone(name: str) -> str:
    key = name.lower().replace("-", "_").replace(" ", "_")
    key = ALIASES.get(key, key)
    if key not in milestone_names():
        raise ValueError(f"unknown milestone {name!r}; choices: {', '.join(milestone_names())}")
    return key


def story_layers(name: str) -> list[tuple[str, dict]]:
    """All milestone layers up to and including the chosen one."""
    key = resolve_milestone(name)
    layers = []
    for mkey, _desc, data in MILESTONES:
        layers.append((mkey, data))
        if mkey == key:
            break
    return layers


def apply_story(data: bytearray, name: str, pokered: Path) -> dict:
    """Zero all progression state, then apply cumulative milestone layers."""
    events = parse_event_constants(pokered)
    scripts = parse_script_byte_layout(pokered)

    # zero everything first: the template may be a completed save
    data[0x29F3:0x29F3 + 320] = bytes(320)      # wEventFlags
    data[0x299C:0x299C + 14] = bytes(14)        # hidden items
    data[0x29AA:0x29AA + 2] = bytes(2)          # hidden coins
    data[0x29B7:0x29B7 + 2] = bytes(2)          # town visited
    data[0x289C:0x289C + 200] = bytes(200)      # script bytes
    data[0x2602] = 0                            # badges
    data[0x284E] = 0                            # num HoF teams
    data[0x25A3:0x25A3 + 19] = bytes(19)        # dex owned
    data[0x25B6:0x25B6 + 19] = bytes(19)        # dex seen

    # A fresh playthrough has empty boxes; clear them all (banked copies and
    # the active-box mirror).  The party is left alone because a valid save
    # needs at least one party member — specify one in the spec.
    for i in range(12):
        base = (0x4000 + i * 0x462) if i < 6 else (0x6000 + (i - 6) * 0x462)
        data[base:base + 0x462] = bytes(0x462)
        data[base + 1 + 20] = 0xFF  # species-list terminator
    data[0x30C0:0x30C0 + 0x462] = bytes(0x462)
    data[0x30C0 + 1 + 20] = 0xFF

    applied_events: list[str] = []
    unknown_events: list[str] = []
    badges: set[int] = set()
    towns: set[int] = set()
    items: list[str] = []
    script_bytes: dict[str, int] = {}

    for _key, layer in story_layers(name):
        for event in layer.get("events", []):
            bit = events.get(event)
            if bit is None:
                unknown_events.append(event)
                continue
            data[0x29F3 + (bit >> 3)] |= 1 << (bit & 7)
            applied_events.append(event)
        for badge in layer.get("badges", []):
            badges.add(BADGES[badge])
        for town in layer.get("towns", []):
            towns.add(TOWNS[town])
        for item in layer.get("items", []):
            if item not in items:
                items.append(item)
        script_bytes.update(layer.get("script_bytes", {}))

    if unknown_events:
        raise ValueError(f"unknown event constants: {unknown_events}")

    data[0x2602] = sum(1 << b for b in badges)
    for town in towns:
        data[0x29B7 + (town >> 3)] |= 1 << (town & 7)
    for script, value in script_bytes.items():
        index = scripts.get(script)
        if index is None:
            raise ValueError(f"unknown script byte {script!r}")
        data[0x289C + index] = value & 0xFF

    hof = max((layer.get("hall_of_fame", 0) for _k, layer in story_layers(name)), default=0)
    if hof:
        data[0x284E] = hof

    return {
        "events_set": len(applied_events),
        "badges": sorted(badges),
        "towns": sorted(towns),
        "key_items": items,
        "script_bytes": script_bytes,
    }
