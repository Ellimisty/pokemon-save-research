#!/usr/bin/env python3
"""Phase 3: derivation analysis — which flags/vars are recomputed at load
time (derived from other state) vs. genuinely independent persistent state.

Method:
1. Build the script call graph (call/goto edges, conditional or not —
   conditional reachability still reaches).
2. Compute the load-time closure: transitive closure from every map's
   load-type header scripts (ON_TRANSITION/ON_LOAD/ON_WARP_INTO/ON_RESUME).
3. Classify each flag/var by where its writes occur:
   - recompute-derived: has both set and clear writes inside the load closure
     (rewritten to match current state on every load)
   - load-monotonic: writes in load closure but only one direction
     (e.g. FLAG_VISITED_* — persistent, accumulate-on-visit)
   - gameplay-persistent: no writes in load closure at all
"""
import json
import sys
from collections import Counter

db = json.load(open('gen3_scripts_db.json'))
scripts = db['scripts']
flagc = db['constants']['flags']
varc = db['constants']['vars']

# 1. call graph
graph = {}
for name, s in scripts.items():
    dests = set()
    for e in s['edges']:
        dests.add(e['dest'])
    graph[name] = dests

def closure(roots):
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(graph.get(n, ()) - seen)
    return seen

load_types = {'MAP_SCRIPT_ON_TRANSITION', 'MAP_SCRIPT_ON_LOAD',
              'MAP_SCRIPT_ON_WARP_INTO_MAP_TABLE', 'MAP_SCRIPT_ON_RESUME'}
load_roots = set()
per_map_roots = {}
for mapname, m in db['maps'].items():
    roots = []
    for h in m['header_scripts']:
        if h['type'] in load_types:
            roots.append(h['script'])
            load_roots.add(h['script'])
    per_map_roots[mapname] = roots

print('load-time root scripts:', len(load_roots))
load_closure = closure(load_roots)
print('load-time closure size:', len(load_closure), 'scripts')

# sanity: does the closure contain obvious gameplay scripts?
leak = [n for n in load_closure if 'Defeated' in n or 'GymLeader' in n][:5]
print('suspicious gameplay leakage sample:', leak)

# 2. classify flags
def flagnum(name):
    return flagc.get(name)

stats = Counter()
classes = {}
for flag, sites in db['index']['flag_writes'].items():
    if flag.startswith('FLAG_TEMP'):
        continue
    inside_set = inside_clear = outside = 0
    for s in sites:
        inload = s['script'] in load_closure
        if inload:
            if s['op'] == 'set':
                inside_set += 1
            else:
                inside_clear += 1
        else:
            outside += 1
    if inside_set and inside_clear:
        cls = 'recompute_derived'
    elif inside_set or inside_clear:
        cls = 'load_monotonic'
    elif outside:
        cls = 'gameplay_persistent'
    else:
        cls = 'unknown'
    classes[flag] = {'class': cls, 'in_set': inside_set, 'in_clear': inside_clear, 'out': outside}
    stats[cls] += 1

print()
print('flag classification:')
for cls, n in stats.most_common():
    print(f'  {cls}: {n}')

# breakdown for hide flags
hide_stats = Counter(v['class'] for f, v in classes.items() if f.startswith('FLAG_HIDE_'))
print('hide flags by class:', dict(hide_stats))
vis_stats = Counter(v['class'] for f, v in classes.items() if f.startswith('FLAG_VISITED'))
print('visited flags by class:', dict(vis_stats))

# spot check: some derived hide flags
derived = sorted(f for f, v in classes.items()
                 if v['class'] == 'recompute_derived' and f.startswith('FLAG_HIDE_'))
print()
print('sample derived hide flags:', derived[:8])
if derived:
    f0 = derived[0]
    print(f0, 'write sites:')
    for s in db['index']['flag_writes'][f0][:6]:
        print('  ', s['script'][:60], s['op'], 'LOAD' if s['script'] in load_closure else 'gameplay')

# vars too
vstats = Counter()
var_classes = {}
for var, sites in db['index']['var_writes'].items():
    inside = sum(1 for s in sites if s['script'] in load_closure)
    outside = len(sites) - inside
    if inside and not outside:
        cls = 'load_only'
    elif inside and outside:
        cls = 'mixed'
    else:
        cls = 'gameplay_only'
    var_classes[var] = cls
    vstats[cls] += 1
print()
print('var write-location classes:', dict(vstats))
print('load_only vars sample:', sorted(v for v, c in var_classes.items() if c == 'load_only')[:10])

json.dump({
    'load_closure': sorted(load_closure),
    'flag_classes': classes,
    'var_write_location': var_classes,
}, open('gen3_derivation.json', 'w'))
print('wrote gen3_derivation.json')
