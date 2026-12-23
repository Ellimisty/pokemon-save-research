#!/usr/bin/env python3
"""Phase 1 extraction for Gen 3 progression counting.

Parses the pokeemerald script corpus (human-readable macro-assembler) into a
structured database:

- every script label with its instruction list
- per-site persistent-state writes (setflag/clearflag/setvar/copyvar/addvar/
  subvar/trainerbattle/random) and reads/conditions
- control-flow edges (goto/call/conditional branches/switch-case)
- trigger bindings: map script tables, frame tables, object events, coord
  events, bg events, per map
- native-code escape analysis: which `special` functions write persistent
  state (transitively scanned in the matching C source)

Output: gen3_scripts_db.json plus a diagnostics report.

Run from the directory containing the sparse pokeemerald checkout:
    python gen3_extract.py [path-to-pokeemerald-sparse]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

def parse_header_constants(path: Path, prefix: str) -> dict:
    """Parse #define NAME value lines, resolving simple arithmetic on known
    names and hex literals."""
    consts = {}
    text = path.read_text(errors='replace')
    # multiple passes to resolve dependent expressions
    lines = []
    for line in text.splitlines():
        m = re.match(r'#define\s+(' + re.escape(prefix) + r'\w*)\s+(.+?)(?://.*)?$', line.strip())
        if m:
            lines.append((m.group(1), m.group(2).strip()))
    for _ in range(6):
        progress = False
        for name, expr in lines:
            if name in consts:
                continue
            e = expr.strip()
            if e.startswith('(') and e.endswith(')'):
                e_inner = e[1:-1]
            else:
                e_inner = e
            try:
                val = int(e_inner, 0)
                consts[name] = val
                progress = True
                continue
            except ValueError:
                pass
            # substitute known names
            def sub(mo):
                n = mo.group(0)
                return str(consts[n]) if n in consts else n
            e2 = re.sub(r'\b[A-Z][A-Z0-9_]+\b', sub, e_inner)
            if re.search(r'[A-Z]', e2):
                continue
            try:
                consts[name] = eval(e2, {'__builtins__': {}}, {})
                progress = True
            except Exception:
                pass
        if not progress:
            break
    return consts


# ---------------------------------------------------------------------------
# script parsing
# ---------------------------------------------------------------------------

WRITE_CMDS = {'setflag', 'clearflag', 'setvar', 'copyvar', 'copyvarifzero',
              'addvar', 'subvar', 'random'}
FLOW_CMDS = {'goto', 'call', 'return', 'end'} | {
    f'{v}_if_{c}' for v in ('goto', 'call') for c in
    ('eq', 'ne', 'lt', 'gt', 'le', 'ge', 'set', 'unset')}
READ_CMDS = {'checkflag', 'compare', 'compare_var_to_value', 'compare_var_to_var',
             'compare_local_to_value', 'compare_ptr_to_value', 'switch', 'case',
             'buffernumbervar', 'specialvar'}
# movement opcodes and display noise we deliberately ignore for state analysis
IGNORE_PREFIXES = ('walk_', 'run_', 'jump_', 'slide_', 'step_', 'face_',
                   'lock_facing', 'unlock_facing', 'delay_', 'emote_')


def parse_script_file(path: Path) -> dict:
    """Parse one .inc/.s file into labels with instruction lists."""
    labels = {}
    cur = None
    for lineno, raw in enumerate(path.read_text(errors='replace').splitlines(), 1):
        line = raw.split('@')[0].rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        m = re.match(r'^(\w[\w\d]*)::?\s*$', stripped)
        if m:
            cur = m.group(1)
            labels[cur] = {'file': str(path), 'line': lineno, 'instructions': []}
            continue
        if cur is None:
            continue
        # table directives inside frame tables / map headers
        if stripped.startswith(('.2byte', '.4byte', '.byte', 'map_script')):
            labels[cur]['instructions'].append(
                {'cmd': stripped.split()[0].lstrip('.'), 'args': stripped[len(stripped.split()[0]):].strip(),
                 'line': lineno, 'directive': True})
            continue
        parts = stripped.split(None, 1)
        cmd = parts[0]
        args = parts[1] if len(parts) > 1 else ''
        if cmd.startswith('.'):
            continue
        labels[cur]['instructions'].append({'cmd': cmd, 'args': args, 'line': lineno})
    return labels


def split_args(args: str) -> list[str]:
    return [a.strip() for a in args.split(',') if a.strip()]


def analyze_instructions(insns: list[dict]) -> dict:
    """Extract writes/reads/flow from one script body."""
    writes, reads, edges, trainer_battles, specials = [], [], [], [], []
    for idx, ins in enumerate(insns):
        cmd, args = ins['cmd'], ins['args']
        argv = split_args(args)
        if ins.get('directive'):
            continue
        if cmd in ('setflag', 'clearflag') and argv:
            writes.append({'kind': 'flag', 'op': 'set' if cmd == 'setflag' else 'clear',
                           'target': argv[0], 'at': idx})
        elif cmd == 'setvar' and len(argv) >= 2:
            writes.append({'kind': 'var', 'op': 'set', 'target': argv[0],
                           'value': argv[1], 'at': idx})
        elif cmd in ('copyvar', 'copyvarifzero') and len(argv) >= 2:
            writes.append({'kind': 'var', 'op': 'copy', 'target': argv[0],
                           'source': argv[1], 'at': idx})
            reads.append({'kind': 'var', 'target': argv[1], 'at': idx})
        elif cmd in ('addvar', 'subvar') and len(argv) >= 2:
            writes.append({'kind': 'var', 'op': cmd[:-3], 'target': argv[0],
                           'value': argv[1], 'at': idx})
        elif cmd == 'random' and argv:
            writes.append({'kind': 'var', 'op': 'random', 'target': argv[0], 'at': idx})
        elif cmd.startswith('trainerbattle') and argv:
            # trainerbattle_single TRAINER_X, ... or trainerbattle TYPE, TRAINER, ...
            if cmd == 'trainerbattle':
                trainer = argv[1] if len(argv) > 1 else None
            else:
                trainer = argv[0]
            if trainer and trainer.startswith('TRAINER_'):
                trainer_battles.append({'trainer': trainer, 'cmd': cmd, 'at': idx})
                writes.append({'kind': 'trainer_flag', 'op': 'set_on_win',
                               'target': trainer, 'at': idx})
        elif cmd in ('special', 'specialvar') and argv:
            specials.append({'name': argv[0].rstrip(','), 'at': idx})
        # reads / conditions
        if cmd in ('goto', 'call') and argv:
            edges.append({'kind': cmd, 'dest': argv[0], 'cond': None, 'at': idx})
        elif re.match(r'^(goto|call)_if_', cmd) and len(argv) >= 2:
            cond_type = cmd.rsplit('_', 1)[-1]
            target = argv[-1]
            operands = argv[:-1]
            cond = {'type': cond_type, 'operands': operands}
            edges.append({'kind': cmd[:4], 'dest': target, 'cond': cond, 'at': idx})
            for op in operands:
                if op.startswith(('VAR_', 'FLAG_')):
                    reads.append({'kind': 'var' if op.startswith('VAR_') else 'flag',
                                  'target': op, 'at': idx, 'context': cond_type})
        elif cmd == 'switch' and argv:
            reads.append({'kind': 'var', 'target': argv[0], 'at': idx, 'context': 'switch'})
        elif cmd == 'case' and len(argv) >= 2:
            edges.append({'kind': 'goto', 'dest': argv[1], 'cond':
                          {'type': 'case_eq', 'operands': [argv[0]]}, 'at': idx})
        elif cmd in ('compare_var_to_value', 'compare') and len(argv) >= 2:
            reads.append({'kind': 'var', 'target': argv[0], 'at': idx,
                          'context': 'compare', 'value': argv[1]})
        elif cmd == 'checkflag' and argv:
            reads.append({'kind': 'flag', 'target': argv[0], 'at': idx})
    return {'writes': writes, 'reads': reads, 'edges': edges,
            'trainer_battles': trainer_battles, 'specials': specials}


# ---------------------------------------------------------------------------
# map triggers
# ---------------------------------------------------------------------------

def parse_map_header(labels: dict) -> dict:
    """From <Map>_MapScripts:: label, extract trigger table entries."""
    out = {}
    for name, lab in labels.items():
        if not name.endswith('_MapScripts'):
            continue
        mapname = name[:-len('_MapScripts')]
        entries = []
        for ins in lab['instructions']:
            if ins['cmd'] != 'map_script':
                continue
            argv = split_args(ins['args'])
            if len(argv) >= 2:
                entries.append({'type': argv[0], 'script': argv[-1]})
        out[mapname] = entries
    return out


def parse_frame_tables(labels: dict) -> dict:
    """Frame tables: labels referenced by MAP_SCRIPT_ON_FRAME_TABLE containing
    map_script_2 VAR, VALUE, script entries."""
    tables = {}
    for name, lab in labels.items():
        entries = []
        for ins in lab['instructions']:
            if ins['cmd'] in ('map_script_2',) or (ins.get('directive') and 'map_script_2' in str(ins.get('args', ''))):
                argv = split_args(ins['args'])
                if len(argv) >= 3:
                    entries.append({'var': argv[0], 'value': argv[1], 'script': argv[2]})
            elif ins['cmd'] == 'map_script_2':
                pass
        # simpler: scan raw args of any instruction starting with map_script_2
        if not entries:
            for ins in lab['instructions']:
                if ins['cmd'] == 'map_script_2':
                    argv = split_args(ins['args'])
                    if len(argv) >= 3:
                        entries.append({'var': argv[0], 'value': argv[1], 'script': argv[2]})
        if entries:
            tables[name] = entries
    return tables


# ---------------------------------------------------------------------------
# specials escape analysis (transitive)
# ---------------------------------------------------------------------------

def index_c_functions(src_dir: Path) -> dict:
    funcs = {}
    for f in src_dir.glob('*.c'):
        lines = f.read_text(errors='replace').splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            m = re.match(r'^(?:static\s+)?(?:bool8|bool32|void|u8|u16|u32|s8|s16|s32|int|const\s+\w+[\w\s\*]*|[A-Z]\w*)\s*\*?\s*(\w+)\s*\([^;]*$', line)
            if m and '(' in line:
                j = i
                while j < len(lines) and lines[j].strip() != '{':
                    if lines[j].strip().startswith(';'):
                        break
                    j += 1
                if j < len(lines) and lines[j].strip() == '{':
                    k = j + 1
                    while k < len(lines) and lines[k] != '}':
                        k += 1
                    if k < len(lines):
                        funcs.setdefault(m.group(1), {'body': '\n'.join(lines[i:k+1]), 'file': f.name})
                        i = k
            i += 1
    return funcs


def scan_writes(body: str) -> list[dict]:
    out = []
    for m in re.finditer(r'(FlagSet|FlagClear|VarSet)\s*\(([^,)]+)(?:,\s*([^)]+))?\)', body):
        kind = {'FlagSet': 'flag', 'FlagClear': 'flag', 'VarSet': 'var'}[m.group(1)]
        out.append({'kind': kind, 'op': 'clear' if m.group(1) == 'FlagClear' else 'set',
                    'target': m.group(2).strip(), 'value': (m.group(3) or '').strip() or None})
    return out


def analyze_specials(used_specials: set, funcs: dict, depth: int = 3) -> dict:
    """Transitively scan special functions for persistent-state writes."""
    result = {}
    for sp in sorted(used_specials):
        seen = set()
        all_writes = []
        frontier = [sp]
        for _ in range(depth):
            nxt = []
            for name in frontier:
                if name in seen or name not in funcs:
                    continue
                seen.add(name)
                body = funcs[name]['body']
                for w in scan_writes(body):
                    w['via'] = name
                    all_writes.append(w)
                for callee in re.findall(r'\b(\w+)\s*\(', body):
                    if callee not in seen:
                        nxt.append(callee)
            frontier = nxt
        persistent = [w for w in all_writes
                      if not w['target'].startswith(('FLAG_TEMP', 'VAR_TEMP', 'VAR_OBJ_GFX', 'VAR_0x8', 'VAR_RESULT'))]
        result[sp] = {'writes': persistent, 'unresolved': sp not in funcs,
                      'total_writes_incl_temp': len(all_writes)}
    return result


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv):
    root = Path(argv[1]) if len(argv) > 1 else Path('D:/saves/gen3/reference/pokeemerald-sparse')
    data = root / 'data'
    inc = root / 'include' / 'constants'

    flags = parse_header_constants(inc / 'flags.h', 'FLAG_')
    vars_ = parse_header_constants(inc / 'vars.h', 'VAR_')
    trainers = parse_header_constants(inc / 'opponents.h', 'TRAINER_')
    print(f'constants: {len(flags)} flags, {len(vars_)} vars, {len(trainers)} trainers')

    # parse all script files
    all_labels = {}
    files = list((data / 'maps').rglob('scripts.inc'))
    # shared script library: data/scripts/*.inc holds common event scripts
    files += list((data / 'scripts').glob('*.inc'))
    for extra in ('event_scripts.s', 'scripts.inc'):
        p = data / extra
        if p.exists():
            files.append(p)
    for f in files:
        for name, lab in parse_script_file(f).items():
            if name in all_labels:
                pass  # duplicate label names across files; keep first
            all_labels.setdefault(name, lab)
    print(f'labels parsed: {len(all_labels)}')

    # per-label analysis
    scripts = {}
    for name, lab in all_labels.items():
        analysis = analyze_instructions(lab['instructions'])
        scripts[name] = {**analysis, 'file': lab['file'], 'n_instructions': len(lab['instructions'])}

    # triggers
    map_headers = parse_map_header(all_labels)
    frame_tables = parse_frame_tables(all_labels)

    maps = {}
    for mj in (data / 'maps').rglob('map.json'):
        j = json.loads(mj.read_text())
        objs = []
        for o in j.get('object_events', []):
            objs.append({'script': o.get('script'), 'trainer_type': o.get('trainer_type'),
                         'flag': o.get('flag'), 'local_id': o.get('local_id')})
        coords = [{'var': c.get('var'), 'value': c.get('var_value'), 'script': c.get('script')}
                  for c in j.get('coord_events', []) if c.get('type') == 'trigger']
        bgs = [{'script': b.get('script'), 'kind': b.get('kind')} for b in j.get('bg_events', [])]
        maps[j['name']] = {
            'header_scripts': map_headers.get(j['name'], []),
            'objects': objs, 'coord_events': coords, 'bg_events': bgs,
            'connections': [c['map'] for c in (j.get('connections') or [])],
        }
    print(f'maps: {len(maps)}')

    # specials
    used_specials = set()
    for s in scripts.values():
        for sp in s['specials']:
            used_specials.add(sp['name'])
    funcs = index_c_functions(root / 'src')
    print(f'C functions indexed: {len(funcs)}')
    specials = analyze_specials(used_specials, funcs)
    writers = {k: v for k, v in specials.items() if v['writes']}
    print(f'specials: {len(used_specials)} used, {len(writers)} write persistent state')

    # aggregate stats
    flag_writes, var_writes, trainer_flags = {}, {}, {}
    for name, s in scripts.items():
        for w in s['writes']:
            if w['kind'] == 'flag':
                flag_writes.setdefault(w['target'], []).append({'script': name, 'op': w['op'], 'at': w['at']})
            elif w['kind'] == 'var':
                var_writes.setdefault(w['target'], []).append({'script': name, 'op': w['op'],
                                                               'value': w.get('value'), 'at': w['at']})
            elif w['kind'] == 'trainer_flag':
                trainer_flags.setdefault(w['target'], []).append({'script': name, 'at': w['at']})

    db = {
        'constants': {'flags': flags, 'vars': vars_, 'trainers': trainers},
        'scripts': scripts,
        'maps': maps,
        'frame_tables': frame_tables,
        'specials': specials,
        'index': {
            'flag_writes': flag_writes,
            'var_writes': var_writes,
            'trainer_flags': trainer_flags,
        },
    }
    out = Path('gen3_scripts_db.json')
    out.write_text(json.dumps(db))
    print(f'wrote {out} ({out.stat().st_size // 1024} KiB)')

    # diagnostics
    all_cmds = {}
    for s in scripts.values():
        pass
    print()
    print('=== diagnostics ===')
    print(f'flags written in scripts: {len(flag_writes)}; vars written: {len(var_writes)}; trainers battled: {len(trainer_flags)}')
    # check write coverage vs save state
    temp = {t for t in flag_writes if t.startswith('FLAG_TEMP')}
    print(f'  (of which temp: {len(temp)})')
    # vars never written but read — possible external writes
    reads = {}
    for s in scripts.values():
        for r in s['reads']:
            reads.setdefault(r['target'], 0)
    unwritten = sorted(t for t in reads if t.startswith('VAR_') and t not in var_writes
                       and not t.startswith(('VAR_TEMP', 'VAR_OBJ_GFX', 'VAR_0x8', 'VAR_RESULT')))
    print(f'vars read but never script-written (engine/special-written): {len(unwritten)}')
    for t in unwritten[:12]:
        print('  ', t)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
