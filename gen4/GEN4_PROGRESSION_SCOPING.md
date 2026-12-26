# Gen 4 Progression Counting — Scoping

Target: count canonical progression states reachable in Pokemon Platinum
(pokeplatinum is the only mature Gen 4 decomp; D/P and HGSS are incomplete
WIPs — see "Version scope" below). Methodology transfers from Gen 1/2/3.

## Measured architecture (pokeplatinum, surveyed 2026-12-26)

### The script corpus — best extraction substrate yet

- **481 `scripts.s` files** across 597 map directories in `res/field/maps/` —
  clean modern assembler source with human-readable command names
  (`SetFlag`, `ClearFlag`, `SetVar`, `GoToIfSet`, `StartLegendaryBattle`).
  No bytecode archaeology, no macro ambiguity — better than Gen 3.
- Each map has structured JSON sidecars: `events.json` (object events with
  `hidden_flag` visibility bits, trainer types, script bindings; warp/coord/bg
  events) and `header.json`. Machine-readable trigger/visibility data like
  Gen 3's map.json.
- Measured write surface: 1,079 SetFlag/ClearFlag sites, 1,614 SetVar sites.
- Scripts declare their entry points in a `ScriptEntry` table (OnTransition /
  OnLoad / object scripts) — the frame-table analog is explicit.

### The state surface — roughly double Gen 3

From `generated/vars_flags.txt` (4,420 lines, self-documenting taxonomy):

| class | scale | notes |
|---|---|---|
| total flag constants | 4,097 | incl. unused padding |
| **trainer defeated flags** | **~929** | lines 1365–2294 — the floor driver |
| hidden item flags | ~285 | lines 733–1018 — pickup bits, floor material |
| **daily-reset flags** | **~190** | lines 2729–2922 — **new phenomenon** |
| villa furniture | ~26 | purchasable decoration bits |
| system/first-arrival | ~240 | fly-point-style unlocks |
| vars total | 304 | incl. 32 map-local temp + gfx + script-local |
| persistent vars | ~200ish | in VARS_START..VARS_END minus temp classes |

### New structural phenomena Gen 1–3 didn't have

1. **Daily-reset flags** (~190 bits) reset every midnight. Counting question:
   at any save instant any subset achievable-in-one-day is representable, so
   they plausibly contribute fully — but some are mutually exclusive within a
   single day (one lottery draw, one swarm). Needs a day-capable-independence
   analysis; conservative treatment: include in ceiling, partial credit in floor.
2. **Map-local temp flags/vars** (32 each per map) — explicitly transient,
   excluded like Gen 3's temp vars but must be classified carefully since they
   share the FLAG_/VAR_ namespace.
3. **`FLAG_MAP_LOCAL_REMOVE_OBJECT`-style idioms** — scripts use temp flags for
   intra-scene bookkeeping (see AcuityCavern). Not persistent; noise to filter.
4. **Engine-level additions**: underground, Wi-Fi plaza, GTS, battle frontier
   save blocks, Poketch apps, ribbons/seals — some persistent-state surface
   lives outside the flag/var system entirely (struct fields). Scope decision
   needed: count flag/var-scripted progression only (comparable to Gens 1–3),
   or include struct-level customizations (villa furniture already flags —
   good).

### The save format (for the parser/builder track)

From the decomp (`src/savedata.c`, `include/savedata/`): flash-backed,
sectorized with **two interleaved block families** (normal + boxes), primary
and backup regions, page table + CRC per sector, save counter — the Gen 3
rotation design scaled up. PKHeX covers Gen 4 maturely (offsets, checksums,
encryption). Pokemon structs grow again (~136 boxed/236 party) with Gen-3-style
encryption plus additional layers. All deterministic; no new science.

## Counting model prediction

Same framework, bigger numbers:

- **Floor**: ~929 trainer bits + ~285 hidden items + misc optional → the floor
  likely *exceeds* Emerald's 10^278 even before daily flags. Trainer bits alone
  at ~900 independent optionals is 10^271; plus hidden items → **10^350+
  territory**.
- **Ceiling**: thousands of persistent bits + ~200 persistent vars — likely
  **10^700–10^900** raw. The floor/ceiling gap will be wider than ever, but
  the floor alone settles the character of the answer.
- Var state machines return (Gen 3 style) — the analysis pipeline transfers.

## Version scope

- **Platinum: full treatment** — pokeplatinum builds byte-matching ROMs,
  scripts fully extracted to text.
- **D/P**: pokediamond is a stalled WIP; script coverage would have holes
  exactly where completeness validation needs them. Defer.
- **HGSS**: pokeheartgold likewise incomplete; additionally HGSS progression
  differs structurally (walking Pokemon, two regions). Defer, revisit if the
  decomp matures.

## Risks

1. **Scale of validation** — 481 script files is 8x Emerald's effective corpus;
   extraction must be right the first time (completeness measurement built in).
2. **Decomp maturity gaps** — pokeplatinum is WIP; some systems (Wi-Fi) are
   partially documented. Mitigation: those systems are out of progression scope
   anyway.
3. **Real saves for validation** — scarcer than GBA-era; need 2-3 Platinum
   saves (they exist in the wild; also can generate via emulator playthrough
   or PKHeX synthesis for roundtrip validation).
4. **C escape analysis** — Gen 4 scripts call native specials too (`StartLegendaryBattle`
   is script-visible but much logic is overlay C). The Gen 3 measurement
   methodology (index C writes, measure persistent-state impact) transfers.

## Plan

- Phase 0 (save track): real saves; parser validated against them; builder.
- Phase 1: extraction — flags/vars read/write corpus + events.json triggers.
- Phase 2: var state machines (Gen 3 pipeline, adapted naming).
- Phase 3: derivation/quiescence — OnLoad/OnTransition analysis (explicit in
  ScriptEntry tables — cleaner than either predecessor).
- Phase 4: daily-flag treatment decision + composite floor/ceiling.
- Phase 5: validation against real saves; report.
