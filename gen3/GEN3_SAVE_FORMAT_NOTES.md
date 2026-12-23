# Gen 3 save format notes (Ruby/Sapphire/Emerald/FireRed/LeafGreen)

Verified against the pret decompilations (`pokeemerald`, `pokeruby`,
`pokefirered` — see `reference/`) and validated against real saves:
**1,297/1,297 boxed Pokémon decode with valid species and moves across five
international saves** (zero exceptions).

Parser: `analyze_gen3.py` — run with no arguments to parse everything in
`saves/`.

## Container layout

- 128 KiB total: 32 flash sectors × 4 KiB.
- Sector = 3968 bytes data + 128 byte footer.  Footer fields (little-endian):
  - `u16 id` @ `0xFF4` — logical sector id
  - `u16 checksum` @ `0xFF6`
  - `u32 signature` @ `0xFF8` — must be `0x08012025`
  - `u32 counter` @ `0xFFC` — increments every save
- Sectors 0–13 = save slot A, 14–27 = slot B.  The slot with the **higher
  counter** is current; the other is the previous save (crash recovery).
- Sectors rotate within a slot (wear leveling); the footer `id` — not the
  physical position — identifies the logical content.
- Sectors 28–29 = Hall of Fame, 30 = Trainer Hill, 31 = Recorded Battle.

## Checksum

Sum the little-endian u32 words of the sector's data chunk, fold to 16 bits
(`(sum >> 16) + (sum & 0xFFFF)`).  The chunk length depends on the game
version's struct sizes, and zero padding makes shorter prefixes match too —
which makes the smallest matching size a useful version fingerprint but an
unreliable validator.  `SaveBlock2` sizes: **Emerald 3884 (0xF2C), FRLG 3876
(0xF24), RS ~1396 (0x574)**.

## Block reassembly

By logical sector id: sector 0 → `SaveBlock2`, sectors 1–4 → `SaveBlock1`
(concatenated), sectors 5–13 → Pokémon storage.

## Version detection (the reliable method)

The checksum fingerprint is ambiguous in edge cases; the robust probe is the
money/coins encryption: both are XORed with `SaveBlock2.encryptionKey`,
which lives at **0xAC in Emerald** and **0xF20 in FRLG**; **RS does not
encrypt them at all**.  Only the correct hypothesis decodes both money
(≤ 999999) and coins (≤ 9999) into range.  Japanese saves use shorter name
fields, shrinking every struct — they are detected as unsupported rather
than misparsed (international-only parser, matching the Gen 1/2 tooling).

## Money and coins

`stored ^ encryptionKey` (both money u32 and coins u16 — coins uses the low
16 bits of the key).  Plaintext in RS.

## Pokémon storage

- 14 boxes × 30 slots, contiguous 80-byte `BoxPokemon` structs starting at
  storage+4.  Box names: 9 bytes each at `0x8344`, wallpapers after.
- `BoxPokemon` (80 bytes): personality u32, otId u32, nickname[10],
  language, flags (bad egg/has species/is egg), otName[7], markings,
  checksum u16, then 48 encrypted bytes = four 12-byte substructs.
- **Encryption**: XOR each of the twelve u32 words of the 48-byte region
  with `personality ^ otId`.
- **Checksum**: sum of the 24 u16 words of the *decrypted* region, truncated
  to u16 — computed before encryption.  Permutation-independent.
- **Substruct permutation**: `personality % 24` selects one of 24 orders.
  The decompilation's `SUBSTRUCT_CASE(n, v1, v2, v3, v4)` means **substruct
  TYPE t is stored at POSITION vt** — read the macro body, not the argument
  order; getting this backwards corrupts the 14/24 permutations that aren't
  involutions while leaving the other 10 looking fine (a trap — checksums
  still pass either way).
- Substruct 0: species, held item, experience, pp bonuses, friendship.
  Substruct 1: moves[4] u16 + pp[4].  Substruct 2: EVs (×6) + contest stats.
  Substruct 3: pokérus, met location/level/game/ball, IVs (packed 5 bits
  each in a u32), egg bit, ability bit.
- Party Pokémon are the same 80 bytes plus 20 appended: status u32, level,
  hp current/max, the five battle stats — all unencrypted.

## SaveBlock1 key offsets (international)

| Field | Emerald | Ruby/Sapphire | FRLG |
|---|---|---|---|
| party count / party | 0x234 / 0x238 | same | 0x034 / 0x038 |
| money / coins | 0x490 / 0x494 | same | 0x290 / 0x294 |
| PC items | 0x498 | same | 0x298 |
| bag items/keyitems/balls/tmhm/berries | 0x560/0x5D8/0x650/0x690/0x790 | 0x560/0x5D0/0x600/0x640/0x740 | 0x310/0x3B8/0x430/0x464/0x54C |
| flags / vars | 0x1270 / 0x139C | 0x1220 / 0x1340 | 0xEE0 / 0x1000 |

SaveBlock2: playerName @0, gender @8, trainer id @0xA (public id low u16,
secret id @0xC), playtime hours u16 @0xE + min/sec/frames, Pokédex owned
@0x28 / seen @0x5C (52 bytes each), encryptionKey as above.

## Text encoding

Different from Gen 1/2: `A-Z` = `0xBB–0xD4`, `a-z` = `0xD5–0xEE`,
digits = `0xA1–0xAA`, space = `0x00`, terminator `0xFF`.  Full table in
pokeemerald `charmap.txt`.

## Species indexing

National order 1–251 matches Gen 2, then **25 unused slots (252–276)**, then
Hoenn species at 277–411 (Treecko 277 … Deoxys 410, Chimecho 411).  The
species field is the index number, not the National Dex number.
`species_names_gen3.json` maps index → name with empty strings in the gap.

## Item quantity encryption (found during builder work)

Bag item quantities (all five pockets: items, key items, pokeballs, TM/HM,
berries) are XOR-encrypted with the same encryption key used for money —
`quantity ^ (key & 0xFFFF)` — in Emerald and FireRed/LeafGreen.  **PC item
quantities are NOT encrypted**, and Ruby/Sapphire encrypts nothing.  Confirmed
against `pokeemerald/src/item.c` (`GetBagItemQuantity` applies the key,
`GetPCItemQuantity` does not) and validated against real saves: raw bag
quantities decode as garbage (~29000+) while decrypted values are sane.
