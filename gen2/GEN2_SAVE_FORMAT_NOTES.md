# Gen 2 (Gold/Silver/Crystal) Save Format Notes

Validated against real saves (beaten Crystal, mid-game Silver). Authoritative
references: pokecrystal disassembly (`ram/sram.asm`, `constants/sram_constants.asm`)
cross-checked with PKHeX `SAV2Offsets.cs`.

## File layout

- 32 KiB SRAM (`0x8000` bytes), battery-backed.
- International GS and Crystal differ in struct offsets (Crystal inserted the
  player-gender byte and shifted things); Japanese and Korean layouts differ
  further (untested). Version detection: compute the checksum under both
  layouts; exactly one validates.

## Checksum

- Simple u16 sum of all bytes from `trainer` (0x2009) through the version's
  `checksum_end` (Crystal 0x2B82, GS 0x2D68), stored little-endian at
  `checksum_pos` (Crystal 0x2D0D + mirror 0x1F0D; GS 0x2D69 + 0x7E6D).
  Either copy validating is sufficient evidence.

## Key structures (international)

| field | Crystal | GS | notes |
|---|---|---|---|
| trainer id+name | 0x2009 | 0x2009 | id be16 then name (PLAYER_NAME_LENGTH=8) |
| playtime | 0x2052 | 0x2053 | hours big-endian u16 AT the offset, then minutes, seconds, frames; cap byte precedes |
| money | 0x23DC | 0x23DB | 3 bytes big-endian |
| johto badges | 0x23E5 | 0x23E4 | +kanto in next byte |
| party | 0x2865 | 0x288A | count + species list + 6×48 structs + 6×11 OTs + 6×11 nicks |
| dex caught/seen | 0x2A27/0x2A47 | 0x2A4C/0x2A6C | 32 bytes each, bit per national number |
| event flags | 0x2600 | 0x261F | box_index − 0x100 |
| boxes 1–7 | 0x4000+ | same | stride BOX_LENGTH = 0x450 = 1104 |
| boxes 8–14 | 0x6000+ | same | |
| gender (Crystal) | 0x3E3D | — | 0=male 1=female |

## Traps and validation findings

1. **NAME_LENGTH = 11 in Gen 2** (not 8!). OT names in party/boxes stride by 11.
   PLAYER_NAME_LENGTH is 8 for the trainer name specifically. MON_NAME_LENGTH = 11.
2. **Gen 2 charmap differs from Gen 1**: lowercase letters at 0xA0–0xB9,
   uppercase 0x80–0x99, digits 0xF6–0xFF, terminator 0x50, space 0x7F.
   Don't reuse Gen 1 tables.
3. **BOX_LENGTH = 0x450 (1104)**, not the packed size 1102 — 2 bytes padding.
   `1 + (MONS_PER_BOX+1) + (BOXMON_STRUCT + NAME_LENGTH + MON_NAME_LENGTH) * 20 + 2`.
4. **Playtime hours are big-endian directly at the TimePlayed offset** — the
   cap byte precedes it. Validated: silver midgame 15:37, crystal completionist 223:06.
5. **Box trick staleness**: Gen 2 stats recalculate only on level-up or PC
   deposit/withdrawal. Party mons that gained stat exp since last recalc have
   *stale* stats — validation must tolerate calc >= actual, never calc < actual.
   Crystal party showed exactly this signature (calc 1 higher on scattered stats).
6. **Stat formula = Gen 1 exactly**, including the engine quirk:
   `term = min(255, ceil(sqrt(stat_exp))) >> 2` (the >>2 of the capped byte means
   max stat exp contributes 63 not 64). `core = (base+dv)*2 + term`,
   `stat = floor(core*level/100) + 5`, HP adds `level + 10` total.
7. **SpAtk/SpDef share one DV nibble and one stat-exp slot** (the 5th), but use
   their own base stats. The engine backs the stat-exp pointer up by 2 bytes
   when computing SpDef (`dec hl; dec hl` at `.not_spdef` in move_mon.asm).
8. **DV packing**: byte0 high nibble = attack, byte0 low = defense,
   byte1 high = speed, byte1 low = special. HP DV derived from low bits:
   atk<<3|def<<2|spd<<1|spc. Standard byte order (verified empirically —
   swapped order gives 0/12 exact).
9. **Pokémon structs**: box 32 bytes (species, item, 4 moves, id be16, exp 3-byte
   big-endian, 5×be16 stat exp [hp/atk/def/spd/spc], dvs be16, 4 pp, happiness,
   pokerus, caught data [time<<6|level in byte, location], level);
   party adds 16 bytes (status, hp/maxhp/atk/def/spd/sat/sdf all big-endian).
10. Species index = national dex number directly (no Gen 1 internal reordering).
