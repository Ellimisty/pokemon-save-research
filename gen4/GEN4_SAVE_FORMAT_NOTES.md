# Gen 4 (Platinum) Save Format Notes

Validated against a real retail Platinum save. References: pokeplatinum
decompilation (src/savedata.c, include/savedata/) cross-checked with
PKHeX SAV4/SAV4Pt/PK4/PokeCrypto.

## Flash structure

- 512 KiB file = two 0x40000 partitions. Each partition holds a **general
  block** (everything except boxes; Platinum size 0xCF2C) immediately followed
  by a **storage block** (boxes; size 0x121E4).
- Each block copy ends with a 0x14-byte footer:
  `[u32 ?][u32 save_counter][u32 block_size][u32 magic][u16 0][u16 crc]`
  - magic = 0x20060623 (international)
  - crc = CRC16-CCITT (poly 0x1021, init 0xFFFF) over block MINUS footer
  - active copy = larger save_counter; builder writes both copies identical
    with counter bumped by 1 (the game then accepts either).
- Extra regions (Hall of Fame at 0x20000 within partition, battle videos)
  have their own checksums — untouched by the builder.

## Key offsets within the general block (Platinum)

| field | offset | notes |
|---|---|---|
| trainer id32 | 0x68 | then name at 0x6C (8 u16 glyphs) |
| money | 0x7C | u32, NOT encrypted (unlike gen3) |
| gender/lang/badges | 0x80/0x81/0x82 | badgeMask is a bit per badge |
| playtime | 0x8A | u16 hours LE, u8 minutes, u8 seconds |
| party count | 0x9C | u32; party structs start AT 0xA0 (no prefix gap) |
| event vars | 0xDAC | 288 u16 (VARS) |
| event flags | 0xFEC | 2912 bits (364 bytes) |
| pokedex | 0x1328 | |

Boxes: storage block +4, 18 boxes x 30 mons x 136 bytes contiguous.

## Pokemon structure (PK4)

- 136 bytes boxed / 236 party. personality u32 @0, checksum u16 @6.
- **Encryption**: body (bytes 8-136) XORed as u16s with an LCG stream
  (seed advances `s = 0x41C64E6D*s + 0x6073`, xor = s>>16) keyed by the
  **checksum** (not the gen3 otid^personality key!). Party tail (136-236)
  separately keyed by personality.
- **Substructure shuffle**: 4x32-byte blocks permuted; index =
  `(personality >> 13) & 31` into a 24-permutation table (rows 24-31
  duplicate 0-7 to avoid a mod). NOTE: this is a different index than
  gen3's `personality % 24` — same table concept, different derivation.
- **Checksum**: plain u16 sum of the 64 u16s in the decrypted body.
- Shuffle semantics validated by exact bit-level decryption+re-encryption
  roundtrip against a real save (the inversion trap from gen3 was avoided
  by replicating PKHeX's swap algorithm exactly).

## Traps validated this session

1. **Text is u16 font-glyph indices, NOT ASCII/Unicode**: 'A' = 0x12B,
   'a' = 0x146, digits at 0x121. Terminator 0xFFFF. Full table extracted
   to gen4_charset.json (491 entries).
2. **Trainer name is 7 chars + terminator in an 8-u16 field**; padding
   after terminator contains garbage in real saves.
3. **Party count is a u32 at party_offset - 4**; there is no species-list
   or count prefix inside the party region itself.
4. **Stats recalculate on level-up/deposit only** — real saves can carry
   stale stats one or two points below formula values (same direction-only
   signature as gen2's box trick: calc >= actual, never reverse).
5. Stat formula unchanged since gen3 (incl. nature = pv % 25, x11/10 or
   x9/10 applied as integer multiply-divide after the +5).
6. Growth rates add piecewise erratic/fluctuating formulas (implemented in
   the builder).
