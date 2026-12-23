#!/usr/bin/env python3
"""Phase 2: extract per-var state machines for Gen 3 progression counting.

For each permanent var (0x4010..0x411F):
- enumerate constant values written via setvar across all scripts
- flag copy/arithmetic/random writes (conservative: value set may be incomplete)
- extract documented state descriptions from script comments
- cross-validate documented states vs extracted values
- classify: story state machine (monotonic milestone var) vs. counter vs. misc

Output: gen3_var_analysis.json + report
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path('D:/saves/gen3/reference/pokeemerald-sparse')


def parse_documented_states():
    """Parse `@ State descriptions for VAR_X` comment blocks from all script files."""
    docs = {}
    files = list((ROOT / 'data').rglob('scripts.inc')) + list((ROOT / 'data' / 'scripts').glob('*.inc'))
    for f in files:
        lines = f.read_text(errors='replace').splitlines()
        cur_var = None
        for line in lines:
            m = re.match(r'\s*@\s*State descriptions for (VAR_\w+)', line)
            if m:
                cur_var = m.group(1)
                docs.setdefault(cur_var, {})
                continue
            m = re.match(r'\s*@\s*and (VAR_\w+)', line)
            if m and cur_var:
                docs[m.group(1)] = docs.get(cur_var, {})
                cur_var = m.group(1)
                continue
            if cur_var:
                m = re.match(r'\s*@\s*(\d+):\s*(.+)', line)
                if m:
                    docs[cur_var][int(m.group(1))] = m.group(2).strip()
                elif not re.match(r'\s*@', line):
                    if docs.get(cur_var):
                        cur_var = None
    return docs


def main():
    db = json.load(open('gen3_scripts_db.json'))
    varc = db['constants']['vars']

    def is_permanent(name):
        v = varc.get(name)
        return v is not None and 0x4010 <= v < 0x4120

    # gather per-var writes
    analysis = {}
    for var, sites in db['index']['var_writes'].items():
        if not is_permanent(var):
            continue
        consts = set()
        copies, arith = [], []
        for s in sites:
            if s['op'] == 'set':
                val = s.get('value')
                try:
                    consts.add(int(str(val), 0))
                except (ValueError, TypeError):
                    arith.append({'script': s['script'], 'note': f'nonliteral setvar value {val}'})
            elif s['op'] == 'copy':
                copies.append({'script': s['script'], 'source': s.get('value')})
            elif s['op'] in ('add', 'sub'):
                arith.append({'script': s['script'], 'op': s['op'], 'value': s.get('value')})
        analysis[var] = {
            'index': varc[var],
            'const_values': sorted(consts),
            'n_const_values': len(consts),
            'copies': copies,
            'arithmetic': arith,
            'set_only': not copies and not arith,
        }

    # frame-table trigger values as additional evidence
    ft_evidence = {}
    for tab, entries in db['frame_tables'].items():
        for e in entries:
            try:
                ft_evidence.setdefault(e['var'], set()).add(int(str(e['value']), 0))
            except ValueError:
                pass
    # coord-event trigger values too
    for mapname, m in db['maps'].items():
        for c in m['coord_events']:
            try:
                ft_evidence.setdefault(c['var'], set()).add(int(str(c['value']), 0))
            except (ValueError, TypeError):
                pass
    for var, vals in ft_evidence.items():
        if var in analysis:
            analysis[var]['trigger_values'] = sorted(vals)

    # merge C-side writes (engine/special escapes) into the value sets
    cwrites = json.load(open('gen3_c_writes.json'))
    n_c_only = 0
    for var, sites in cwrites.items():
        if not is_permanent(var):
            continue
        a = analysis.setdefault(var, {
            'index': varc[var], 'const_values': [], 'n_const_values': 0,
            'copies': [], 'arithmetic': [], 'set_only': True,
        })
        cur = set(a['const_values'])
        for s in sites:
            if s['op'] == 'VarSet':
                if s.get('value') is not None:
                    cur.add(s['value'])
                else:
                    a['arithmetic'].append({'script': f"C:{s['file']}", 'note': f"dynamic VarSet {s.get('raw_value')}"})
                    a['set_only'] = False
        if var not in db['index']['var_writes']:
            n_c_only += 1
        a['const_values'] = sorted(cur)
        a['n_const_values'] = len(cur)
        if a['copies'] or a['arithmetic']:
            a['set_only'] = False
    print(f'vars written only in C: {n_c_only}')

    # documented states
    docs = parse_documented_states()
    validation = []
    for var, states in sorted(docs.items()):
        if var not in analysis:
            validation.append({'var': var, 'issue': 'documented but never written in scripts',
                               'doc_max': max(states) if states else 0})
            continue
        a = analysis[var]
        a['documented_states'] = states
        doc_max = max(states) if states else 0
        ext_max = max(a['const_values']) if a['const_values'] else 0
        issue = None
        if doc_max > ext_max:
            issue = f'documented max {doc_max} exceeds extracted max {ext_max} — possible missed write'
        elif ext_max > doc_max + 2:
            issue = f'extracted max {ext_max} far exceeds documented {doc_max} — doc may be stale'
        if issue:
            validation.append({'var': var, 'issue': issue, 'doc_max': doc_max, 'extracted': a['const_values']})

    # stats
    pure = [v for v, a in analysis.items() if a['set_only']]
    state_machines = [v for v, a in analysis.items()
                      if a['set_only'] and len(a['const_values']) >= 2 and v.endswith('_STATE')]
    out = {
        'vars': {v: {k: vv for k, vv in a.items() if k != 'documented_states'} for v, a in analysis.items()},
        'documented': {v: a.get('documented_states') for v, a in analysis.items() if 'documented_states' in a},
    }
    json.dump(out, open('gen3_var_analysis.json', 'w'), indent=1)

    print(f'permanent vars written: {len(analysis)}')
    print(f'  pure-constant-set: {len(pure)}')
    print(f'  state machines (>=2 values, *_STATE): {len(state_machines)}')
    print(f'  with copies/arithmetic: {len(analysis) - len(pure)}')
    print()
    print(f'documented vars: {len(docs)}; validation issues: {len(validation)}')
    for v in validation[:20]:
        print(f"  {v['var']}: {v['issue']}")
    print()
    # value-count histogram for pure vars
    from collections import Counter
    hist = Counter(a['n_const_values'] for a in analysis.values() if a['set_only'])
    print('distinct constant-value counts among pure-set vars:', dict(sorted(hist.items())))
    big = sorted(((v, a['n_const_values']) for v, a in analysis.items() if a['set_only']),
                 key=lambda x: -x[1])[:8]
    print('largest value sets:', big)
    return 0


if __name__ == '__main__':
    sys.exit(main())
