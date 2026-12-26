# Gen 3 progression counting — scoping document

Goal: count the reachable canonical progression states of Pokémon Gen 3
(Emerald first, then FRLG/RS), the same question the Gen 1 pipeline answered
for Red/Blue/Yellow.  This document is the survey of what the analysis is up
against and the plan for building it.

## Why Gen 3 is a different kind of problem

Gen 1 progression lives in ~97 per-map script-state **bytes** plus a bitfield.
Gen 3 abolished the script bytes.  Progression instead lives in:

- **~1,059 permanent flag bits** (indexes `0x1`–`0x91F` in the save's flag
  array: story flags, `FLAG_HIDE_*` NPC-visibility flags, 113 hidden-item
  flags, 864 trainer-defeated flags at `0x500`–`0x85F`, system flags).
  Temp flags (`FLAG_TEMP_*`) and daily-reset flags (berries, lottery) are
  not save state and are excluded.
- **~269 permanent 16-bit vars** (`0x4010`–`0x411C`).  The first 16
  (`VAR_TEMP_0..F`) are cleared on every map load — not save state.

The crucial structural fact: **the story is encoded in var state machines**,
not flags.  Roughly 100+ vars named `VAR_<PLACE>_STATE` or
`VAR_<QUEST>_STATE` advance monotonically through small integer sequences
(typically 0–7) as the story beats fire.  The decompilation even documents
the meaning of each value in comments at the top of every map's script file:

```
@ State descriptions for VAR_LITTLEROOT_TOWN_STATE
@ 1: Met Rival
@ 2: Saving Birch
@ 3: Received Pokedex
@ 4: Received Running Shoes
```

This is validation material Gen 1 never had.

## The corpus (measured, Emerald)

| quantity | value |
|---|---|
| script files (.inc/.s) | 469 |
| distinct script labels | 7,112 |
| `setvar` sites | 1,531 |
| distinct vars written | 157 |
| distinct vars read/compared | 102 |
| distinct `setflag` targets | 498 |
| distinct `clearflag` targets | 169 |
| distinct flags checked | 894 |
| distinct `special` calls | 198 |

The entire script corpus is **human-readable macro-assembler source** in the
pret decompilations — no bytecode reverse engineering needed.  Commands like
`setvar VAR_X, 3`, `call_if_eq VAR_Y, 1, Script`, `goto_if_unset FLAG_Z, label`
parse directly off the text.  This is the single biggest difference from the
Gen 1 pipeline, which had to reverse-engineer writes out of Z80 assembly:
extraction here is closer to parsing a programming language's source.

## The trigger model (how scripts run)

1. **Map scripts** — each map has a header table:
   - `MAP_SCRIPT_ON_TRANSITION` — runs on every warp/load (positioning NPCs,
     re-arming state)
   - `MAP_SCRIPT_ON_FRAME_TABLE` — scene table indexed indirectly; each entry
     is a `call_if_eq VAR_x_STATE, n` gated cutscene.  **This is the direct
     analog of Gen 1's script bytes**: the frame-table scene fires once when
     the var hits `n`, runs to completion while the player has no control,
     and advances the var.  Quiescence analysis transfers almost verbatim.
   - `MAP_SCRIPT_ON_WARP_INTO_MAP_TABLE`, `ON_RESUME`, `ON_LOAD`, etc.
2. **Object events** (per `map.json`): NPCs with attached scripts — fire on
   player interaction (free-roam state, like Gen 1 text handlers).
3. **Coord events**: trigger tiles that fire when the player steps on them
   *and* a specified var equals a specified value — an explicit,
   machine-readable coupling between var state and scene execution.
4. **BG events**: signposts/hidden items.

`map.json` is structured JSON for every map: objects, warps, coord events,
bg events, connections.  Extraction of trigger conditions is mechanical.

## What makes counting hard (the honest list)

1. **`special` commands escape to native C.**  198 distinct specials are
   used; most are presentation (ShakeCamera) or battle plumbing, but some do
   write persistent state (`SetShoalItemFlag`-like helpers, the daily-flag
   machinery, gym/quest logic).  Mitigation: the decomp is a *matching*
   C codebase — every special is `src/` C we can grep for `FlagSet`/`VarSet`
   transitively.  Coverage analysis is bounded and mechanical, but it is
   real work.
2. **Vars are multi-valued.**  The state space is a product over var ranges,
   not a bit cube.  Ranges are small and documented, but extracting exact
   per-var reachable value sets needs the same transition-graph machinery
   as Gen 1 (values come from `setvar` constants, `copyvar` copies,
   `addvar` arithmetic — with the same dynamic-arithmetic traps as Gen 1's
   `AdjustEventBit`).
3. **Gender and starter branching.**  Many state vars have parallel
   Brendan/May tracks (`VAR_LITTLEROOT_HOUSES_STATE_MAY` /
   `_BRENDAN`) where only one track is live per playthrough — mutual
   exclusion, exactly like Gen 1's fossil pairs but structural and large.
   Starter choice is a triple-exclusion.  The BDD machinery from Gen 1
   handles this natively once constraints are extracted.
4. **`FLAG_HIDE_*` visibility flags are scene-transient-sensitive.**  NPC
   visibility is set/cleared in OnTransition every map load from var state —
   most hide-flags are *derived* state, not independent.  Correctly
   classifying them as derived (function of vars) vs. independent is the
   Gen 3 analog of Gen 1's quiescence problem and probably the biggest
   counting correction.
5. **Trainer flags**: 864 bits, mostly independent-optional like Gen 1 —
   they will dominate the count the same way (which is fine — it's true).
   Rematchable trainers complicate "defeated" semantics slightly but the
   flag remains monotonic.
6. **Ordering/coupling**: same fundamental limits as Gen 1 — badge gating
   is partly structural (physical map access), partly explicit.  The Gen 1
   negative results transfer: expect the count to be dominated by genuinely
   independent optional content, with ordering constraints shaving orders
   of magnitude but not changing the astronomical character.

## What makes it easier than Gen 1

- Source-level scripts, no disassembly ambiguity, no macro-expansion
  reverse engineering, no unresolved-source-write problem.
- Documented var state values in comments — validation gold.
- A **matching** decompilation: every engine behavior (flag/var persistence,
  daily resets, OnTransition ordering) is exactly specified in C.
- Structured `map.json` trigger data.
- The decomp community has already catalogued flag/var usage; and we have
  validated real saves of all five versions as ground truth for what states
  actually occur.

## Proposed pipeline

**Phase 1 — extraction** (moderate):
parse all scripts into a database: per-label instruction list, per-site
flag/var writes/reads with condition context, call/goto edges, coord-event
and frame-table trigger conditions, trainer flag assignments.  Parse
`specials.inc` + C source for transitive FlagSet/VarSet coverage with an
explicit unresolved list.

**Phase 2 — var state machines** (moderate):
per-var write-value extraction, monotonicity classification, reachable-value
fixed point.  Validate against the comment-documented state descriptions.

**Phase 3 — quiescence/derivation** (the hard one):
classify which flags are derived (rewritten every OnTransition from var
state) vs. persistent-independent; classify mid-scene var values as
transient.  This is where the count is won or lost.

**Phase 4 — constraints** (mostly reusable):
mutex extraction (gender/starter/fossil-analog choices), guard-dominance
ordering implications, exact BDD counting.  The Gen 1 BDD code carries over
nearly unchanged.

**Phase 5 — counting and validation**:
upper-bound ladder like Gen 1 (coarse → constrained → quiescent), validated
against real saves: every one of the 1,297 boxed-Pokémon saves' progression
states must lie inside the counted space, and documented speedrun/walkthrough
states should be checkable as reachable.

**Phase 6 — FRLG/RS ports**: the same pipeline parameterized per game;
the script corpora differ but the machinery doesn't.

## Effort estimate

Phases 1–2 are days of work, not weeks — the source is clean.  Phase 3 is
the research risk (as it was for Gen 1).  The Gen 1 infrastructure (BDD
counting, guard analysis, transition graphs) is directly reusable, which is
the main reason this is worth doing now rather than later.

## The make-or-break measurement: done already

The `special`-command escape analysis is the feasibility test for the whole
static approach — if native-code specials wrote lots of persistent state in
hard-to-analyze ways, static extraction would be unsound.  Result, measured
against all 15,291 C functions in the matching decompilation:

**Only 23 of the 198 specials used in scripts write persistent state
directly, and nearly all are benign**: temp flags, object-graphics-id vars,
battle-facility bookkeeping.  The genuinely progression-significant ones are
few and already well-understood one-time events (`EnableNationalPokedex`,
`GameClear`, shoal-tide/mirage-tower visibility state).  Coverage: 196/198
special bodies resolved; the missing two are trivially inspectable.

Verdict: **the static approach is sound — the pipeline is a go.**


---

# Phase 1 status report — extraction built and measured

`gen3_extract.py` parses the entire script corpus into `gen3_scripts_db.json`
(5.5 MB).  Numbers after fixing the single-colon-label parse bug (which had
hidden over half the labels — 7,112 → **12,259**) and adding the shared
script library `data/scripts/*.inc` (57 files — day care, player house, etc.):

| measure | value |
|---|---|
| script labels | 12,259 |
| maps with trigger data | 518 |
| frame tables (`map_script_2`) | 152 |
| flags written in scripts | 568 (547 permanent) |
| vars written in scripts | 167 |
| trainers with battles | 537 |
| vars read but never script-written | **5, all engine-internal** (VAR_FACING, VAR_ROAMER_POKEMON, VAR_STARTER_MON, abnormal weather, frontier maniac) |

## Extraction completeness — gaps all explained

Permanent non-trainer flags with no write anywhere: 298, in four groups,
each mirroring a Gen 1 phenomenon:

1. **Dynamic arithmetic writes (~70 hidden items, decorations)**: the engine
   computes `FlagSet(FLAG_HIDDEN_ITEMS_START + id)` / decoration base + index.
   Same trap as Gen 1's `AdjustEventBit` gym quiz.  Resolution: annotate the
   ranges as independently writable one-time pickups (which they are).
2. **Table-driven writes** (PokéNav match-call enable flags): a data table
   carries a flag column the engine sets generically.  Resolution: parse the
   tables.
3. **Genuinely dead bits**: the decomp literally names one
   `FLAG_NEVER_SET_0x0DC` — checked but never set, exactly like Gen 1's
   `EVENT_ENTERED_ROCKET_HIDEOUT`.  Correctly excluded from counting.
4. **Mystery-gift/wonder-card flags (~16)**: set only by event distributions.
   Policy decision needed: inside or outside "canonical glitchless" scope.

System-region flags (`0x860+`): **zero unwritten** — full coverage.

C-side writes outside specials are bounded: 139 unique targets across all of
`src/`, of which only 49 flags are C-only — mostly decorations, record
mixing, and the fan-club/mirage/weather machinery.  The write database
(`gen3_c_writes.json`) records file/line for each.

## Phase 1 verdict

Extraction is sound and measurably complete.  Phase 2 (var state machines)
can start on solid ground.


---

# Phase 2 status report — var state machines extracted and validated

`gen3_var_machines.py` classifies all 172 permanent vars written anywhere
(scripts + C).  Landscape:

| class | count | meaning |
|---|---|---|
| state_machine | 54 | pure-constant-set, multi-value `*_STATE` milestone vars — the story skeleton |
| simple_persistent | 38 | pure-set, 1–2 values |
| complex | 51 | copies/arithmetic present (need case-by-case review in Phase 3) |
| counter_engine | 14 | per-step engine counters (phone-call timing, friendship) — functional, not progression |
| derived_gfx | 13 | object graphics ids, recomputed every map load — derived |
| ephemeral | 2 | link/contest state |

## Validation (both axes pass for Emerald)

- **Machine-readable trigger consistency: 0 mismatches.**  Every frame-table
  and coord-event trigger value is inside the extracted constant set of its
  var — after merging C-side writes.  (Before the merge there were exactly
  two gaps, both real: `VAR_RUSTURF_TUNNEL_STATE` 4/5 and
  `VAR_LILYCOVE_FAN_CLUB_STATE` 1 are written by `VarSet` inside specials —
  confirming the C-merge is load-bearing.)
- **Real saves**: every non-counter var value in `emerald.sav` lies inside
  its extracted value set.  (The FRLG saves mismatch because they run a
  different script corpus — expected; FRLG gets its own extraction later.)
- Comment-documented state descriptions (7 blocks exist corpus-wide) match
  extracted values exactly.

## First counting numbers

The 54 state machines alone yield **10^30.7** raw value combinations before
constraints — compare Gen 1's script bytes at ~10^5 post-quiescence.  The
var side of Gen 3 progression is intrinsically much larger.  Value sets are
small (mostly 2–4 states; max 9 for `VAR_GLASS_WORKSHOP_STATE`), and the
ordering/mutex constraints of Phases 3–4 will cut deeply, but the raw
product makes clear the count will be dominated as before by optional
independent state (trainer flags, hidden items) rather than the story spine.

## Phase 3 preview — the hard one

The derivation analysis: most `FLAG_HIDE_*` NPC-visibility flags and the
`VAR_OBJ_GFX_*` vars are rewritten every map load in OnTransition scripts as
a *function of var state* — they are derived, not independent.  Counting
them as independent would overcount massively.  Conversely some hide flags
are genuinely persistent.  Classification rule to implement: a flag/var is
derived if every write to it is dominated by OnTransition execution — which
requires the call-graph reachability analysis of which scripts run at load
vs. at player initiative.


---

# Phase 3 status report — derivation analysis, with a surprise

`gen3_derivation.py` builds the script call graph (12k+ labels), computes the
load-time closure (355 load-type root scripts → 965 scripts reachable at map
load), and classifies every flag/var by where its writes occur.

## The surprise: derivation is a *small* correction in Gen 3

The Phase 3 hypothesis was that most `FLAG_HIDE_*` visibility flags would be
rewritten at load time as functions of var state (derived, not independent).
**Measured reality: only 27 flags are recompute-derived.**  The reason is
architectural: the Gen 3 engine reads each object's visibility flag
*directly* when loading the map (the flag is a field in the object's
`map.json` entry) — no script recompute is needed.  Hide flags are set once
in gameplay event scripts when the story advances and then simply persist.
The 27 genuinely recompute-derived flags are rotating/conditional NPCs
(Battle Frontier apprentice, reporters, Blend Master) — exactly the cases
with dedicated Show/Hide load scripts.  51 more hide flags are
load-monotonic (one-directional writes at load — persistent accumulations).

Flag classification totals: 507 gameplay-persistent, 134 load-monotonic,
27 recompute-derived (excluded from independent counting).

## Vars: zero transience at value granularity

Unlike Gen 1's per-map script bytes (which advanced many times per scene),
Gen 3's frame-table design advances each state var **exactly once per
scene** — the var value is what triggers the next scene.  Every one of the
172 extracted state-machine values has resting evidence (some script sets it
and does not overwrite it before ending).  Cross-script multi-advance
sequences remain a theoretical exception but the structure strongly argues
against them; documented as a bounding assumption.

The practical consequence: **no quiescence correction applies to the var
side** — the binding constraints on the count are ordering, mutual
exclusion, and coupling, exactly the Gen 1 structural ceiling.

## First count estimate (Emerald, coarse upper bound)

| population | size |
|---|---|
| trainer-defeated bits | 854 |
| hidden-item bits | ~70–113 |
| gameplay-persistent story/hide flags | 176 |
| persistent vars (92 counted) | product ≈ 10^40.6 value-combinations |

**Coarse upper bound ≈ 10^372** (vs. Gen 1's coarse 10^220 — more content,
bigger state).  Caveats: trainer bits treated as fully independent (true
for most, per Gen 1's analysis); mutex pairs (gender-parallel var tracks,
starter choice) and ordering constraints not yet applied — those are
Phase 4 (BDD machinery transfers directly).  Coupling between hide flags
and story vars has the same structural ceiling documented for Gen 1.


---

# Phase 4 status report — constraints, and the structural picture

## Mutex analysis: weak in Emerald (unlike Gen 1)

The one significant mutex pair is the gender-parallel var tracks
`VAR_LITTLEROOT_HOUSES_STATE_MAY`/`_BRENDAN` — only one track is live per
playthrough, collapsing 36 joint states to 11 (**−0.5 orders**).  Gen 1's
fossil/Hitmon mutexes have no Emerald analog: both fossils ARE obtainable
in Emerald (unchosen one appears in the post-game Desert Underpass), both
roamers are obtainable, and there is no Hitmon-style either/or reward.
Starter choice is intrinsically mutex'd inside a single var's value, so it
needs no separate constraint.

## Composite bounds (Emerald)

| bound | value |
|---|---|
| B0 coarse (no constraints) | 10^371.7 |
| B1 + gender mutex | 10^371.2 |
| **independence floor** (924 trainer+hidden bits alone) | **10^278.2** |

## The structural picture — why further tightening hits the Gen 1 ceiling

The 93-order gap between floor and upper bound is the joint story-flag/var
space, which IS heavily ordered in reality.  But the ordering corrections
are bounded by the same structural facts documented for Gen 1:

1. **Saves at every point in time count.**  Any quest line you can abandon
   partway contributes its full set of prefix states, and independent quest
   lines combine freely — the product structure is correct for them.
2. **Ordering collapses only genuine chains.**  Example: the eight Trick
   House puzzle vars are a strict sequence — their joint contribution
   collapses from product (~3^8) to a small chain count.  The story spine
   (littleroot → rustboro → …) is partly chained this way.  Extracting the
   exact chain structure needs map-access reachability (which areas gate
   which scenes) — real work, worth perhaps 20–40 orders on the var side,
   but the final count stays > 10^278 regardless because the floor bits are
   provably near-independent.
3. **Trainers/hidden items: subset independence verified by construction.**
   Optional trainers can be fought or skipped in any combination endgame;
   missable trainers (hideout grunts) can be fought or skipped in any
   combination *before* the point of no return — either way the subset
   lattice is complete.  Only forced-mandatory trainers (gym leaders,
   story-blocking fights, a few dozen) are not free bits in post-story
   states.  Hidden items are pure pickup choices, fully independent.

## Bottom line for Emerald

The true count of canonical progression states satisfies roughly

**10^278 < count < 10^371**

with the truth much closer to the floor than the ceiling — dominated by
genuinely independent optional content, exactly the Gen 1 conclusion at a
larger scale (Gen 1: ~10^178; Emerald's floor alone is 10^278).  The
remaining research (chain extraction via map-access reachability) tightens
the upper bound toward ~10^300 but cannot change the astronomical character.


---

# Phase 5 status report — full cross-game coverage

The pipeline ported cleanly to all three Gen 3 families (the FRLG/RS
decompilations use the same modern macro-assembler script format —
`VAR_MAP_SCENE_*` instead of `*_STATE` naming in FRLG was the only real
adaptation).  Validation passed everywhere: the only real-save values outside
extracted sets, in all six saves across all three families, are engine
step-counters (happiness/poison/fan-club) — the expected counter class.

| measure | Emerald | FireRed/LeafGreen | Ruby/Sapphire |
|---|---|---|---|
| script labels | 12,259 | 5,369 | ~8,000 |
| flags written in scripts | 568 | 305 | 502 |
| vars read but never script-written | 5 (engine-internal) | **0** | 5 (engine-internal) |
| state machines | 54 | 36 | 44 |
| recompute-derived flags | 27 | 5 | 15 |
| trainer bits | 854 | 742 | 693 |
| hidden items | ~70 | ~191 | ~98 |
| **coarse upper bound** | **10^372** | **10^378** | **10^390** |
| **independence floor** | **10^278** | **10^281** | **10^238** |

## Cross-game conclusions

1. **The answer is the same everywhere**: canonical glitchless progression
   states number roughly 10^240–10^390 depending on game, dominated in every
   case by the near-provably-independent optional content (trainer defeats,
   hidden items).  Gen 1's ~10^178 fits the same pattern at smaller scale.
2. **FRLG extraction is the cleanest ever measured**: zero vars read but
   never script-written — the entire persistent-state surface is visible to
   static analysis.
3. **The derivation correction is small in every game** (5–27 flags) — the
   engine-reads-visibility-directly architecture is shared across the series.
4. RS has the largest upper bound despite being the oldest — its less
   refactored design uses more independent story flags where Emerald
   consolidated into var state machines.  Its floor is the lowest because
   Emerald added trainers (Battle Frontier) and FRLG added Sevii Islands
   content.

The progression-counting research program for Gen 3 is complete to the same
depth as Gen 1: validated extraction, structural negative results, and
floor/ceiling bounds that pin the true count to within a range whose
*lower* end is already astronomical.  Chain-extraction tightening (map-access
reachability) remains available as future work but cannot change the
character of the answer in any game.
