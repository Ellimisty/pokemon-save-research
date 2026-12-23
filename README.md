# pokemon-save-research

Tools and analysis for Pokémon Generation 1 (Red/Blue/Yellow) save files:
parsing, manufacturing custom saves with correct checksums, story-milestone
presets, and a static-analysis research project counting how many progression
states are actually reachable in these games.

No third-party dependencies — everything is pure Python 3.10+ stdlib.

## Contents

| File | Purpose |
|---|---|
| `analyze_saves.py` | Parser/inspector for Gen 1 and Gen 2 (international) 32 KiB `.sav` images |
| `gen1_save_builder.py` | Manufacture Gen 1 saves from a JSON spec (template mutation + checksum rebuild) |
| `gen1_story.py` | Story-milestone presets (`new_game` … `champion`) for coherent progression states |
| `SAVE_FORMAT_NOTES.md` | Documented save layout: offsets, checksums, structures |
| `GEN1_PROGRESSION_COUNTING.md` | The progression-state counting research write-up |
| `tools/` | Static extraction/counting pipeline (requires the pret disassemblies) |
| `templates/` | Valid Red/Blue/Yellow saves used as mutation bases (provenance in `manifest.json`) |
| `examples/` | Ready-to-run builder specs |

## Quick start

Parse an existing save:

```sh
python analyze_saves.py
```

Manufacture a custom save:

```sh
python gen1_save_builder.py examples/story_post_surge.json my_save.sav
```

produces a coherent three-badge Red playthrough save: correct landmark event
bits, badges, fly-visited towns, key items, empty boxes, auto-populated
Pokédex, and all 15 checksums valid.  See the docstring at the top of
`gen1_save_builder.py` for the full spec format, and `examples/` for
templates — you can control party/boxed Pokémon (with exact Gen 1 stat
computation), items, money, position, and arbitrary progression bits.

## Gen 3 (Game Boy Advance)

`gen3/` contains a validated parser **and save builder** for
Ruby/Sapphire/Emerald/FireRed/LeafGreen 128 KiB saves — sector/slot layer,
version detection, money/item-quantity decryption, and full Pokémon
encryption+decryption (substruct permutation + XOR + checksum), verified
against real saves with **1,297/1,297 boxed Pokémon decoding validly**
across all five international versions, and the stat formula validated
against real save data (137/138 exact, the one miss being a hacked mon's
stale stats).  See `gen3/GEN3_SAVE_FORMAT_NOTES.md` for the format write-up —
including the substruct-permutation trap (the decompilation's table is
type-to-position, not position-to-type) that silently corrupts 58% of
Pokémon if read backwards while checksums still pass.

```sh
python gen3/analyze_gen3.py saves/emerald.sav
python gen3/gen3_save_builder.py gen3/test_spec_em.json out.sav
```

The builder (`gen3_save_builder.py`) manufactures saves from a JSON spec
using template mutation, like the Gen 1 tool: trainer, party/boxed Pokémon
(nature-aware personality generation, exact Gen 3 stats, encryption),
bag/PC items (quantities XOR-encrypted where the game requires it),
Pokédex (national numbering), position, and arbitrary event flags/vars.
The write path zeroes sector padding so the full-data-area checksum equals
the game's chunk-size checksum regardless of version-specific struct sizes,
re-signs every sector, and bumps the slot counter so the game prefers the
manufactured slot.  Output is verified by re-parsing with the independent
read path.

## The progression-counting research

How many of the astronomically many 32 KiB byte patterns are actually
reachable through legitimate gameplay?  `tools/` contains a static-analysis
pipeline over the pret disassemblies
([pokered](https://github.com/pret/pokered),
[pokeyellow](https://github.com/pret/pokeyellow)) that:

- extracts every write to the 97/99 per-map script-state bytes and the
  2,560 event flag bits, including dynamic flag arithmetic, memory-copy
  chains, and the separate hidden-item/coin flag arrays;
- classifies which script-byte values can ever appear in a save (quiescent
  vs. transient scene states);
- counts valid flag assignments exactly with a BDD under proven ordering and
  mutual-exclusion constraints;
- models bit↔byte coupling (mandatory progression bits required at certain
  script states).

Headline result: canonical glitchless progression states number on the order
of **10^178** (Red/Blue) / **10^184** (Yellow) — dominated by genuinely
independent optional state, so the true count really is astronomical.  Full
write-up in `GEN1_PROGRESSION_COUNTING.md`.

Running the extractor requires local clones of the pret disassemblies:

```sh
python tools/gen1_progression.py --pokered /path/to/pokered \
    --pokeyellow /path/to/pokeyellow --out out --print
python tests/gen1_progression_test.py
```

(The save builder and story presets do *not* need the disassemblies — they
ship pre-extracted data caches.)
