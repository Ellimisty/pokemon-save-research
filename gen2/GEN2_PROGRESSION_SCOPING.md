# Gen 2 Progression Counting — Scoping

Target: count canonical progression states reachable in Pokemon Crystal
(Gold/Silver as a port). Methodology transfers from Gen 1 (script bytes +
event flags) and Gen 3 (macro-assembler script extraction, var state machines).

## Architecture (measured against pokecrystal)

Gen 2 is a structural hybrid:

1. **~800 event flags** (`NUM_EVENTS`, `wEventFlags` inside the saved
   `wPlayerData` region) — persistent bits, written by `setevent`/`clearevent`
   script macros (722 write sites across 643 map files, 669 `checkevent` read
   sites). Includes 483 `EVENT_BEAT_*` trainer flags.
2. **~75 per-map scene ID bytes** (`wPokecenter2FSceneID` … contiguous in
   `wPlayerData` — **persistent**, saved wholesale with the player data).
   Each is a small multi-valued state machine: the map's `def_scene_scripts`
   table declares `(script, SCENE_CONST)` entries where table position = scene
   value; scripts advance scenes via `setscene` (102 write sites) and branch
   on `checkscene`. **This is the Gen 1 script-byte mechanism in cleaner
   clothing** — same quiescence question applies (do all written values rest?).
3. **No script vars at all** — Gen 2 lacks Gen 3's 16-bit var layer. Multi-valued
   state lives exclusively in scene IDs. Simpler than Gen 3 in this dimension.

## Key engine facts

- **Trainer flags are engine-set, not script-set**: `OBJECTTYPE_TRAINER` object
  events bind `trainer GROUP, ID, EVENT_BEAT_X` statically in object data;
  winning the battle sets the flag. Fully extractable without script analysis —
  actually *cleaner* than Gen 3.
- **Object visibility flags are engine-read**: `object_event` entries carry
  their visibility event flag directly (-1 = always visible). The engine reads
  it when loading the map — the Gen 3 "no recompute needed" conclusion transfers,
  so `EVENT_HIDE_*`-analog flags are mostly independent persistent state.
- **Time-of-day visibility**: object events have hour limits (h1/h2) — objects
  can appear only morning/day/night. Gen-2-specific mechanic; affects
  accessibility gating (some trainers/items time-locked) but is NOT persistent
  state. Matters for reachability constraints, not for the bit count.
- **Scripts are macro-assembler source** compiled to bytecode — the Gen 3
  extraction pipeline (parse the source, not the bytecode) transfers directly.
  Same RGBDS macro format family.
- **RTC**: day-of-week events (Bug-Catching Contest, Week Siblings, Lapras),
  daily resets (swarms, lottery). These gate content availability but write to
  the same event-flag/scene state — no new state dimensions.

## Counting model (carried from Gen 1/Gen 3)

state = event-flag bit vector × scene-ID value vector, modulo:
- reachability (only states the engine can actually produce)
- mutex (choices: starters, Eevee evolutions-as-gifts are single, etc.)
- quiescence/resting (scene values that never rest in saves don't count)
- derivation (flags rewritten as functions of other state don't count)

## Scale estimate

- 800 event flags ≈ raw 2^800 — but the same decomposition as before applies:
  trainer flags (~483!) dominate the independent floor exactly as in Gen 1/3.
  Wait — need to verify how many are beatable optional trainers vs story-gated.
- 75 scene IDs × ~2-6 values each: raw product perhaps 10^30-10^40 — but the
  Gen 1 lesson says most scenes are on the mandatory spine or tightly coupled.

## Feasibility advantages over Gen 3

1. No C escape-hatch problem: Gen 2 `special`-equivalent commands are fewer and
   the engine writes are more uniform (trainer flags, object visibility).
2. Scene IDs are byte-exact state machines with explicit tables — cleaner than
   Gen 3 vars (no arithmetic, no copyvar chains).
3. Two real saves in hand for validation (beaten Crystal, mid-game Silver) —
   can measure resting scene values directly.

## Plan

- Phase 1: extraction — event flag writes/reads, scene transitions, trainer
  bindings, object visibility flags, trigger conditions. Validate coverage.
- Phase 2: scene state machines — per-map scene value sets, monotonicity,
  resting analysis (the Gen 1 quiescence question returns!).
- Phase 3: derivation analysis — recompute-derived flags at load time.
- Phase 4: constraints + composite bounds (floor/ceiling like Gen 1/3).
- Phase 5: validation against the two real saves; GS vs Crystal differences.

---

# Results (phases 1-4 complete)

## Phase 1 extraction — validated complete

`gen2_extract.py` -> `gen2_scripts_db.json`: 388 map files, 7,065 script labels,
522 script-written flags, 333 trainer bindings, 400 object visibility flags,
162 scene table entries across 76 maps.

Completeness measured: the 767 never-script-touched flags decompose into
engine-written trainer flags (377 EVENT_BEAT_*), engine-written item-ball
pickup flags, decorations (45, dynamic C writes), and an 84-flag dead residue —
the same four categories as Gen 1/Gen 3, no unexplained gaps.

## Phase 2 scene machines — validated complete

`gen2_scenes.py` -> `gen2_scene_analysis.json`. **Zero trigger inconsistencies**:
every coord-event trigger value corpus-wide is written somewhere, once
cross-map arming is accounted for. Key structural findings:

- **Cross-map arming is idiomatic**: scenes are routinely armed by OTHER maps'
  scripts via `setmapscene` (Mr. Pokemon's house arms the Cherrygrove rival
  encounter; the Dragon Shrine arms Clair's TM scene in DragonsDenB1F).
  44 of 76 scene maps receive multi-value writes.
- **Scenes reset to NOOP after use**: the resting state is almost always
  value 0 (`setscene SCENE_X_NOOP` at the end of every scene script).
  Intermediate values are transient by design — they appear in saves only
  when the player saves mid-sequence (possible almost anywhere, so they
  do count as canonically reachable, but they are fleeting states, not
  progression milestones).
- Table size distribution: 55 of 76 maps have exactly 2 entries (NOOP + one
  scene); raw product over all 76 maps is only 10^22.7 — a minor factor
  next to the flag bits.

## Phase 3 derivation — transfers from Gen 3

Object visibility flags are engine-read directly from `object_event` data at
map load (the same architecture as Gen 3's map.json) — no recompute-derived
flag class. Trainer flags are engine-written on victory. No derivation
correction applies beyond the decoration dynamics (excluded).

## Phase 4 composite bounds (Crystal)

| measure | value |
|---|---|
| event flag constants | 1,332 |
| trainer flags (EVENT_BEAT_*) | 483 (328 bound to real trainers) |
| script-written flags | 522 |
| object visibility flags | 400 (176 item-ball pickups) |
| decorations (dynamic, excluded) | 45 |
| dead residue | 84 |
| **independence floor** | **504 bits = 10^151.7** |
| **ceiling** | **1,187 bits + scenes = 10^380.0** |

The floor is the same construction as Gen 1/3: optional trainers (nearly all
328 bound trainers are walk-in-sightline optionals) fightable in any subset,
plus item-ball pickups in any subset. The ceiling treats every persistent
non-dead bit as independent.

## Cross-generation picture

| | floor | ceiling |
|---|---|---|
| Gen 1 | ~10^178 total est. | 10^220 coarse |
| **Gen 2 Crystal** | **10^151.7** | **10^380** |
| Gen 3 Emerald | 10^278.2 | 10^371.2 |
| Gen 3 FRLG | 10^280.9 | 10^378.2 |
| Gen 3 RS | 10^238.1 | 10^390.4 |

Gen 2's ceiling exceeds Emerald's despite being smaller — it never consolidated
story state into multi-value vars the way Gen 3 did, so its 1,332-flag surface
stays bit-parallel. Its floor is lowest of the series: fewer optional trainers
(328 vs Emerald's ~900) and no hidden-item-bit density. Same series-wide
structural result: the count is astronomical either way, dominated by
near-provably-independent optional content.
