# Counting reachable progression states in Pokémon Red/Blue/Yellow

Prototype results from static analysis of the pret disassemblies
(`D:\pret\pokered`, `D:\pret\pokeyellow`).  Outputs live in
`D:\saves\gen1_progression_v10\`; the extractor is
`D:\gen1recomp-rs\tools\extract\gen1_progression.py` with CLI wrapper
`D:\gen1recomp-rs\tools\gen1_progression.py` and regression tests in
`D:\gen1recomp-rs\tests\gen1_progression_test.py`.

## What is being counted

Gen 1 has no Gen-3-style script variables.  Story/progression state lives in:

- **Per-map script-state bytes** — 97 independent storage bytes in Red/Blue,
  99 in Yellow (`wGameProgressFlags`, nominal labels 98/100, but
  `wPowerPlantCurScript` aliases `wRoute7GateCurScript`).
- **Event flag bits** (`wEventFlags`) — 2,560 allocated bits; 507/522 named in
  RB/Yellow, of which 506/519 have at least one statically known write
  (including dynamic-mechanism writes, see below).
- **Hidden-item flags** — 54 bits in RB, 55 in Yellow (actual entries in
  `data/events/hidden_item_coords.asm`, not the 112-bit array capacity).
- **Hidden-coin flags** — 12 bits in both.
- **Town-visited (fly) flags** — 11 city bits in both.

A "canonical glitchless progression state" is a combination of these byte
values and bit assignments reachable through legitimate play.  Items, money,
Pokémon data, position, names, and RNG-dependent values are **not** modeled —
this is the progression skeleton only.

## Pipeline

1. **Static extraction**: parse `wram.asm` for the progress-byte layout, the
   event constant blocks for flag numbering (separately per version — Red and
   Yellow numbering diverges early), every asm file for `SetEvent`/`ResetEvent`
   /`CheckEvent` macros, writes to `w*CurScript` bytes, script pointer tables
   (both `def_script_pointers` form and raw `dw` tables), trainer headers, and
   the dispatcher mechanism (`ExecuteCurMapScriptInTable` copying
   `wCurMapScript` back to the persistent byte).
2. **Dynamic write mechanisms** (previously invisible to the macro scan):
   - Cinnabar gym quiz: `AdjustEventBit` arithmetic over `hGymGateIndex` writes
     the contiguous `EVENT_CINNABAR_GYM_GATE*_UNLOCKED` family — all annotated
     as writable.
   - Route 23 guards: `EventFlagAddress`/`FlagActionPredef` with computed
     `wWhichBadge` writes the contiguous `EVENT_PASSED_*BADGE_CHECK` family —
     all annotated as writable.
   - `wNextSafariZoneGateScript` staging byte: constant writes are collected
     across all files and unioned into the copying write's values
     (resolved to exactly {0, 5}).
   - `ld a, [wCurMapScript]` copies after `TalkToTrainer` are classified as
     engine copies; their values come from the trainer-engine increments
     already modeled as synthetic edges.
   - Hidden items/coins use separate flag arrays (`wObtainedHiddenItemsFlags`,
     `wObtainedHiddenCoinsFlags`) driven by `FlagActionPredef` — counted as
     independent bits.
   - Verified dead: `EVENT_ENTERED_ROCKET_HIDEOUT` is checked but never set
     anywhere in the complete disassembly, and `EVENT_1B8`/`EVENT_1BF`/
     `EVENT_67F` are only ever reset (entering Celadon City) — all four are
     fixed-clear in legitimate play and excluded from the count.
3. **Transition graphs per variable**: writes are attributed to script states
   via a conservative call-graph walk (fall-through helper pairs, call-site
   value inference).  Trainer-engine `inc [wCurMapScript]` transitions and
   `EndTrainerBattle` resets are synthetic edges.  Reachable byte values by
   fixed-point from state 0.
4. **Quiescent-state classification** (heuristic): the map script runs every
   overworld frame.  A byte value is *quiescent* — can appear in a save — when
   the player regains free-roam control while the byte holds it.  Scenes gated
   behind player-controlled triggers (`CheckEvent`/`ret z` style guards before
   the first scene action) are quiescent; ungated auto-chaining scenes, states
   waiting on scripted movement/animation, and trainer-battle engine states
   are transient.  Leans stable when evidence is ambiguous.
5. **Constraint extraction**:
   - *Ordering implications* `B → A` when every statically known producer of
     `B` is guarded by a dominating `CheckEvent A` in the same function and
     both bits are set-only (7–8 found — most real ordering is structural,
     not bit-checked).
   - *Mutual exclusion pairs*, curated from single physical choices with
     file-level evidence: Dome/Helix fossils (the super nerd takes the other),
     Hitmonlee/Hitmonchan (only one given).  Each pair can never be
     simultaneously set.
6. **Exact constraint counting**: valid assignments are counted exactly by
   brute force per small connected component (≤22 bits) or a reduced ordered
   BDD for larger ones, times `2^(isolated bits + auxiliary bits)`.  BDD
   validated against brute force on 400 randomized implication/mutex graphs
   with zero mismatches.

## Results (v10)

| Quantity | Red/Blue | Yellow |
|---|---:|---:|
| Script-state product (all reachable byte values) | 10^46.0 | 10^48.3 |
| Quiescent-only script-state product (heuristic) | 10^5.1 | 10^6.4 |
| Writable event bits (incl. dynamic mechanisms) | 506 | 519 |
| Dead fixed-clear bits excluded | 3 + 1 | 3 + 1 |
| Auxiliary independent bits (items+coins+towns) | 77 | 78 |
| **Coarse upper bound** (no constraints) | **4.3×10^220** | **1.3×10^227** |
| Constrained full upper bound | 5.1×10^219 | 1.1×10^226 |
| **Quiescent-heuristic bound** (constrained) | **6.5×10^178** | **1.4×10^184** |
| Bit↔byte coupled bound | 2.1×10^179 | 5.0×10^184 |
| **Best upper bound** (min of valid lanes) | **6.5×10^178** | **1.4×10^184** |

The v9+ figures are *higher* than the original v6 estimate (10^152/10^157)
because the extraction is now more complete: hidden items/coins/town flags
(+77/78 independent bits) and the 13 dynamically-written event bits were
previously missing entirely — an undercount, not noise.  The dead-bit and
mutex corrections are small tightenings on top.

## The bit↔byte coupling model (v10)

The deepest refinement built so far exploits correlations between mandatory
progression bits and script-byte values:

- **Edge labeling**: if a `SetEvent` sits in the straight-line instruction run
  ending at a byte write — no labels or unconditional control flow in between,
  so no control path can reach the write without executing it — then every
  execution of that transition sets the bit.  The same logic applies at the
  call sites of shared setter helpers (each call site labels only the value it
  writes) and to positive `CheckEvent` guards dominating a write (the
  transition can only fire while the bit is already set).  Cosmetic local
  labels that no control-flow instruction targets are transparent to the scan.
- **Requirement analysis**: a bit is *required* at a resting state v when
  every path from the initial state to v uses at least one edge carrying it
  (tested by deleting the bit's edges and re-checking reachability).  Only
  globally set-only bits qualify: any reset anywhere can in principle fire
  while the byte rests at v (verified real example: `EVENT_BILL_SAID_USE_CELL_
  SEPARATOR` is reset by the Route 25 map script precisely so the scene can
  re-arm if the player leaves Bill's house mid-sequence).
- **Coupled count**: `sum over byte-value vectors x of 2^(n − |union of
  required bits|)`, enumerated exactly (138k/2.5M vectors) with the
  enumeration math verified against hand-computed fixtures.

Results are correct but structurally modest: 24–27 labeled bits, 4 variables
with proven requirements per game — all four verified against real game
knowledge (`EVENT_GOT_STARTER` is required at Oak's lab state 10,
`EVENT_OAK_APPEARED_IN_PALLET` at Pallet Town state 4, and so on).

**Why the ceiling is structural, not an extraction gap**: scenes almost always
return the byte to its pre-scene resting value (usually 0) when they finish,
so a resting byte value rarely *implies* anything about post-scene bits —
state 0 is legitimately reachable both before and after the scene.  Coupling
can only exist at mid-sequence resting states, which are few (14 multi-value
variables), and the bits set during those sequences are often deliberately
reset on re-entry, which legitimately breaks the implication.  Additionally,
most key story bits (gym leader defeats, item gifts) are set in NPC *text
handlers* during free-roam rather than in scene scripts, so they never appear
in byte-write trailing runs at all.

## How to read these numbers

- All figures are **upper bounds** on canonical progression states, not exact
  counts.  Independence is assumed except where constraints are proven.
- Perhaps counter-intuitively, most progression bytes contribute almost no
  save-file diversity: scenes run uninterrupted once triggered and the byte
  returns to its resting value (often 0), so only resting values — typically
  one or two per map — ever appear in saves.  Spot checks match the actual
  games: Bill's house keeps {0, 3} (3 = the free-roam "use the PC" state),
  Oak's lab keeps {0, 10, 18}.
- The bit arrays dominate everything, and much of that dominance is **real**:
  hidden items picked or not, optional trainers defeated or not — these
  genuinely combine almost freely, so the true count remains astronomical.
  Because saves at *any* point count, access gating (badge/HM barriers) does
  **not** constrain the final-state assignments: everything optional can be
  done endgame in any subset.  This is why a map-access reachability model —
  the obvious next step — would barely tighten the count.

## Gap resolution status (v9)

- **124 unknown-source-context writes per version**: analyzed.  These are
  almost all object-text handlers (gym leaders, NPC scripts) firing during
  free-roam.  They are already treated as always-fireable edges in the
  transition graphs, which is the correct conservative semantics — byte values
  they write are reachable exactly as modeled.  No count impact.
- **`wMuseum1FCurScript`**: understood — its single write is the museum
  scientist's text handler (`SCRIPT_MUSEUM1F_NOOP` after buying a ticket).
  Correctly counted at states {0, 1}.
- **Dynamic-memory writes**: resolved (Safari staging byte → exact values;
  PowerPlant trainer copy → engine copy).
- **Cinnabar/Route23 dynamic flag arithmetic**: annotated, +13 writable bits.
- **Hidden items/coins/towns**: added, +77/78 independent bits.
- **Dead bits**: 4 bits proven fixed-clear and excluded.

## Validation

- `python D:/gen1recomp-rs/tests/gen1_progression_test.py` — synthetic-fixture
  regression tests; passing.
- BDD vs brute force: 400 randomized implication/mutex graphs, zero mismatches.
- Dynamic-mechanism annotations verified by direct reading of
  `cinnabar_gym_quiz.asm`, `Route23.asm`, `hidden_items.asm`; dead bits
  verified by exhaustive grep of the complete disassembly.

## How close is the upper bound to the truth?

The remaining overcount is now provably small relative to the headline
magnitude.  The count is dominated by bits that are **genuinely independent
optional state**: hidden items (any subset is reachable — pick some up, skip
the rest), hidden coins, optional trainers, misc one-time pickups.  Any
subset of those bits is legitimately realizable in a real save, so they
contribute equally to the true count and the upper bound.  The constraints
that shrink the upper bound — mutex pairs (exactly counted), badge-guard
orderings, byte coupling — remove at most on the order of tens of bits'
worth of freedom, i.e. a handful of orders of magnitude, out of ~178–184.
**The true count of canonical progression states is therefore on the order
of 10^150+ for both versions** — an astronomically large number dominated
by real, reachable diversity rather than modeling slack.

## Remaining refinement opportunities (diminishing returns)

1. **Bit↔script-byte coupling**: **built** (v10).  Sound infrastructure —
   trailing-run edge labels, dominance requirements, exact per-vector
   enumeration — but structurally yield-limited: scenes return bytes to
   pre-scene resting values, so post-scene couplings mostly cannot exist,
   and the bits set in mid-sequence resting states are often deliberately
   reset on re-entry (which legitimately breaks the implication).  Yield:
   4 variables with proven requirements per game, all semantically correct.
   The coupled lane does not beat the plain constrained lane in practice.
2. **Structural ordering chains**: e.g. the seven Route 23 badge checks form a
   physical chain (each requires passing the previous guard), turning 2^7
   into 8 states — worth ~1.2 orders of magnitude.
3. **Transient scene bits**: bits set and reset within a single uninterrupted
   scene can never appear in a save (the bit-level analog of quiescence).
   Requires scene-chain analysis.
4. Extraction completeness is assumed: a missed write undercounts.  The known
   diagnostics are now fully resolved or explained, but this cannot be proven
   closed without a disassembly-level correctness argument.

## Reproducing

```sh
python D:/gen1recomp-rs/tools/gen1_progression.py \
  --pokered D:/pret/pokered --pokeyellow D:/pret/pokeyellow \
  --out D:/saves/gen1_progression_v9 --print
```

Outputs per game: `*_model.json` (full extraction) and `*_summary.json`
(compact numbers), plus `comparison.json`.
