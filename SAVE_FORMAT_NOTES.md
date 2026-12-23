# Pokémon Gen 1/2 battery-save format notes

Scope: the six international English save files in `saves/` (Red, Blue, Yellow, Gold, Silver, Crystal). These are raw battery-backed SRAM dumps, not emulator save states. `.sav` and `.srm` are normally the same payload.

Primary references used: PKHeX (`SAV1.cs`, `SAV2.cs`, `SAV1Offsets.cs`, `SAV2Offsets.cs`, `PokeList1.cs`, `PokeList2.cs`, `PK1.cs`, `PK2.cs`) and the pret `pokered`/`pokecrystal` disassemblies. Relevant copies are in `reference/`.

## 1. File shape

Normal Gen 1 and international Gen 2 saves are exactly **32 KiB** (`0x8000`), four SRAM banks of `0x2000` bytes each. A file offset is just the linear SRAM offset; no sector table or container header exists.

Some emulator Gen 2 files append real-time-clock state after the first 32 KiB. Treat those bytes as emulator metadata and parse only the first `0x8000` bytes unless intentionally supporting that emulator extension. Japanese Crystal is an exception: it uses 64 KiB of SRAM.

There is **no magic number and no reliable version byte**. Red and Blue are indistinguishable from save data alone; Gold and Silver are likewise indistinguishable. Yellow can usually be inferred from the Pikachu starter/friendship fields, and Crystal from its checksum layout.

## 2. Common encodings

- Text uses a proprietary one-byte character encoding, not ASCII.
  - International uppercase letters are `0x80..0x99` = `A..Z`.
  - Lowercase letters are `0xA0..0xB9` = `a..z`.
  - Digits are `0xF6..0xFF` = `0..9`.
  - Space is `0x7F`; normal string terminator is `0x50`; `0x00` also terminates in practice.
  - Strings are fixed-width fields and can contain unused/trash bytes after the terminator.
- Pokémon and trainer names in international saves use 11-byte slots. Meaningful trainer names are limited to 7 characters and nicknames to 10; the extra byte is terminator/padding.
- Most multibyte gameplay integers are **big-endian** (trainer ID, stats, EXP pieces, Gen 2 money/playtime hours). The Gen 2 checksum itself is stored **little-endian**.
- Pokédex bitfields use least-significant-bit-first order: species 1 is bit 0 of byte 0, species 2 is bit 1, etc.
- Item lists normally are: count byte, entries, then `0xFF` terminator. Ordinary entries are `(item id, quantity)` byte pairs. Gen 2 key-item entries are only item IDs. Gen 2 TM/HM storage is different: 57 quantity bytes indexed by machine slot, with zero meaning absent.

## 3. Pokémon list layout

Party and PC boxes share the same list container:

```text
u8                    occupied count
u8[capacity + 1]      species/egg markers; the final marker is canonically 0xFF
body[capacity]        fixed-size Pokémon records, no names inside
str[capacity]         original-trainer names, one fixed-width string per slot
str[capacity]         nicknames, one fixed-width string per slot
```

Only the first `count` slots are semantically live. Later bytes may be old trash. In Gen 2, marker `0xFD` means egg; `0xFF` means empty. Never-written lists can be mostly or entirely zero-filled, so `0x00` is also an empty/trash marker in practice. Do not validate occupancy from the final `0xFF` marker alone; compare the count byte against which marker slots contain nonzero/non-`0xFF` values. A Gen 1 banked copy of the currently selected box can additionally contain a zero count plus stale species markers because the live copy at `0x30C0` is what matters.

International dimensions:

| Generation | List | Capacity | Body size | Strings | Total |
|---|---:|---:|---:|---:|---:|
| 1 | party | 6 | 44 | 11 each | 404 (`0x194`) |
| 1 | box | 20 | 33 | 11 each | 1122 (`0x462`) |
| 2 | party | 6 | 48 | 11 each | 428 (`0x1AC`) |
| 2 | box | 20 | 32 | 11 each | 1102 (`0x44E`) |

Gen 2 box spacing includes two extra padding bytes, so consecutive stored boxes are `0x450` apart even though meaningful box data is `0x44E`.

## 4. Pokémon record bodies

### Gen 1 stored record (33 bytes)

Party records are these 33 bytes plus an 11-byte battle-stat extension.

| Offset | Size | Meaning |
|---:|---:|---|
| 0x00 | 1 | species, **Gen 1 internal order**, not National Dex order |
| 0x01 | 2 | current HP, big-endian |
| 0x03 | 1 | level when boxed |
| 0x04 | 1 | status condition |
| 0x05-0x06 | 2 | type 1, type 2 |
| 0x07 | 1 | catch rate; doubles as the item translation byte for Time Capsule transfer |
| 0x08-0x0B | 4 | moves 1-4 |
| 0x0C-0x0D | 2 | trainer ID, big-endian |
| 0x0E-0x10 | 3 | experience, 24-bit big-endian |
| 0x11-0x1A | 10 | HP/Attack/Defense/Speed/Special EVs, big-endian u16 each |
| 0x1B-0x1C | 2 | four DV nibbles: attack/defense then speed/special |
| 0x1D-0x20 | 4 | move PP; low 6 bits are PP, high 2 bits are PP-Up count |

Party extension:

| Offset | Size | Meaning |
|---:|---:|---|
| 0x21 | 1 | current level |
| 0x22-0x23 | 2 | maximum HP |
| 0x24-0x2B | 8 | Attack/Defense/Speed/Special battle stats, big-endian u16 each |

Gen 1 species bytes require conversion through the internal-species table. `analyze_saves.py` embeds the table.

### Gen 2 stored record (32 bytes)

Party records are these 32 bytes plus a 16-byte battle-stat extension.

| Offset | Size | Meaning |
|---:|---:|---|
| 0x00 | 1 | species, already National Dex order |
| 0x01 | 1 | held item |
| 0x02-0x05 | 4 | moves 1-4 |
| 0x06-0x07 | 2 | trainer ID, big-endian |
| 0x08-0x0A | 3 | experience, 24-bit big-endian |
| 0x0B-0x14 | 10 | HP/Attack/Defense/Speed/Special EVs, big-endian u16 each |
| 0x15-0x16 | 2 | four DV nibbles: attack/defense then speed/special |
| 0x17-0x1A | 4 | move PP; low 6 bits are PP, high 2 bits are PP-Up count |
| 0x1B | 1 | friendship |
| 0x1C | 1 | Pokérus state: low nibble days, high nibble strain |
| 0x1D-0x1E | 2 | caught data, primarily meaningful in Crystal |
| 0x1F | 1 | level |

Caught-data bit packing: bits 14-15 time of day, bits 8-13 met level, bit 7 OT gender, bits 0-6 met location.

Party extension:

| Offset | Size | Meaning |
|---:|---:|---|
| 0x20 | 1 | status condition |
| 0x21 | 1 | unused/padding |
| 0x22-0x23 | 2 | current HP |
| 0x24-0x2F | 12 | max HP/Attack/Defense/Speed/Special Attack/Special Defense, big-endian u16 each |

## 5. Gen 1 international layout

Bank use:

| Bank | File range | Contents |
|---:|---:|---|
| 0 | `0x0000-0x1FFF` | sprite/scratch data and Hall of Fame records |
| 1 | `0x2000-0x3FFF` | main live game state, party, current-box cache |
| 2 | `0x4000-0x5FFF` | banked boxes 1-6 plus checksums |
| 3 | `0x6000-0x7FFF` | banked boxes 7-12 plus checksums |

Important offsets:

| Offset | Size | Meaning |
|---:|---:|---|
| 0x2598 | 11 | player name |
| 0x25A3 | 19 | Pokédex owned flags |
| 0x25B6 | 19 | Pokédex seen flags |
| 0x25C9 | 42 | bag, capacity 20 |
| 0x25F3 | 3 | money, packed BCD |
| 0x25F6 | 11 | rival name |
| 0x2602 | 1 | badge bits |
| 0x2605 | 2 | trainer ID, big-endian |
| 0x271C | 1 | Pikachu friendship (Yellow) |
| 0x27E6 | 102 | PC item storage, capacity 50 |
| 0x284C | 1 | current box in low 7 bits; high bit means boxes initialized |
| 0x2850 | 2 | coins, packed BCD |
| 0x29F3 | 320 | story/event flags |
| 0x2CED | 5 | play time: hours, maxed flag, minutes, seconds, frames |
| 0x2F2C | 404 | party list |
| 0x30C0 | 1122 | active/current box cache |
| 0x3523 | 1 | main checksum |

### Gen 1 checksums

Main checksum:

1. Sum bytes `0x2598..0x3522` inclusive, modulo 256.
2. Bitwise-invert the low byte (`~sum & 0xFF`).
3. Store at `0x3523`.

Equivalent form: initialize a byte to `0xFF` and subtract every byte in the range.

Banked boxes start at `0x4000` and `0x6000`, six boxes per bank, contiguous with no padding. In each bank:

- six boxes occupy `6 * 0x462 = 0x1A4C` bytes;
- all-boxes checksum is immediately after them (`0x5A4C` or `0x7A4C`);
- six individual box checksums follow (`0x5A4D..0x5A52` or `0x7A4D..0x7A52`);
- the checksum algorithm is the same inverted byte sum.

The **active box cache at `0x30C0` is authoritative for the currently selected box**. A normal save writes that cache into the checksummed main block, but does not necessarily copy it back into the banked box area. The banked copy is updated when changing boxes. Therefore a mismatch between active box and the banked copy of the same box is normal, and effective box counting should use the active copy for the current box plus banked data for the other 11 boxes.

Japanese Gen 1 saves differ: shorter strings, different offsets, 8 boxes of 30 rather than 12 boxes of 20, checksum at `0x3594`.

## 6. Gen 2 international layout

High-level bank use, particularly Crystal:

| Bank | File range | Contents |
|---:|---:|---|
| 0 | `0x0000-0x1FFF` | mail, mystery gift, RTC flags, backup save data |
| 1 | `0x2000-0x3FFF` | primary save data, active-box cache, link/Hall of Fame/Crystal data |
| 2 | `0x4000-0x5FFF` | boxes 1-7 |
| 3 | `0x6000-0x7FFF` | boxes 8-14 |

International Gen 2 has 14 boxes of 20. Boxes 1-7 start at file offset `0x4000`; boxes 8-14 start at `0x6000`. Each stride is `0x450`: `0x44E` data bytes plus two padding bytes.

There are no per-box checksums in Gen 2. Instead, the central player/game-data region has a 16-bit checksum and a backup copy.

### Checksums and backup

Calculate a wrapping unsigned 16-bit sum beginning at `0x2009`. Endpoints and checksum positions differ:

| Version | Sum range, inclusive | Primary checksum | Backup/second checksum |
|---|---:|---:|---:|
| Gold/Silver international | `0x2009..0x2D68` | little-endian u16 at `0x2D69` | little-endian u16 at `0x7E6D` |
| Crystal international | `0x2009..0x2B82` | little-endian u16 at `0x2D0D` | little-endian u16 at `0x1F0D` |

There are also marker bytes decimal 99 (`0x63`) and 127 (`0x7F`) around the primary/backup data. They distinguish a partially initialized save from random SRAM contents.

Crystal's backup game-data region is contiguous: primary `0x2009..0x2B82` is mirrored at `0x1209..0x1B82`. Gold/Silver backup data is fragmented across several SRAM locations, but the second checksum copy still validates it.

The active-box mirror is normally synchronized during a save, but it is outside the protected game-data checksum and Pokémon Stadium can desynchronize it. On load, banked box storage is the safer source of truth.

### Important international Gold/Silver offsets

| Offset | Meaning |
|---:|---|
| 0x2000 | options block |
| 0x2008 | first validity marker, expected 99 |
| 0x2009 | trainer ID, big-endian |
| 0x200B | player name |
| 0x2021 | rival name |
| 0x2053 | playtime hours u16 BE, then minutes, seconds |
| 0x23DB | money, 24-bit binary big-endian (not BCD) |
| 0x23E4 | Johto/Kanto badge bytes as little-endian u16 |
| 0x2724 | current box index |
| 0x2727 | fourteen 9-byte box names |
| 0x288A | party list |
| 0x2A4C / 0x2A6C | Pokédex owned/seen, 32 bytes each |
| 0x2D6C | active-box mirror |

### Important international Crystal offsets

| Offset | Meaning |
|---:|---|
| 0x2000 | options block |
| 0x2008 | first validity marker, expected 99 |
| 0x2009 | trainer ID, big-endian |
| 0x200B | player name |
| 0x2021 | rival name |
| 0x2052 | playtime hours u16 BE, then minutes, seconds |
| 0x23DC | money, 24-bit binary big-endian |
| 0x23E5 | Johto/Kanto badge bytes as little-endian u16 |
| 0x2700 | current box index |
| 0x2703 | fourteen 9-byte box names |
| 0x2865 | party list |
| 0x2A27 / 0x2A47 | Pokédex owned/seen, 32 bytes each |
| 0x2D10 | active-box mirror |
| 0x3E3D | player gender (Crystal only; outside the main checksum) |

Inventory offsets shift slightly between Gold/Silver and Crystal; see `reference/SAV2Offsets.cs` and the constants embedded in `analyze_saves.py`.

Japanese and Korean Gen 2 layouts differ substantially. Japanese games use shorter strings and 9 boxes of 30; Korean Gold/Silver have their own offsets and checksum handling.

## 7. Practical parser rules

1. Require at least `0x8000` bytes; preserve but do not interpret trailing RTC bytes unless needed.
2. Detect by validating checksums, not filename alone:
   - valid Gen 1 checksum => Gen 1;
   - valid Crystal pair => Crystal;
   - valid Gold/Silver pair => Gold/Silver.
3. Decode strings only up to the first `0x50`/`0x00`; retain trailing bytes when round-tripping.
4. Never infer occupancy from nonzero Pokémon record bytes. Use the list count and marker header; old record bodies and names often remain after deletion.
5. For Gen 1, convert species IDs through the internal-order table.
6. For Gen 1 effective storage, use the active-box cache for the current box and banked storage for inactive boxes.
7. For Gen 2 effective storage, use banked boxes as authoritative; treat the active-box mirror as a convenience copy.
8. When editing, recalculate every affected checksum. Gen 2's checksum must be written to both positions. Gen 1 box edits require the individual box checksum and the all-boxes checksum for that bank; edits to the active current box/main state require the main checksum.
9. Preserve unrelated bytes byte-for-byte. These formats contain padding, trash bytes, emulator state, and sometimes orphaned Pokémon data that are easy to destroy accidentally.

## 8. What the downloaded samples contain

Run:

```sh
python analyze_saves.py
```

The script validates checksums and writes `analysis_report.json`. `manifest.json` records source URLs and SHA-256 hashes for the six downloaded saves.
