#!/usr/bin/env python3
"""Parse Pokemon Gen 4 (Platinum) 512 KiB .sav files.

Validated against real saves. Format references: pokeplatinum decompilation
(src/savedata.c, include/savedata/) cross-checked with PKHeX SAV4/PK4.

Structure: two 0x40000 partitions, each holding a general block (everything
except boxes) and a storage block (boxes). Active copy selected by footer
save counter. Blocks end with a 0x14-byte footer (counter, size, magic
0x20060623, CRC16-CCITT over the block minus footer).
"""
import struct, sys
from pathlib import Path

SAVE_SIZE = 0x80000
PARTITION = 0x40000

# platinum layout constants
PT = {
    "general_size": 0xCF2C,
    "storage_size": 0x121E4,
    "trainer": 0x68, "party": 0xA0, "pokedex": 0x1328,
    "event_work": 0xDAC, "event_flag": 0xFEC,
    "footer_size": 0x14,
    "magic": 0x20060623,
}
STORED = 136
PARTY_MON = 236
BOXES = 18
MONS_PER_BOX = 30

# substructure permutation table (PKHeX BlockPosition): rows of 4, indexed by
# (pv >> 13) & 31; rows 24-31 duplicate 0-7.
BLOCK_POSITION = [
    0,1,2,3, 0,1,3,2, 0,2,1,3, 0,3,1,2, 0,2,3,1, 0,3,2,1, 1,0,2,3, 1,0,3,2,
    2,0,1,3, 3,0,1,2, 2,0,3,1, 3,0,2,1, 1,2,0,3, 1,3,0,2, 2,1,0,3, 3,1,0,2,
    2,3,0,1, 3,2,0,1, 1,2,3,0, 1,3,2,0, 2,1,3,0, 3,1,2,0, 2,3,1,0, 3,2,1,0,
    0,1,2,3, 0,1,3,2, 0,2,1,3, 0,3,1,2, 0,2,3,1, 0,3,2,1, 1,0,2,3, 1,0,3,2,
]


def crc16_ccitt(buf):
    crc = 0xFFFF
    for b in buf:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def crypt_array(data, seed):
    """XOR each u16 in data with LCG stream (seed advances per u16)."""
    out = bytearray(data)
    for i in range(0, len(out) - 1, 2):
        seed = (0x41C64E6D * seed + 0x6073) & 0xFFFFFFFF
        xor = seed >> 16
        v = out[i] | (out[i + 1] << 8)
        v ^= xor
        out[i] = v & 0xFF
        out[i + 1] = (v >> 8) & 0xFF
    return bytes(out)


def unshuffle(shuf, sv):
    """Invert the substructure shuffle, replicating PKHeX's swap algorithm.

    shuffle[i] = which block TYPE should be at position i after unshuffling.
    We swap actual 32-byte blocks until position i holds type shuffle[i].
    """
    blocks = [shuf[i * 32:(i + 1) * 32] for i in range(4)]
    order = BLOCK_POSITION[sv * 4: sv * 4 + 4]
    perm = [0, 1, 2, 3]      # perm[pos] = which original block sits at pos
    slot = [0, 1, 2, 3]      # slot[orig] = where it sits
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


def decrypt45(data):
    """Decrypt a gen4 pokemon struct (136 or 236 bytes). Returns canonical bytes."""
    data = bytearray(data)
    pv = struct.unpack("<I", data[0:4])[0]
    chk = struct.unpack("<H", data[6:8])[0]
    sv = (pv >> 13) & 31
    body = crypt_array(data[8:STORED], chk)
    body = unshuffle(body, sv)
    out = data[:8] + body
    if len(data) > STORED:
        tail = crypt_array(data[STORED:PARTY_MON], pv)
        out += tail
    return out


def u16(d, o):
    return struct.unpack("<H", d[o:o + 2])[0]


def u32(d, o):
    return struct.unpack("<I", d[o:o + 4])[0]


CHARSET = None

def load_charset():
    global CHARSET
    if CHARSET is None:
        import json
        CHARSET = json.loads((Path(__file__).parent / "gen4_charset.json").read_text())
    return CHARSET

def decode_text(d, maxlen):
    table = load_charset()
    chars = []
    for i in range(maxlen):
        c = u16(d, i * 2)
        if c in (0, 0xFFFF):
            break
        chars.append(chr(table[c]) if c < len(table) and table[c] else "?")
    return "".join(chars)


def parse_pk4(raw):
    if len(raw) < STORED:
        return None
    mon = decrypt45(raw[:PARTY_MON] if len(raw) >= PARTY_MON else raw[:STORED])
    species = u16(mon, 0x08)
    if species == 0 or species > 493:
        return None
    iv32 = u32(mon, 0x38)
    out = {
        "personality": u32(mon, 0),
        "checksum": u16(mon, 6),
        "species": species,
        "item": u16(mon, 0x0A),
        "ot_id": u32(mon, 0x0C),
        "exp": u32(mon, 0x10),
        "ability": mon[0x15],
        "evs": {"hp": mon[0x18], "attack": mon[0x19], "defense": mon[0x1A],
                "speed": mon[0x1B], "sp_attack": mon[0x1C], "sp_defense": mon[0x1D]},
        "moves": [u16(mon, 0x28 + i * 2) for i in range(4)],
        "pp": [mon[0x30 + i] for i in range(4)],
        "ivs": {"hp": iv32 & 0x1F, "attack": (iv32 >> 5) & 0x1F, "defense": (iv32 >> 10) & 0x1F,
                "speed": (iv32 >> 15) & 0x1F, "sp_attack": (iv32 >> 20) & 0x1F,
                "sp_defense": (iv32 >> 25) & 0x1F},
        "is_egg": bool((iv32 >> 30) & 1),
        "nickname": decode_text(mon[0x48:], 11),
        "ot": decode_text(mon[0x68:], 8),
        "met_level": mon[0x84] & 0x7F,
        "raw": mon,
    }
    if len(mon) >= PARTY_MON and len(raw) >= PARTY_MON:
        out["status"] = u32(mon, 0x88)
        out["level"] = mon[0x8C]
        out["hp"] = u16(mon, 0x8E)
        out["max_hp"] = u16(mon, 0x90)
        out["stats"] = {"attack": u16(mon, 0x92), "defense": u16(mon, 0x94),
                        "speed": u16(mon, 0x96), "sp_attack": u16(mon, 0x98),
                        "sp_defense": u16(mon, 0x9A)}
    return out


def footer_counter(data, offset, size):
    """Save counter at footer+4 within the block's trailing 0x14 bytes."""
    base = offset + size - 0x14
    return u32(data, base + 4), u32(data, base)


def active_block(data, offset, size):
    """Return (active_offset, backup_offset) for the block across partitions."""
    c0, x0 = footer_counter(data, offset, size)
    c1, x1 = footer_counter(data, offset + PARTITION, size)
    # the newer copy has the larger counter (u32 wraparound ignored — saves don't wrap)
    if c0 >= c1:
        return offset, offset + PARTITION
    return offset + PARTITION, offset


def parse_save(data, layout=PT):
    gsize, ssize = layout["general_size"], layout["storage_size"]
    result = {"checksums": {}}
    # validate checksums in both partitions
    for part in (0, PARTITION):
        g = data[part: part + gsize]
        calc = crc16_ccitt(g[:-layout["footer_size"]])
        stored = u16(g, gsize - 2)
        result["checksums"][f"general_{part:x}"] = (calc == stored)
        soff = part + gsize
        s = data[soff: soff + ssize]
        calc = crc16_ccitt(s[:-layout["footer_size"]])
        stored = u16(s, ssize - 2)
        result["checksums"][f"storage_{part:x}"] = (calc == stored)

    goff, _ = active_block(data, 0, gsize)
    soff, _ = active_block(data, gsize, ssize)
    result["active_partition"] = goff // PARTITION
    G = data[goff: goff + gsize]
    S = data[soff: soff + ssize]

    # trainer info (gen4 text is UTF-16LE; exact struct from pokeplatinum)
    t = layout["trainer"]
    result["trainer"] = {
        "id": u32(G, t),
        "name": decode_text(G[t + 4:], 8),
        "money": u32(G, t + 0x14),
        "gender": G[t + 0x18],
        "language": G[t + 0x19],
        "badges": bin(G[t + 0x1A]).count("1"),
        "playtime_hours": u16(G, t + 0x22),
        "playtime_minutes": G[t + 0x24],
    }

    # party: 6 structs of 236 starting AT the party offset; count u32 just before
    pofs = layout["party"]
    count = u32(G, pofs - 4)
    party = []
    for i in range(min(count, 6)):
        mon = parse_pk4(G[pofs + i * PARTY_MON: pofs + (i + 1) * PARTY_MON])
        if mon:
            party.append(mon)
    result["party"] = party
    result["party_count"] = count

    # boxes in storage block: 18 boxes x 30 mons x 136 bytes, starting at +4
    boxes = []
    boxsize = MONS_PER_BOX * STORED  # 4080
    for b in range(BOXES):
        base = 4 + b * boxsize
        mons = []
        for i in range(MONS_PER_BOX):
            raw = S[base + i * STORED: base + (i + 1) * STORED]
            mon = parse_pk4(raw)
            if mon:
                mons.append(mon)
        boxes.append({"number": b + 1, "count": len(mons), "pokemon": mons})
    result["boxes"] = boxes

    # event vars / flags
    vw, vf = layout["event_work"], layout["event_flag"]
    nvars = (vf - vw) // 2
    result["vars"] = [u16(G, vw + i * 2) for i in range(nvars)]
    nflagbytes = gsize - vf  # generous; flag count is 0xB60 bits = 364 bytes
    result["flags"] = G[vf: vf + 364]

    # pokedex raw region
    result["pokedex_raw"] = layout["pokedex"]
    return result


def summarize(r):
    lines = ["checksums: " + " ".join(f"{k}={'OK' if v else 'BAD'}" for k, v in r["checksums"].items()),
             f"active partition: {r['active_partition']}",
             ""]
    t = r["trainer"]
    lines.append(f"trainer '{t['name']}' money={t['money']} badges={t['badges']} time={t['playtime_hours']}:{t['playtime_minutes']:02}")
    lines.append("party(%d): %s" % (r["party_count"], ", ".join(
        f"#{m['species']} L{m.get('level','?')} '{m['nickname']}'" for m in r["party"])))
    lines.append("boxes: " + ", ".join(f"B{b['number']}:{b['count']}" for b in r["boxes"] if b["count"]))
    return "\n".join(lines)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "saves/platinum_vivek.sav"
    data = Path(target).read_bytes()[:SAVE_SIZE]
    print(summarize(parse_save(data)))
