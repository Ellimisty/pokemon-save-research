"""Extract a static progression model from pokered/pokeyellow assembly.

This is intentionally a source-level, conservative model rather than a CPU
emulator.  It extracts:

* the wGameProgressFlags / w*CurScript byte declarations;
* map script pointer tables and the numeric value of every SCRIPT_* constant;
* direct writes of those script bytes;
* EVENT_* flag checks and writes;
* a small interprocedural call graph so writes in helper routines can be
  associated with the script states that invoke them.

The output is meant for reachability/counting experiments.  Ambiguous writes
are kept explicit (value=null and/or unknown source state) instead of being
silently dropped.
"""

from collections import defaultdict, deque
import json
import os
from pathlib import Path
import re

from . import util


GLOBAL_LABEL_RE = re.compile(r"^([A-Za-z_]\w*):{1,2}(?:\s+(.*))?$")
LOCAL_LABEL_RE = re.compile(r"^(\.\w+):(?:\s+(.*))?$")
CURSCRIPT_WRITE_RE = re.compile(r"^ld\s+\[(w\w+CurScript)\],\s*a\s*$", re.IGNORECASE)
DS_RE = re.compile(r"^ds\s+(.+)$", re.IGNORECASE)
DW_CONST_RE = re.compile(r"^dw_const\s+([^,]+),\s*(\w+)\s*$", re.IGNORECASE)

SET_ONE_MACROS = {
    "SetEvent",
    "SetEventReuseHL",
    "SetEventForceReuseHL",
    "SetEventAfterBranchReuseHL",
}
RESET_ONE_MACROS = {
    "ResetEvent",
    "ResetEventReuseHL",
    "ResetEventForceReuseHL",
    "ResetEventAfterBranchReuseHL",
}
CHECK_ONE_MACROS = {
    "CheckEvent",
    "CheckEventReuseA",
    "CheckEventHL",
    "CheckEventReuseHL",
    "CheckEventForceReuseHL",
}

# Instructions/macros after which the previous contents of A cannot be trusted
# when scanning backwards.  This is deliberately conservative.
A_CLOBBER_RE = re.compile(
    r"^(?:call|callfar|homecall|farcall|predef|predef_jump|rst|ret|reti|pop\s+af|"
    r"inc\s+a\b|dec\s+a\b|add\s+a\b|adc\s+a\b|sub\s+a\b|sbc\s+a\b|"
    r"and\s+(?!a\s*$)|or\s+(?!a\s*$)|xor\s+(?!a\s*$)|cp\s+|"
    r"rrca\b|rlca\b|rra\b|rla\b|cpl\b|daa\b|"
    r"Check\w*Event\w*\b|SetEventRange\b|ResetEventRange\b|AdjustEventBit\b|"
    r"AEventFlagAddress\b)",
    re.IGNORECASE,
)


def relpath(root, path):
    return str(Path(path).relative_to(root)).replace(os.sep, "/")


def eval_expr(expr, symbols):
    """Evaluate a small RGBDS integer expression using known symbols.

    Returns None when the expression is symbolic or uses syntax outside the
    small integer-expression subset needed here.
    """
    if expr is None:
        return None
    expr = expr.strip().rstrip(",")
    if not expr:
        return None
    if expr in symbols:
        return symbols[expr]
    try:
        return util.parse_number(expr)
    except (ValueError, TypeError):
        pass

    # Translate RGBDS hexadecimal literals.  Binary literals are only handled
    # when the complete expression is one literal (already tried above).
    translated = re.sub(r"\$([0-9A-Fa-f]+)", r"0x\1", expr)
    translated = translated.replace("/", "//")
    if not re.fullmatch(r"[0-9A-Za-z_xX\s+\-*%()|&~<>]+", translated):
        return None

    def replace_symbol(match):
        token = match.group(0)
        if token.startswith(("0x", "0X")) or token.isdigit():
            return token
        if token in symbols:
            return str(symbols[token])
        return token

    translated = re.sub(r"\b[A-Za-z_]\w*\b", replace_symbol, translated)
    if re.search(r"\b[A-Za-z_]\w*\b", translated.replace("0x", "")):
        # Unknown symbolic content remains.  (The 0x removal above is only a
        # weak guard; eval below is still restricted to builtins-free code.)
        if re.search(r"(?<![0xX])\b[A-Za-z_]\w*\b", translated):
            return None
    try:
        value = eval(translated, {"__builtins__": {}}, {})  # noqa: S307 - integer constant DSL
    except Exception:
        return None
    return value if isinstance(value, int) else None


def parse_event_constants(root):
    """Parse constants/event_constants.asm without writing generated Lua."""
    path = Path(root) / "constants" / "event_constants.asm"
    by_name = {}
    by_bit = {}
    value = None
    count = None
    for lineno, line in util.read_asm(path):
        s = line.strip()
        if not s:
            continue
        m = re.match(r"const_def(?:\s+(\S+))?$", s)
        if m:
            value = util.parse_number(m.group(1)) if m.group(1) else 0
            continue
        m = re.match(r"const\s+(\w+)", s)
        if m:
            if value is None:
                util.die(f"{path}:{lineno}: const before const_def")
            name = m.group(1)
            by_name[name] = value
            by_bit[value] = name
            value += 1
            continue
        m = re.match(r"const_skip(?:\s+(\S+))?$", s)
        if m:
            value += util.parse_number(m.group(1)) if m.group(1) else 1
            continue
        m = re.match(r"const_next\s+(.+)$", s)
        if m:
            expr = m.group(1).strip()
            parts = expr.split()
            if len(parts) == 3 and parts[1] in "+-":
                base = util.parse_number(parts[0])
                delta = util.parse_number(parts[2])
                value = base + delta if parts[1] == "+" else base - delta
            else:
                value = util.parse_number(expr)
            continue
        if re.match(r"DEF\s+NUM_EVENTS\s+EQU\s+const_value\s*$", s):
            count = value
    if count is None or not by_name:
        util.die(f"{path}: failed to parse event constants")
    return {
        "count": count,
        "namedCount": len(by_name),
        "byName": dict(sorted(by_name.items())),
        "byBit": {str(k): by_bit[k] for k in sorted(by_bit)},
    }


def parse_progress_variables(root):
    """Parse the wGameProgressFlags block in ram/wram.asm.

    Labels that immediately precede another storage label (notably
    wPowerPlantCurScript overloading wRoute7GateCurScript) are represented as
    aliases at the same byte offset.
    """
    path = Path(root) / "ram" / "wram.asm"
    variables = {}
    inside = False
    offset = 0
    pending = []
    width = None
    for lineno, line in util.read_asm(path):
        s = line.strip()
        if s.startswith("wGameProgressFlags::"):
            inside = True
            offset = 0
            pending = []
            continue
        if not inside:
            continue
        if s.startswith("wGameProgressFlagsEnd::"):
            width = offset
            break
        m = GLOBAL_LABEL_RE.match(s)
        if m:
            name, rest = m.group(1), (m.group(2) or "").strip()
            if rest.lower() == "db":
                for alias in pending:
                    if alias.endswith("CurScript"):
                        variables[alias] = {
                            "offset": offset,
                            "line": lineno,
                            "aliasOf": name,
                        }
                pending = []
                if name.endswith("CurScript"):
                    variables[name] = {"offset": offset, "line": lineno, "aliasOf": None}
                offset += 1
            elif not rest:
                pending.append(name)
            else:
                pending = []
            continue
        m = DS_RE.match(s)
        if m:
            amount = eval_expr(m.group(1), {})
            if amount is None:
                util.die(f"{path}:{lineno}: unsupported ds expression {m.group(1)!r}")
            offset += amount
            pending = []
    if width is None:
        util.die(f"{path}: wGameProgressFlagsEnd not found")
    return {
        "byteWidth": width,
        "variables": dict(sorted(variables.items(), key=lambda kv: (kv[1]["offset"], kv[0]))),
        "storageCount": len({v["offset"] for v in variables.values()}),
        "labelCount": len(variables),
    }


def parse_script_tables(root):
    """Parse def_script_pointers/dw_const tables in scripts/*.asm."""
    constants = {}
    tables = {}
    diagnostics = []
    for path in sorted((Path(root) / "scripts").glob("*.asm")):
        current_label = None
        active_table = None
        value = None
        for lineno, line in util.read_asm(path):
            s = line.strip()
            if not s:
                continue
            m = GLOBAL_LABEL_RE.match(s)
            if m:
                new_label = m.group(1)
                if active_table is not None and new_label != active_table:
                    active_table = None
                    value = None
                current_label = new_label
                continue
            if s == "def_script_pointers":
                active_table = current_label
                value = 0
                if active_table not in tables:
                    tables[active_table] = {
                        "file": relpath(root, path),
                        "entries": [],
                    }
                continue
            # Text pointer tables also use dw_const (TEXT_* constants), but
            # they are not script states.  Ending capture here is essential;
            # otherwise every following text entry looks like another script
            # state and massively inflates the table domain.
            if re.match(r"def_\w+", s) or re.match(r"const_def\b", s):
                active_table = None
                value = None
                continue
            m = DW_CONST_RE.match(s)
            if m and active_table is not None and value is not None:
                target = m.group(1).strip()
                symbol = m.group(2).strip()
                if symbol in constants and constants[symbol] != value:
                    diagnostics.append(
                        f"{relpath(root, path)}:{lineno}: duplicate conflicting constant {symbol}"
                    )
                constants[symbol] = value
                tables[active_table]["entries"].append({
                    "index": value,
                    "target": target,
                    "symbol": symbol,
                    "file": relpath(root, path),
                    "line": lineno,
                })
                value += 1
    # A few Yellow tables are hand-written raw `dw` tables with no
    # def_script_pointers/dw_const ordinal machinery (notably CeladonCity).
    # They still define the physical domain, so capture contiguous raw entries
    # when no ordinary table was found.  Their synthetic symbols are marked as
    # such because no SCRIPT_* constant exists in the source.
    for path in sorted((Path(root) / "scripts").glob("*.asm")):
        rows = list(util.read_asm(path))
        for index, (_, line) in enumerate(rows):
            s = line.strip()
            m = GLOBAL_LABEL_RE.match(s)
            if not m or not m.group(1).endswith("_ScriptPointers"):
                continue
            table_name = m.group(1)
            if table_name in tables and tables[table_name]["entries"]:
                continue
            entries = []
            ordinal = 0
            for lookahead in range(index + 1, len(rows)):
                entry_line_no, entry_line = rows[lookahead]
                entry_s = entry_line.strip()
                if not entry_s:
                    continue
                if entry_s == "def_script_pointers":
                    break
                raw = re.match(r"dw\s+([A-Za-z_]\w*)\s*$", entry_s)
                if not raw:
                    break
                entries.append({
                    "index": ordinal,
                    "target": raw.group(1),
                    "symbol": f"SYNTHETIC_{table_name[:-len('_ScriptPointers')].upper()}_SCRIPT_{ordinal}",
                    "file": relpath(root, path),
                    "line": entry_line_no,
                    "synthetic": True,
                })
                ordinal += 1
            if entries:
                tables[table_name] = {
                    "file": relpath(root, path),
                    "entries": entries,
                    "rawDwTable": True,
                }

    if diagnostics:
        util.die("; ".join(diagnostics[:5]))
    return constants, tables


def iter_asm_files(root):
    """Yield gameplay-relevant assembly files.

    The pret trees contain well over a thousand audio assembly files.  Those
    dominate scan time and cannot write progression state, so restrict the
    semantic scan to the code directories where overworld/script behavior
    lives.  Data tables under data/events are small and may matter to later
    object/hidden-item extraction, but music/audio remains excluded.
    """
    root = Path(root)
    for subdir in ("scripts", "engine", "home", "data/events"):
        base = root / subdir
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for filename in sorted(filenames):
                if filename.endswith(".asm"):
                    yield Path(dirpath) / filename


def normalize_instruction(text):
    """Remove a leading global/local label when it shares a line with code."""
    s = text.strip()
    for regex in (GLOBAL_LABEL_RE, LOCAL_LABEL_RE):
        m = regex.match(s)
        if m:
            rest = m.group(2) or ""
            return rest.strip()
    return s


def scan_file(root, path, symbols, variables=None):
    rows = []
    scope = None
    for lineno, raw in util.read_asm(path):
        stripped = raw.strip()
        label = None
        is_local_label = False
        instruction = stripped
        m = GLOBAL_LABEL_RE.match(stripped)
        if m:
            label = m.group(1)
            scope = label
            instruction = (m.group(2) or "").strip()
        else:
            lm = LOCAL_LABEL_RE.match(stripped)
            if lm:
                is_local_label = True
                label = lm.group(1)
                instruction = (lm.group(2) or "").strip()
        rows.append({
            "line": lineno,
            "text": stripped,
            "instruction": instruction,
            "scope": scope,
            "label": label,
            "isLocalLabel": is_local_label,
        })

    writes = []
    effects = []
    checks = []
    calls = []
    macro_sites = []
    flow_guards = []

    offset_to_variable = {}
    if variables:
        for name, info in variables.items():
            # Prefer the real storage label over alias labels such as
            # wPowerPlantCurScript when several names share an offset.
            if info["offset"] not in offset_to_variable or not info.get("aliasOf"):
                offset_to_variable[info["offset"]] = name
    hl_offset = None
    targeted = targeted_local_labels(rows)
    untargeted_locals = {
        row["label"] for row in rows
        if row["label"] and row["isLocalLabel"] and row["label"] not in targeted
    }

    for index, row in enumerate(rows):
        s = row["instruction"]
        if not s:
            continue
        scope = row["scope"]
        file_rel = relpath(root, path)

        # Track simple contiguous indirect writes.  HallOfFame uses
        #   ld hl, wLoreleisRoomCurScript
        #   ld [hli], a
        #   ld [hli], a
        #   ld [hl], a
        # which a direct-symbol scan cannot see.
        hl_assign = re.match(r"ld\s+hl\s*,\s*(w\w+CurScript)\s*$", s, re.IGNORECASE)
        if hl_assign and variables and hl_assign.group(1) in variables:
            hl_offset = variables[hl_assign.group(1)]["offset"]
        elif re.match(r"ld\s+hl\s*,", s, re.IGNORECASE):
            hl_offset = None

        indirect = re.match(r"ld\s+\[(hli|hl)\]\s*,\s*a\s*$", s, re.IGNORECASE)
        if indirect and hl_offset is not None:
            variable = offset_to_variable.get(hl_offset)
            if variable:
                value, value_expr, confidence = infer_a_value(rows, index, symbols)
                writes.append({
                    "variable": variable,
                    "value": value,
                    "valueExpr": value_expr,
                    "confidence": confidence,
                    "scope": scope,
                    "file": file_rel,
                    "line": row["line"],
                    "indirect": indirect.group(1).lower(),
                })
            if indirect.group(1).lower() == "hli":
                hl_offset += 1

        wm = CURSCRIPT_WRITE_RE.match(s)
        if wm:
            variable = wm.group(1)
            value, value_expr, confidence = infer_a_value(rows, index, symbols)
            write_kind = "direct"
            for prior in range(index - 1, max(-1, index - 5), -1):
                prior_instruction = rows[prior]["instruction"].strip()
                if not prior_instruction:
                    continue
                if re.fullmatch(r"call\s+ExecuteCurMapScriptInTable", prior_instruction, re.IGNORECASE):
                    write_kind = "dispatcher-sync"
                    confidence = "dispatcher-copy"
                    value = None
                    value_expr = "[wCurMapScript]"
                break
            writes.append({
                "variable": variable,
                "value": value,
                "valueExpr": value_expr,
                "confidence": confidence,
                "scope": scope,
                "file": file_rel,
                "line": row["line"],
                "writeKind": write_kind,
                "trailingSetBits": extract_trailing_set_bits(rows, index, symbols, untargeted_locals=untargeted_locals),
            })

        # Most calls and macros that load HL invalidate the simple contiguous
        # tracker.  EventFlagAddress in particular loads an event byte into hl.
        if (
            re.match(r"(?:call|callfar|homecall|farcall|predef|predef_jump)\b", s, re.IGNORECASE)
            or re.match(r"EventFlagAddress\b", s)
        ):
            hl_offset = None

        first = s.split(None, 1)[0] if s.split(None, 1) else ""
        rest = s[len(first):].strip()
        args = util.split_args(rest) if rest else []

        for effect in parse_event_effect(first, args, symbols):
            effect.update({"scope": scope, "file": file_rel, "line": row["line"]})
            effects.append(effect)
        for check in parse_event_check(first, args, symbols):
            check.update({"scope": scope, "file": file_rel, "line": row["line"]})
            checks.append(check)
        flow_guard = parse_flow_guard(first, args, rows, index, symbols)
        if flow_guard:
            flow_guard.update({"scope": scope, "file": file_rel, "line": row["line"]})
            flow_guards.append(flow_guard)
        if first.startswith(("Check", "SetEvent", "ResetEvent", "AdjustEventBit")):
            macro_sites.append({
                "macro": first,
                "args": args,
                "scope": scope,
                "file": file_rel,
                "line": row["line"],
            })

        target = parse_call_target(s)
        if target:
            calls.append({
                "caller": scope,
                "target": target,
                "kind": first,
                "file": file_rel,
                "line": row["line"],
            })

    return rows, writes, effects, checks, calls, macro_sites, flow_guards


def parse_flow_guard(first, args, rows, check_index, symbols):
    """Extract a simple dominating fallthrough guard after an event check.

    Ordinary CheckEvent-style macros produce Z when the tested event is clear.
    Therefore `ret z` means the fallthrough requires the event to be set,
    while `ret nz` requires it to be clear.  A conditional tail-jump to a
    global label is treated the same way because it leaves the current script
    path.  Local branches are deliberately not modeled here: they require a
    real CFG and merge analysis.

    The guard is only advertised through the next local/global label.  That
    avoids silently treating code entered through another branch target as if
    it were dominated by this check.
    """
    simple_checks = CHECK_ONE_MACROS | {
        "CheckEventAfterBranchReuseA",
        "CheckEventAfterBranchReuseHL",
        "CheckAndSetEvent",
        "CheckAndResetEvent",
        "CheckAndSetEventA",
        "CheckAndResetEventA",
    }
    if first not in simple_checks or len(args) != 1 or not args[0].startswith("EVENT_"):
        return None

    branch_index = None
    branch = None
    for lookahead in range(check_index + 1, min(len(rows), check_index + 4)):
        instruction = rows[lookahead]["instruction"].strip()
        if not instruction:
            continue
        compact = re.sub(r"\s+", " ", instruction)
        if re.match(r"(?:ret|jp|jr)\b", compact, re.IGNORECASE):
            branch_index = lookahead
            branch = compact
        # Any other instruction may consume or alter flags.  Be strict rather
        # than guessing; nearly all intended idioms branch immediately.
        break
    if branch_index is None or branch is None:
        return None

    required = None
    mechanism = None
    if re.fullmatch(r"ret\s+z", branch, re.IGNORECASE):
        required = True
        mechanism = "ret z"
    elif re.fullmatch(r"ret\s+nz", branch, re.IGNORECASE):
        required = False
        mechanism = "ret nz"
    else:
        m = re.match(r"(jp|jr)\s+(z|nz)\s*,\s*([A-Za-z_]\w*)\s*$", branch, re.IGNORECASE)
        if m:
            # Only global targets are unambiguous tail-calls out of this local
            # script path.  Local .labels stay inside the same control-flow
            # region and require CFG merge analysis.
            required = (m.group(2).lower() == "z")
            mechanism = f"{m.group(1)} {m.group(2).lower()}, {m.group(3)}"
    if required is None:
        return None

    end_line = rows[-1]["line"] + 1
    for lookahead in range(branch_index + 1, len(rows)):
        if rows[lookahead]["label"]:
            end_line = rows[lookahead]["line"]
            break
    return {
        "event": args[0],
        "bit": eval_expr(args[0], symbols),
        "required": required,
        "mechanism": mechanism,
        "branchLine": rows[branch_index]["line"],
        "endLine": end_line,
    }


def infer_a_value(rows, write_index, symbols, max_distance=40):
    """Infer the most recent straightforward constant assignment to A.

    This is intentionally local and conservative.  Branching merges are not
    solved; if a label is crossed before a unique assignment is found, the
    value is reported as unknown and the caller can fall back to the table
    domain.
    """
    for k in range(write_index - 1, max(-1, write_index - max_distance - 1), -1):
        row = rows[k]
        if row["label"]:
            return None, None, "unknown-crossed-label"
        s = row["instruction"]
        if not s:
            continue
        compact = re.sub(r"\s+", " ", s.strip())
        if re.fullmatch(r"xor\s+a", compact, re.IGNORECASE):
            return 0, "xor a", "exact"
        m = re.match(r"ld\s+a\s*,\s*(.+)$", compact, re.IGNORECASE)
        if m:
            expr = m.group(1).strip()
            if expr.startswith("["):
                return None, expr, "dynamic-memory"
            value = eval_expr(expr, symbols)
            if value is not None:
                return value & 0xFF, expr, "exact"
            return None, expr, "unresolved-expression"
        if re.match(r"ldh\s+a\s*,", compact, re.IGNORECASE):
            return None, compact, "dynamic-memory"
        if A_CLOBBER_RE.match(compact):
            return None, compact, "clobbered"
        # An unconditional control-flow transfer immediately before the write
        # means the backwards fallthrough path is not a real path.  Conditional
        # branches are neutral with respect to A, so they may be crossed.
        if re.match(r"(?:jp|jr)\s+[^,\s]+\s*$", compact, re.IGNORECASE):
            return None, compact, "crossed-unconditional-branch"
    return None, None, "not-found"


def parse_event_effect(first, args, symbols):
    if not args:
        return []
    out = []
    if first.lower() == "trainer" and args[0].startswith("EVENT_"):
        # Trainer headers do not set their event inline.  EndTrainerBattle
        # reads the header's first field and passes it to FlagActionPredef
        # after a victory, so the first trainer macro argument is a dynamic
        # but statically known set-site.
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "set", "macro": "trainer-header"})
    if first in SET_ONE_MACROS:
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "set", "macro": first})
    elif first in RESET_ONE_MACROS:
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "reset", "macro": first})
    elif first in {"SetEvents", "ResetEvents"}:
        op = "set" if first == "SetEvents" else "reset"
        for arg in args:
            if arg.startswith("EVENT_"):
                out.append({"event": arg, "bit": eval_expr(arg, symbols), "op": op, "macro": first})
    elif first in {"CheckAndSetEvent", "CheckAndSetEventA"}:
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "set", "macro": first})
    elif first in {"CheckAndResetEvent", "CheckAndResetEventA"}:
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "reset", "macro": first})
    elif first in {"SetEventRange", "ResetEventRange"} and len(args) >= 2:
        start_expr, end_expr = args[0], args[1]
        start = eval_expr(start_expr, symbols)
        end = eval_expr(end_expr, symbols)
        op = "set" if first == "SetEventRange" else "reset"
        if start is not None and end is not None and end >= start and end - start < 512:
            inverse = {v: k for k, v in symbols.items() if k.startswith("EVENT_")}
            for bit in range(start, end + 1):
                out.append({
                    "event": inverse.get(bit),
                    "bit": bit,
                    "op": op,
                    "macro": first,
                    "range": [start_expr, end_expr],
                })
        else:
            out.append({
                "event": None,
                "bit": None,
                "op": op,
                "macro": first,
                "range": [start_expr, end_expr],
            })
    elif first == "AdjustEventBit" and args:
        # Cinnabar Gym computes an offset from a base trainer/gate event.  The
        # exact bit is dynamic, but the base range is definitely mutable.
        out.append({"event": args[0], "bit": eval_expr(args[0], symbols), "op": "dynamic", "macro": first})
    return out


def parse_event_check(first, args, symbols):
    if not args:
        return []
    events = []
    kind = None
    if first in CHECK_ONE_MACROS or first in {
        "CheckEventAfterBranchReuseA",
        "CheckEventAfterBranchReuseHL",
    }:
        events = [args[0]]
        kind = "single"
    elif first in {"CheckAndSetEvent", "CheckAndResetEvent", "CheckAndSetEventA", "CheckAndResetEventA"}:
        events = [args[0]]
        kind = "check-and-mutate"
    elif first == "CheckBothEventsSet":
        events = args[:2]
        kind = "both"
    elif first == "CheckEitherEventSet":
        events = args[:2]
        kind = "either"
    if not kind:
        return []
    return [{
        "events": events,
        "bits": [eval_expr(event, symbols) for event in events],
        "kind": kind,
        "macro": first,
    }]


def parse_call_target(s):
    compact = re.sub(r"\s+", " ", s.strip())
    m = re.match(
        r"(?:call|jp)(?:\s+(?:z|nz|c|nc)\s*,)?\s*([A-Za-z_]\w*)\s*$",
        compact,
        re.IGNORECASE,
    )
    if m:
        return m.group(1)
    m = re.match(
        r"(?:callfar|homecall|farcall)\s+([A-Za-z_]\w*)\s*$",
        compact,
        re.IGNORECASE,
    )
    if m:
        return m.group(1)
    return None


def scan_sources(root, symbols, variables=None):
    all_rows = {}
    writes = []
    effects = []
    checks = []
    calls = []
    macro_sites = []
    flow_guards = []
    scopes = {}
    function_text = defaultdict(list)
    for path in iter_asm_files(root):
        rows, file_writes, file_effects, file_checks, file_calls, file_macros, file_guards = scan_file(root, path, symbols, variables)
        file_rel = relpath(root, path)
        all_rows[file_rel] = rows
        writes.extend(file_writes)
        effects.extend(file_effects)
        checks.extend(file_checks)
        calls.extend(file_calls)
        macro_sites.extend(file_macros)
        flow_guards.extend(file_guards)
        for row in rows:
            if row["scope"]:
                function_text[row["scope"]].append(row["instruction"])
            if row["label"] and not row["isLocalLabel"]:
                scopes[row["label"]] = {"file": file_rel, "line": row["line"]}
    return {
        "rows": all_rows,
        "writes": writes,
        "eventEffects": effects,
        "eventChecks": checks,
        "calls": calls,
        "macroSites": macro_sites,
        "flowGuards": flow_guards,
        "scopes": scopes,
        "functionText": {k: "\n".join(v) for k, v in function_text.items()},
    }


def infer_helper_callsite_values(scan, symbols):
    """Infer values supplied in A to shared setter helper functions.

    Writes such as `ld [wSilphCo7FCurScript], a` inside `SilphCo7FSetCurScript`
    have no local constant.  Their meaningful values are at the helper's call
    or tail-jump sites.  Fallthrough predecessor labels are included because
    Reset/Set helper pairs often share the same physical write instruction.
    """
    row_indexes = {}
    untargeted_by_file = {}
    for file_rel, rows in scan["rows"].items():
        for index, row in enumerate(rows):
            row_indexes[(file_rel, row["line"])] = (rows, index)
        targeted = targeted_local_labels(rows)
        untargeted_by_file[file_rel] = {
            row["label"] for row in rows
            if row["label"] and row["isLocalLabel"] and row["label"] not in targeted
        }

    fallthroughs = build_scope_fallthroughs(scan)
    predecessors = defaultdict(set)
    for predecessor, successor in fallthroughs.items():
        predecessors[successor].add(predecessor)

    calls_by_target = defaultdict(list)
    for call in scan["calls"]:
        calls_by_target[call["target"]].append(call)

    def entry_scopes(scope):
        result = {scope} if scope else set()
        queue = deque([scope] if scope else [])
        while queue:
            current = queue.popleft()
            for predecessor in predecessors.get(current, ()):
                if predecessor not in result:
                    result.add(predecessor)
                    queue.append(predecessor)
        return result

    for write in scan["writes"]:
        if write.get("value") is not None or not write.get("scope"):
            continue
        values = []
        seen_values = set()
        for entry_scope in sorted(entry_scopes(write["scope"])):
            for call in calls_by_target.get(entry_scope, ()):
                location = row_indexes.get((call["file"], call["line"]))
                if not location:
                    continue
                rows, index = location
                value, expr, confidence = infer_a_value(rows, index, symbols)
                key = (value, expr, call["caller"], call["file"], call["line"])
                if value is not None and key not in seen_values:
                    seen_values.add(key)
                    values.append({
                        "value": value,
                        "expr": expr,
                        "confidence": confidence,
                        "caller": call["caller"],
                        "file": call["file"],
                        "line": call["line"],
                        # Bits set in the caller's straight-line run up to the
                        # tail-call are executed whenever this particular
                        # value is written, so they label only this value's
                        # edges rather than all edges of the shared helper.
                        "trailingSetBits": extract_trailing_set_bits(
                            rows, index, symbols,
                            untargeted_locals=untargeted_by_file.get(call["file"], set()),
                        ),
                    })
        if values:
            write["possibleValues"] = values
            write["confidence"] += "+callsite-values"
    return scan["writes"]


MEMORY_REF_RE = re.compile(r"^\[(w\w+)\]$")


def targeted_local_labels(rows):
    """Local (.foo) labels used as control-flow targets anywhere in the file.

    Labels never targeted by a jump/branch/call are purely cosmetic: control
    can only reach them by falling through, so walking backwards across them
    cannot miss a bypass entry point.
    """
    targeted = set()
    for row in rows:
        compact = re.sub(r"\s+", " ", row["instruction"].strip())
        for operand in re.findall(r"(?:jp|jr|call)(?:\s+\w+)?\s*,?\s*(\.\w+)", compact, re.IGNORECASE):
            targeted.add(operand)
    return targeted


def extract_trailing_set_bits(rows, write_index, symbols, max_distance=40, untargeted_locals=None):
    """Collect event bits provably set on every execution that reaches a write.

    Walks backwards from the write through its straight-line instruction run.
    A SetEvent-family macro in the run was necessarily executed by every
    control path that reaches the write, provided the run contains no labels
    and no unconditional control-flow transfer:

    - A label terminates the run because a jump could target it, entering the
      run below the bit-setting instruction.  Local labels that no control-
      flow instruction targets anywhere in the file are exempted: control can
      only reach them by falling through, so they cannot be bypass entries.
    - An unconditional jump/return terminates the run because fall-through
      control does not pass it.
    - Conditional branches do NOT terminate the run: they cannot bypass a
      collected bit while still reaching the write, because leaving and
      re-entering the run would require a targeted label inside it.

    Bits set inside called helper functions are not attributed (conservative:
    fewer claimed bits only weakens the resulting upper bound, never
    strengthens it).
    """
    if untargeted_locals is None:
        untargeted_locals = set()
    bits = []
    seen = set()
    for k in range(write_index - 1, max(-1, write_index - max_distance - 1), -1):
        row = rows[k]
        if row["label"]:
            if not (row["isLocalLabel"] and row["label"] in untargeted_locals):
                break
        compact = re.sub(r"\s+", " ", row["instruction"].strip())
        if not compact:
            continue
        if re.match(r"(?:jp|jr)\s+[^,\s]+\s*$", compact, re.IGNORECASE):
            break
        if re.fullmatch(r"ret", compact, re.IGNORECASE):
            break
        if re.match(r"(?:jp|jr)\s+hl\s*$", compact, re.IGNORECASE):
            break
        first = compact.split(None, 1)[0] if compact.split(None, 1) else ""
        rest = compact[len(first):].strip()
        args = util.split_args(rest) if rest else []
        for effect in parse_event_effect(first, args, symbols):
            if effect["op"] == "set" and effect.get("bit") is not None and effect["bit"] not in seen:
                seen.add(effect["bit"])
                bits.append({"bit": effect["bit"], "event": effect.get("event")})
    return bits


def resolve_memory_copy_writes(scan, symbols):
    """Resolve dynamic-memory writes through one level of copying.

    Two patterns appear in the disassembly:

    - `ld a, [wCurMapScript]` copies the trainer engine's working value into a
      persistent byte (e.g. PowerPlantInitBattleScript after TalkToTrainer).
      These values are produced by the engine increments/resets that the
      synthetic trainer edges already model, so the write is reclassified as
      an engine copy instead of falling back to the whole table domain.
    - `ld a, [wNextSafariZoneGateScript]` copies a dedicated staging byte that
      is itself only ever written with constants.  The staging byte's constant
      writes are collected across all files and unioned into possibleValues.
    """
    row_indexes = {}
    memory_writes = defaultdict(list)
    for file_rel, rows in scan["rows"].items():
        for index, row in enumerate(rows):
            row_indexes[(file_rel, row["line"])] = (rows, index)
            instruction = re.sub(r"\s+", " ", row["instruction"].strip())
            match = re.match(r"ld\s+\[(w\w+)\]\s*,\s*a\s*$", instruction, re.IGNORECASE)
            if match:
                memory_writes[match.group(1)].append((rows, index, file_rel, row["line"]))

    resolved = {"engine-copy": 0, "memory-copy": 0, "unresolved": 0}
    for write in scan["writes"]:
        if write.get("value") is not None or write.get("possibleValues"):
            continue
        if write.get("writeKind") == "dispatcher-sync":
            continue
        ref = MEMORY_REF_RE.match(write.get("valueExpr") or "")
        if not ref:
            continue
        source = ref.group(1)
        if source == "wCurMapScript":
            write["writeKind"] = "engine-copy"
            write["confidence"] += "+engine-copy"
            resolved["engine-copy"] += 1
            continue
        values = []
        seen = set()
        for rows, index, file_rel, line in memory_writes.get(source, []):
            value, expr, confidence = infer_a_value(rows, index, symbols)
            if value is not None and (value, file_rel, line) not in seen:
                seen.add((value, file_rel, line))
                values.append({
                    "value": value,
                    "expr": expr,
                    "confidence": confidence,
                    "file": file_rel,
                    "line": line,
                    "via": source,
                })
        if values:
            write["possibleValues"] = values
            write["confidence"] += "+memory-copy-values"
            resolved["memory-copy"] += 1
        else:
            resolved["unresolved"] += 1
    return resolved


def table_for_variable(variable, tables):
    if not (variable.startswith("w") and variable.endswith("CurScript")):
        return None
    base = variable[1:-len("CurScript")]
    return f"{base}_ScriptPointers" if f"{base}_ScriptPointers" in tables else None


def build_scope_fallthroughs(scan):
    """Find global labels whose straight-line code falls into the next label.

    This intentionally models only the ordinary no-terminator case.  It is
    enough for setter idioms such as SetDefaultScript falling through to
    SetCurScript, while conditional branches do not suppress fallthrough.
    """
    fallthroughs = {}
    for rows in scan["rows"].values():
        positions = [
            (i, row["label"]) for i, row in enumerate(rows)
            if row["label"] and not row["isLocalLabel"]
        ]
        for pos_index, (start, label) in enumerate(positions):
            end = positions[pos_index + 1][0] if pos_index + 1 < len(positions) else len(rows)
            successor = positions[pos_index + 1][1] if pos_index + 1 < len(positions) else None
            falls = bool(successor)
            for row in rows[start + 1:end]:
                compact = re.sub(r"\s+", " ", row["instruction"].strip())
                if not compact:
                    continue
                if re.fullmatch(r"ret(?:\s*)", compact, re.IGNORECASE):
                    falls = False
                    break
                if re.match(r"(?:jp|jr)\s+[^,\s]+\s*$", compact, re.IGNORECASE):
                    falls = False
                    break
                if re.match(r"(?:jp|jr)\s+hl\s*$", compact, re.IGNORECASE):
                    falls = False
                    break
            if falls:
                fallthroughs[label] = successor
    return fallthroughs


def infer_transition_contexts(scan, tables):
    """Associate writes with script-table states using a conservative call graph."""
    target_entries = defaultdict(list)
    target_entry = {}
    for table_name, table in tables.items():
        for entry in table["entries"]:
            qualified = dict(entry)
            qualified["table"] = table_name
            target_entries[entry["target"]].append(qualified)
            target_entry[entry["target"]] = qualified

    callers = defaultdict(set)
    for call in scan["calls"]:
        if call["caller"]:
            callers[call["target"]].add(call["caller"])

    # If A falls through to B, callers of A are also callers of the code in B.
    # This is essential for Reset/SetScript helper pairs.  Iterate because a
    # short chain of such labels may exist.
    fallthroughs = build_scope_fallthroughs(scan)
    changed = True
    while changed:
        changed = False
        for predecessor, successor in fallthroughs.items():
            for caller in list(callers.get(predecessor, ())):
                if caller not in callers[successor]:
                    callers[successor].add(caller)
                    changed = True

    memo = {}

    def script_owners(scope, depth=0, seen=None):
        if scope is None or depth > 8:
            return set()
        if scope in memo:
            return memo[scope]
        seen = set() if seen is None else set(seen)
        if scope in seen:
            return set()
        seen.add(scope)
        if scope in target_entry:
            result = {scope}
        else:
            result = set()
        for caller in sorted(callers.get(scope, ())):
            result.update(script_owners(caller, depth + 1, seen))
        memo[scope] = result
        return result

    transitions = []
    diagnostics = defaultdict(int)
    for write_index, write in enumerate(scan["writes"]):
        variable = write["variable"]
        table_name = table_for_variable(variable, tables)
        owners = script_owners(write["scope"])
        contexts = []
        if table_name:
            for owner in sorted(owners):
                for entry in target_entries.get(owner, ()):
                    if entry["table"] == table_name:
                        contexts.append({"state": entry["index"], "symbol": entry["symbol"], "owner": owner})
        if not contexts:
            diagnostics["unknown-source-context"] += 1
        if write["value"] is None:
            diagnostics[f"value-{write['confidence']}"] += 1
        base = dict(write)
        base["id"] = write_index
        base["table"] = table_name
        base["sourceContexts"] = contexts
        transitions.append(base)
    return transitions, dict(diagnostics), target_entry


TRANSIENT_NAME_RE = re.compile(
    r"Moving|MoveObject|ObjectMoving|Walk|Battle|Exit|Enters|Enter|Follows|Followed|"
    r"Forced|Arrives|Leaves|Cleanup|Congratulations|Disappointed|ComeWithMe|ShowsPlayer|"
    r"Warp|Spinning|Machine|Facing|CatchTraining|PostBattle|AfterBattle|Defeated|"
    r"WouldYouLikeToJoin|AllowedToPass|ExitShip|HeyWait|NotSafe|TakesOtherFossil|"
    r"HideNPC|ResetEventsAndSave|OpenGate|GetOpponentText",
    re.IGNORECASE,
)
TRANSIENT_BODY_RE = re.compile(
    r"wSimulatedJoypadStates|BIT_SCRIPTED|wIsInBattle|\bMoveSprite\b|"
    r"StartSimulatingJoypadStates|\bDisplayTextID\b|\bPrintText\b|TalkToTrainer|"
    r"InitBattleEnemyParameters|EndTrainerBattle|BIT_WARP_FROM_CUR_SCRIPT|"
    r"wOpponentAfterWrongAnswer|\bYesNoChoice\b",
    re.IGNORECASE,
)
GENERIC_TRANSIENT_TARGETS = {
    "DisplayEnemyTrainerTextAndStartBattle",
    "StartTrainerBattle",
    "EndTrainerBattle",
}


ANIMATION_WAIT_RE = re.compile(
    r"BIT_SCRIPTED|wSimulatedJoypadStates|StartSimulatingJoypadStates",
    re.IGNORECASE,
)
CONDITIONAL_RET_RE = re.compile(r"^\s*ret\s+(?:z|nz|c|nc)\b", re.MULTILINE | re.IGNORECASE)
FREE_ROAM_GATE_RE = re.compile(r"CheckEvent|CheckCoords|CheckHideableObject|CheckTilePassable")
BYTE_WRITE_RE = re.compile(r"\[(?:w\w+CurScript|wCurMapScript)\]")
SCRIPT_SETTER_RE = re.compile(r"\b\w*Set(?:Cur)?Script\b")


def first_scene_action_position(body):
    """Position of the first scene action or byte advancement in a body."""
    positions = []
    for pattern in (TRANSIENT_BODY_RE, BYTE_WRITE_RE, SCRIPT_SETTER_RE):
        match = pattern.search(body)
        if match:
            positions.append(match.start())
    return min(positions) if positions else None


def classify_script_state(entry, function_text):
    """Heuristically classify whether a script index can describe a quiescent
    overworld control point — i.e. whether a save file can contain this byte
    value.

    The map script runs every overworld frame.  A state is quiescent when its
    scene is gated behind a trigger the player controls (stepping on a tile,
    using an object, setting an event in free-roam): until the trigger fires,
    the player roams freely and can save with the byte resting at this value.
    A state is transient when control never returns to free-roam while the
    byte holds it: ungated scenes that auto-chain, states that wait for
    scripted movement/animation to finish, and trainer-battle engine states.

    This is not a proof; it is used only for the separate heuristic count, not
    for the conservative byte-reachability upper bound.  Classification leans
    toward stable whenever evidence is ambiguous, so the heuristic count stays
    upper-leaning.
    """
    target = entry["target"]
    if target == "CheckFightingMapTrainers" or "Default" in target or "Noop" in target:
        return "stable", "default-or-noop"
    if target in GENERIC_TRANSIENT_TARGETS:
        return "transient", "generic-trainer-battle"
    body = function_text.get(target, "")
    if not body.strip():
        if TRANSIENT_NAME_RE.search(target):
            return "transient", "script-sequence-name"
        return "stable", "unknown-empty-body"
    # A state whose script waits on scripted movement/joypad simulation only
    # exists mid-scene: the player has no control while it holds this value.
    if ANIMATION_WAIT_RE.search(body):
        return "transient", "waits-for-scripted-scene"
    action_pos = first_scene_action_position(body)
    if action_pos is not None:
        prefix = body[:action_pos]
        if CONDITIONAL_RET_RE.search(prefix) or FREE_ROAM_GATE_RE.search(prefix):
            return "stable", "trigger-gated-free-roam"
        return "transient", "ungated-scene-or-advance"
    return "stable", "no-async-action-or-advance"


def summarize_model(model):
    transitions = model["transitions"]
    variables = model["progressVariables"]["variables"]
    tables = model["scriptTables"]

    def canonical_variable(name):
        info = variables.get(name, {})
        return info.get("aliasOf") or name

    grouped = defaultdict(list)
    for transition in transitions:
        grouped[canonical_variable(transition["variable"])].append(transition)

    per_variable = {}
    total_states = 1
    total_log10 = 0.0
    quiescent_states_total = 1
    quiescent_log10_total = 0.0
    function_text = model.get("functionText", {})
    canonical_names = sorted(name for name, info in variables.items() if not info.get("aliasOf"))
    for variable in canonical_names:
        own_transitions = grouped.get(variable, [])
        aliases = sorted(
            name for name, info in variables.items()
            if canonical_variable(name) == variable and name != variable
        )
        table_names = sorted({
            t.get("table") or table_for_variable(t["variable"], tables) or ""
            for t in own_transitions
        } | ({table_for_variable(variable, tables) or ""}))
        table_names = [name for name in table_names if name]
        table_entries = {
            name: tables.get(name, {}).get("entries", [])
            for name in table_names
        }
        all_entries = [entry for entries in table_entries.values() for entry in entries]

        graph = defaultdict(set)
        edge_instances = defaultdict(list)  # (source, dest) -> list of bit-label sets
        unknown_sources = 0
        unknown_values = 0
        dispatcher_writes = 0
        synthetic_trainer_edges = 0

        def record_edge(source, destination, bits):
            graph[source].add(destination)
            edge_instances[(source, destination)].append(frozenset(bits))

        for transition in own_transitions:
            if transition.get("writeKind") in {"dispatcher-sync", "engine-copy"}:
                # These writes only copy the trainer engine's working value
                # back to persistent storage.  They are not themselves
                # constant transitions; trainer-aware edges are synthesized
                # below instead.
                dispatcher_writes += 1
                continue
            transition_table = transition.get("table") or table_for_variable(transition["variable"], tables)
            entries = table_entries.get(transition_table, tables.get(transition_table, {}).get("entries", []))
            write_bits = {b["bit"] for b in transition.get("trailingSetBits", [])}
            # Guard-direction coupling: if every path to this write inside its
            # function is dominated by a positive CheckEvent requirement, the
            # transition can only fire while that bit is already set — so the
            # bit labels the edge exactly like a trailing-run set would.
            write_bits |= {
                guard["bit"] for guard in transition.get("guards", [])
                if guard.get("required") is True and guard.get("bit") is not None
            }
            dest_bits = {}
            if transition["value"] is not None:
                destinations = [transition["value"]]
                dest_bits[transition["value"]] = set(write_bits)
            elif transition.get("possibleValues"):
                destinations = sorted({v["value"] for v in transition["possibleValues"]})
                # Multiple call sites writing the same value label it with the
                # intersection of their bit sets: the write can fire through
                # the weaker call site, so only shared bits are guaranteed.
                for pv in transition["possibleValues"]:
                    bits = set(write_bits) | {b["bit"] for b in pv.get("trailingSetBits", [])}
                    if pv["value"] in dest_bits:
                        dest_bits[pv["value"]] &= bits
                    else:
                        dest_bits[pv["value"]] = bits
            else:
                unknown_values += 1
                # Conservative fallback: any numeric state in this write's own
                # script table.  This keeps the upper bound finite and explicit.
                destinations = [entry["index"] for entry in entries]
            sources = [c["state"] for c in transition["sourceContexts"]]
            if not sources:
                unknown_sources += 1
                sources = [None]
            for source in sources:
                for destination in destinations:
                    record_edge(source, destination, dest_bits.get(destination, ()))

        if dispatcher_writes:
            # Model the trainer system's three semantic increments/resets:
            # CheckFightingMapTrainers -> next index, DisplayEnemy.../StartBattle
            # -> next index, and generic EndTrainerBattle -> zero.  Custom
            # after-battle handlers are represented by their extracted writes.
            indexes = {entry["index"] for entry in all_entries}
            for entry in all_entries:
                target = entry["target"]
                index = entry["index"]
                if target in {"CheckFightingMapTrainers", "DisplayEnemyTrainerTextAndStartBattle", "StartTrainerBattle"}:
                    if index + 1 in indexes:
                        graph[index].add(index + 1)
                        edge_instances[(index, index + 1)].append(frozenset())
                        synthetic_trainer_edges += 1
                elif target == "EndTrainerBattle":
                    graph[index].add(0)
                    edge_instances[(index, 0)].append(frozenset())
                    synthetic_trainer_edges += 1

        reachable = {0}
        changed = True
        while changed:
            changed = False
            for source, destinations in graph.items():
                if source is None or source in reachable:
                    for destination in destinations:
                        if destination not in reachable:
                            reachable.add(destination)
                            changed = True
        declared = sorted({entry["index"] for entry in all_entries})
        count = len(reachable)
        total_states *= count
        total_log10 += math_log10(count)

        classifications = {}
        targets_by_index = defaultdict(list)
        for entry in all_entries:
            targets_by_index[entry["index"]].append(entry)
        for state in sorted(reachable):
            state_entries = targets_by_index.get(state, [])
            if not state_entries:
                classifications[str(state)] = {"class": "unknown", "reason": "no-table-entry"}
                continue
            # Aliased bytes can mean different things in different maps.  If
            # any meaning is potentially quiescent, retain it for this upper-
            # leaning heuristic rather than proving it away.
            results = [classify_script_state(entry, function_text) for entry in state_entries]
            if any(result[0] == "stable" for result in results):
                chosen = next(result for result in results if result[0] == "stable")
                classifications[str(state)] = {"class": chosen[0], "reason": chosen[1]}
            else:
                chosen = results[0]
                classifications[str(state)] = {"class": chosen[0], "reason": chosen[1]}
        quiescent = [
            state for state in sorted(reachable)
            if classifications[str(state)]["class"] != "transient"
        ]
        if not quiescent and 0 in reachable:
            quiescent = [0]
        quiescent_count = len(quiescent)
        quiescent_states_total *= quiescent_count
        quiescent_log10_total += math_log10(quiescent_count)

        # Edge labels for the coupling analysis.  Where several write
        # instances produce the same edge, intersect their bit sets: the edge
        # can fire through the weakest instance, so only shared bits are
        # guaranteed.  None-source (free-roam NPC/text) writes are expanded
        # into edges from every quiescent state when the coupling analysis
        # runs, which can only add paths and therefore weakens — never
        # strengthens — the required-bit claims.
        variable_edges = []
        for (source, destination), instances in sorted(
            edge_instances.items(), key=lambda item: (str(item[0][0]), item[0][1])
        ):
            shared = set.intersection(*[set(bits) for bits in instances]) if instances else set()
            variable_edges.append({
                "source": source,
                "destination": destination,
                "bits": sorted(shared),
            })

        per_variable[variable] = {
            "offset": variables[variable]["offset"],
            "aliases": aliases,
            "tables": table_names,
            "declaredStates": len(declared),
            "writes": len(own_transitions),
            "dispatcherSyncWrites": dispatcher_writes,
            "syntheticTrainerEdges": synthetic_trainer_edges,
            "unknownSourceWrites": unknown_sources,
            "unknownValueWrites": unknown_values,
            "reachableStates": sorted(reachable),
            "reachableStateCount": count,
            "stateClasses": classifications,
            "quiescentStates": quiescent,
            "quiescentStateCount": quiescent_count,
            "edges": variable_edges,
        }

    writable_bits = set()
    set_only = set()
    reset_only = set()
    both = set()
    dynamic = set()
    for effect in model["eventEffects"]:
        bit = effect.get("bit")
        if bit is None:
            continue
        if effect["op"] == "dynamic":
            dynamic.add(bit)
            writable_bits.add(bit)
        elif effect["op"] in {"set", "reset"}:
            writable_bits.add(bit)
    for bit in writable_bits:
        ops = {e["op"] for e in model["eventEffects"] if e.get("bit") == bit}
        if "set" in ops and "reset" in ops:
            both.add(bit)
        elif "set" in ops:
            set_only.add(bit)
        elif "reset" in ops:
            reset_only.add(bit)

    event_bits = len(writable_bits)
    auxiliary = model.get("auxiliaryProgressionBits", {})
    auxiliary_bits = (
        auxiliary.get("hiddenItems", 0)
        + auxiliary.get("hiddenCoins", 0)
        + auxiliary.get("cityMaps", 0)
    )
    # Reset-only bits can never become set in legitimate play (verified dead
    # leftovers), so they are fixed-clear even in the unconstrained baseline.
    total_bits = event_bits - len(reset_only) + auxiliary_bits
    upper_log10 = total_log10 + total_bits * math_log10(2)
    quiescent_coarse_log10 = quiescent_log10_total + total_bits * math_log10(2)
    # This function is defined later in the module; summarize_model is only
    # invoked after module loading completes, so late binding is intentional.
    event_constraints = analyze_event_constraints(model)
    guarded_quiescent_log10 = quiescent_log10_total + event_constraints["countLog10"]
    guarded_full_log10 = total_log10 + event_constraints["countLog10"]
    coupling = analyze_bit_byte_coupling(per_variable, set_only, total_bits)
    return {
        "variables": per_variable,
        "scriptStateProduct": str(total_states),
        "scriptStateProductLog10": total_log10,
        "quiescentScriptStateProduct": str(quiescent_states_total),
        "quiescentScriptStateProductLog10": quiescent_log10_total,
        "quiescentUpperBoundLog10": quiescent_coarse_log10,
        "quiescentUpperBoundScientific": scientific_from_log10(quiescent_coarse_log10),
        "auxiliaryIndependentBits": auxiliary_bits,
        "writableNamedEventBits": len(writable_bits),
        "setOnlyEventBits": len(set_only),
        "resetOnlyEventBits": len(reset_only),
        "setAndResetEventBits": len(both),
        "dynamicEventBits": len(dynamic),
        "eventConstraints": event_constraints,
        "guardedQuiescentUpperBoundLog10": guarded_quiescent_log10,
        "guardedQuiescentUpperBoundScientific": scientific_from_log10(guarded_quiescent_log10),
        "guardedFullUpperBoundLog10": guarded_full_log10,
        "guardedFullUpperBoundScientific": scientific_from_log10(guarded_full_log10),
        "bitByteCoupling": coupling,
        "coupledUpperBoundLog10": coupling["countLog10"],
        "coupledUpperBoundScientific": coupling["countScientific"],
        "coarseUpperBoundLog10": upper_log10,
        "coarseUpperBoundScientific": scientific_from_log10(upper_log10),
        "method": (
            "product of independently reachable CurScript states multiplied by "
            "2^(named event bits with at least one static write); guards, item/"
            "badge requirements, cross-variable couplings, mutually exclusive "
            "choices, object/hidden-item flags, and unmodeled dynamic writes are "
            "not enforced, so this is a coarse upper bound"
        ),
    }


def analyze_bit_byte_coupling(per_variable, set_only, total_bit_count):
    """Count joint script-byte/bit states exploiting mandatory-progression
    coupling.

    If a bit is set in the straight-line instruction run ending at a byte
    write, every execution of that transition sets the bit.  A bit is then
    *required* at a resting state v when every path from the initial state to
    v uses at least one transition carrying it — implemented as a removal
    test: delete all edges labeled with the bit and check whether v is still
    reachable from 0.

    Only globally set-only bits are used as labels: a bit with any reset can
    be cleared after the transition without moving the byte back, so it is
    never truly required.  The count

        sum over byte-value vectors x of 2^(n - |union of required bits|)

    upper-bounds the joint states because, for each byte vector, the required
    bits are pinned to 1 and all other bits are treated as free.  Optional
    bits dominate the exponent, so this remains an upper bound rather than an
    exact count.
    """
    import itertools

    per_variable_result = {}
    for variable, info in per_variable.items():
        quiescent = info["quiescentStates"]
        # Expand None-source (free-roam) writes into edges from every
        # quiescent state.  This overapproximates the path set, which weakens
        # dominance claims — the safe direction for an upper bound.
        edges = []
        for edge in info.get("edges", []):
            bits = [bit for bit in edge["bits"] if bit in set_only]
            if edge["source"] is None:
                for source in quiescent:
                    edges.append((source, edge["destination"], frozenset(bits)))
            else:
                edges.append((edge["source"], edge["destination"], frozenset(bits)))

        adjacency = defaultdict(list)
        labeled_bits = set()
        for source, destination, bits in edges:
            adjacency[source].append((destination, bits))
            labeled_bits.update(bits)

        def reachable_without(forbidden_bit):
            seen = {0}
            stack = [0]
            while stack:
                node = stack.pop()
                for destination, bits in adjacency.get(node, ()):
                    if forbidden_bit in bits:
                        continue
                    if destination not in seen:
                        seen.add(destination)
                        stack.append(destination)
            return seen

        requirements = {}
        for state in quiescent:
            required = set()
            for bit in sorted(labeled_bits):
                if state not in reachable_without(bit):
                    required.add(bit)
            requirements[state] = required
        per_variable_result[variable] = {
            "quiescentStates": quiescent,
            "requirements": {str(state): sorted(bits) for state, bits in requirements.items()},
            "labeledBits": len(labeled_bits),
        }

    # Enumeration over byte-value vectors.  Variables with a single quiescent
    # value pin their requirements into every term, so they are folded into a
    # base mask; only multi-value variables are enumerated.
    base_mask = 0
    multi = []
    for variable, result in per_variable_result.items():
        masks = []
        for state in result["quiescentStates"]:
            mask = 0
            for bit in result["requirements"][str(state)]:
                mask |= 1 << bit
            masks.append((state, mask))
        if len(masks) == 1:
            base_mask |= masks[0][1]
        else:
            multi.append((variable, masks))

    enumeration_space = 1
    for _variable, masks in multi:
        enumeration_space *= len(masks)
    coupled_count = 0
    if enumeration_space <= 20_000_000:
        for combination in itertools.product(*[masks for _variable, masks in multi]):
            mask = base_mask
            for _state, state_mask in combination:
                mask |= state_mask
            coupled_count += 1 << (total_bit_count - bin(mask).count("1"))
        exact_enumeration = True
    else:
        # Not expected for these games (multi-value variables are few and
        # small); fall back to the independent product rather than sampling.
        coupled_count = 0
        exact_enumeration = False

    required_bit_count = bin(base_mask).count("1")
    all_required = set()
    for result in per_variable_result.values():
        for bits in result["requirements"].values():
            all_required.update(bits)

    return {
        "variables": per_variable_result,
        "labeledBitsTotal": sum(result["labeledBits"] for result in per_variable_result.values()),
        "distinctRequiredBits": len(all_required),
        "multiValueVariables": len(multi),
        "enumerationSpace": enumeration_space,
        "exactEnumeration": exact_enumeration,
        "count": str(coupled_count) if exact_enumeration else None,
        "countLog10": log10_int(coupled_count) if exact_enumeration and coupled_count else None,
        "countScientific": scientific_int(coupled_count) if exact_enumeration and coupled_count else None,
        "method": (
            "sum over quiescent byte-value vectors of 2^(free bits minus "
            "bits proven mandatory at each byte value via straight-line "
            "trailing-run extraction and edge-removal dominance tests)"
        ),
    }


def math_log10(n):
    import math
    return math.log10(n) if n else float("-inf")


def scientific_from_log10(value):
    import math
    exponent = math.floor(value)
    mantissa = 10 ** (value - exponent)
    return f"{mantissa:.6g}e{exponent}"


def log10_int(value):
    if value <= 0:
        return float("-inf")
    digits = str(value)
    exponent = len(digits) - 1
    prefix = digits[:12]
    mantissa = int(prefix) / (10 ** (len(prefix) - 1))
    import math
    return exponent + math.log10(mantissa)


def scientific_int(value):
    digits = str(value)
    exponent = len(digits) - 1
    width = min(7, len(digits))
    mantissa = int(digits[:width]) / (10 ** (width - 1))
    return f"{mantissa:.6g}e{exponent}"


def implication_components(bits, edges, mutexes=()):
    adjacency = defaultdict(set)
    for child, parent in edges:
        adjacency[child].add(parent)
        adjacency[parent].add(child)
    for first, second in mutexes:
        adjacency[first].add(second)
        adjacency[second].add(first)
    unseen = set(bits)
    components = []
    while unseen:
        start = unseen.pop()
        component = {start}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            for other in adjacency.get(current, ()):
                if other in unseen:
                    unseen.remove(other)
                    component.add(other)
                    queue.append(other)
        components.append(component)
    return components


def count_component_bruteforce(component, edges, mutexes=()):
    ordered = sorted(component)
    index = {bit: i for i, bit in enumerate(ordered)}
    local_edges = [
        (index[child], index[parent])
        for child, parent in edges
        if child in index and parent in index
    ]
    local_mutexes = [
        (index[first], index[second])
        for first, second in mutexes
        if first in index and second in index
    ]
    count = 0
    for assignment in range(1 << len(ordered)):
        valid = True
        for child, parent in local_edges:
            if (assignment >> child) & 1 and not ((assignment >> parent) & 1):
                valid = False
                break
        if valid:
            for first, second in local_mutexes:
                if ((assignment >> first) & 1) and ((assignment >> second) & 1):
                    valid = False
                    break
        count += valid
    return count


class BinaryDecisionDiagram:
    """Small reduced ordered BDD implementation for exact constraint counting."""

    def __init__(self, variable_count):
        self.variable_count = variable_count
        self.nodes = [None, None]  # 0=false, 1=true; entries are (var, low, high)
        self.unique = {}
        self.and_memo = {}
        self.or_memo = {}
        self.not_memo = {}

    def mk(self, var, low, high):
        if low == high:
            return low
        key = (var, low, high)
        if key not in self.unique:
            self.unique[key] = len(self.nodes)
            self.nodes.append(key)
        return self.unique[key]

    def variable(self, var):
        return self.mk(var, 0, 1)

    def negate(self, node):
        if node == 0:
            return 1
        if node == 1:
            return 0
        if node in self.not_memo:
            return self.not_memo[node]
        var, low, high = self.nodes[node]
        result = self.mk(var, self.negate(low), self.negate(high))
        self.not_memo[node] = result
        return result

    def apply(self, op, left, right):
        if op == "and":
            if left == 0 or right == 0:
                return 0
            if left == 1:
                return right
            if right == 1:
                return left
            memo = self.and_memo
        else:
            if left == 1 or right == 1:
                return 1
            if left == 0:
                return right
            if right == 0:
                return left
            memo = self.or_memo
        if left == right:
            return left
        key = (op, min(left, right), max(left, right))
        if key in memo:
            return memo[key]
        left_var, left_low, left_high = self.nodes[left]
        right_var, right_low, right_high = self.nodes[right]
        if left_var < right_var:
            var = left_var
            low = self.apply(op, left_low, right)
            high = self.apply(op, left_high, right)
        elif right_var < left_var:
            var = right_var
            low = self.apply(op, left, right_low)
            high = self.apply(op, left, right_high)
        else:
            var = left_var
            low = self.apply(op, left_low, right_low)
            high = self.apply(op, left_high, right_high)
        result = self.mk(var, low, high)
        memo[key] = result
        return result

    def count(self, root):
        def count_at(node, level):
            if node == 0:
                return 0
            if node == 1:
                return 1 << (self.variable_count - level)
            var, low, high = self.nodes[node]
            skipped = 1 << (var - level)
            return skipped * (count_at(low, var + 1) + count_at(high, var + 1))
        return count_at(root, 0)


def count_component_bdd(component, edges, mutexes=()):
    # Put prerequisite/parent variables before dependents.  For implications
    # child -> parent, that ordering keeps the BDD close to a chain.
    depth_cache = {}

    def depth(bit, seen=None):
        if bit in depth_cache:
            return depth_cache[bit]
        seen = set() if seen is None else set(seen)
        if bit in seen:
            return 0
        seen.add(bit)
        parents = [parent for child, parent in edges if child == bit]
        result = 1 + max((depth(parent, seen) for parent in parents), default=-1)
        depth_cache[bit] = result
        return result

    ordered = sorted(component, key=lambda bit: (depth(bit), bit))
    remap = {bit: index for index, bit in enumerate(ordered)}
    manager = BinaryDecisionDiagram(len(ordered))
    root = 1
    for child, parent in edges:
        if child not in remap or parent not in remap:
            continue
        child_node = manager.variable(remap[child])
        parent_node = manager.variable(remap[parent])
        clause = manager.apply("or", manager.negate(child_node), parent_node)
        root = manager.apply("and", root, clause)
    for first, second in mutexes:
        if first not in remap or second not in remap:
            continue
        first_node = manager.variable(remap[first])
        second_node = manager.variable(remap[second])
        clause = manager.apply("or", manager.negate(first_node), manager.negate(second_node))
        root = manager.apply("and", root, clause)
    return manager.count(root), len(manager.nodes)


def strongly_connected(bits, edges):
    """Kosaraju SCCs, used to drop cyclic static-implication artifacts."""
    forward = defaultdict(set)
    reverse = defaultdict(set)
    for child, parent in edges:
        forward[child].add(parent)
        reverse[parent].add(child)
    seen = set()
    order = []

    def dfs1(start):
        stack = [(start, iter(sorted(forward.get(start, ()))))]
        seen.add(start)
        while stack:
            node, iterator = stack[-1]
            advanced = False
            for nxt in iterator:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, iter(sorted(forward.get(nxt, ())))))
                    advanced = True
                    break
            if not advanced:
                order.append(node)
                stack.pop()

    for bit in sorted(bits):
        if bit not in seen:
            dfs1(bit)

    components = []
    assigned = set()

    def dfs2(start):
        component = set()
        stack = [start]
        assigned.add(start)
        while stack:
            node = stack.pop()
            component.add(node)
            for nxt in reverse.get(node, ()):
                if nxt not in assigned:
                    assigned.add(nxt)
                    stack.append(nxt)
        return component

    for bit in reversed(order):
        if bit not in assigned:
            components.append(dfs2(bit))
    return components


def analyze_event_constraints(model):
    """Extract and count positive monotonic event implications.

    A constraint B -> A is only emitted when every statically known producer
    of B is guarded by A=true, and both events are set-only in the extracted
    facts.  Uncertain constraints are omitted, so the count remains an
    upper-bound refinement rather than a risky undercount.
    """
    effects = [effect for effect in model["eventEffects"] if effect.get("bit") is not None]
    ops = defaultdict(set)
    producers = defaultdict(list)
    for effect in effects:
        bit = effect["bit"]
        ops[bit].add(effect["op"])
        if effect["op"] == "set":
            producers[bit].append(effect)

    set_only = {bit for bit, bit_ops in ops.items() if bit_ops == {"set"}}
    implications = set()
    implication_evidence = []
    for child, child_producers in sorted(producers.items()):
        if child not in set_only or not child_producers:
            continue
        positive_requirements = [
            {
                guard["bit"] for guard in effect.get("guards", [])
                if guard.get("required") is True
                and guard.get("bit") in set_only
                and guard.get("bit") != child
            }
            for effect in child_producers
        ]
        common = set.intersection(*positive_requirements) if positive_requirements else set()
        for parent in sorted(common):
            implications.add((child, parent))
            implication_evidence.append({
                "child": child,
                "parent": parent,
                "childEvent": model["events"]["byBit"].get(str(child)),
                "parentEvent": model["events"]["byBit"].get(str(parent)),
                "producerCount": len(child_producers),
            })

    constrained_bits = set()
    for child, parent in implications:
        constrained_bits.add(child)
        constrained_bits.add(parent)

    cyclic_edges = set()
    if implications:
        for component in strongly_connected(constrained_bits, implications):
            if len(component) > 1:
                for edge in implications:
                    if edge[0] in component and edge[1] in component:
                        cyclic_edges.add(edge)
    acyclic_implications = implications - cyclic_edges

    # One-of-a-kind choice events can never be simultaneously set.  Pairs are
    # curated from single physical choices in the disassembly (see
    # MUTUAL_EXCLUSION_PAIRS) and applied per-game by constant name, so they
    # carry across versions even though bit numbering differs.
    mutexes = set()
    mutex_evidence = []
    for first_name, second_name, evidence in MUTUAL_EXCLUSION_PAIRS:
        first = model["events"]["byName"].get(first_name)
        second = model["events"]["byName"].get(second_name)
        if first is None or second is None:
            continue
        pair = (min(first, second), max(first, second))
        mutexes.add(pair)
        mutex_evidence.append({
            "first": first,
            "second": second,
            "firstEvent": first_name,
            "secondEvent": second_name,
            "evidence": evidence,
        })

    # Bits whose only extracted writes are resets can never become set in
    # legitimate play, so they are fixed-clear rather than free.  In practice
    # these are vestigial development leftovers (e.g. EVENT_1B8/EVENT_1BF/
    # EVENT_67F, reset when entering Celadon City but never set or even
    # checked anywhere in the disassembly).
    reset_only_bits = {bit for bit, bit_ops in ops.items() if bit_ops == {"reset"}}
    all_writable = set(ops) - reset_only_bits
    edge_bits = set()
    for child, parent in acyclic_implications:
        edge_bits.add(child)
        edge_bits.add(parent)
    for first, second in mutexes:
        edge_bits.add(first)
        edge_bits.add(second)
    isolated = all_writable - edge_bits
    components = implication_components(edge_bits, acyclic_implications, mutexes)

    exact_count = 1 << len(isolated)
    component_info = []
    bdd_nodes = 0
    brute_forced = 0
    for component in components:
        size = len(component)
        if size <= 22:
            count = count_component_bruteforce(component, acyclic_implications, mutexes)
            brute_forced += 1
            nodes = 0
        else:
            count, nodes = count_component_bdd(component, acyclic_implications, mutexes)
            bdd_nodes += nodes
        exact_count *= count
        component_info.append({"size": size, "count": str(count)})

    # Additional saved one-bit progression arrays outside wEventFlags.  Each
    # hidden item/coin is a one-time pickup and each town flag is set on first
    # visit; in the endgame any subset of these can have been collected, so
    # they contribute independent free bits.  Access gating does not constrain
    # the final-state assignments, so treating them as independent is exact
    # for items/coins and upper-leaning for towns (visiting order exists but
    # any subset remainable unvisited is reachable).
    auxiliary = model.get("auxiliaryProgressionBits", {})
    auxiliary_bits = (
        auxiliary.get("hiddenItems", 0)
        + auxiliary.get("hiddenCoins", 0)
        + auxiliary.get("cityMaps", 0)
    )
    exact_count <<= auxiliary_bits

    return {
        "positiveImplications": len(acyclic_implications),
        "candidateImplications": len(implications),
        "cyclicImplicationsDropped": len(cyclic_edges),
        "implications": implication_evidence,
        "mutualExclusions": mutex_evidence,
        "fixedClearResetOnlyBits": len(reset_only_bits),
        "isolatedWritableBits": len(isolated),
        "auxiliaryIndependentBits": auxiliary_bits,
        "auxiliaryDetail": {
            "hiddenItems": auxiliary.get("hiddenItems", 0),
            "hiddenCoins": auxiliary.get("hiddenCoins", 0),
            "cityMaps": auxiliary.get("cityMaps", 0),
        },
        "components": component_info,
        "bruteForcedComponents": brute_forced,
        "bddNodes": bdd_nodes,
        "count": str(exact_count),
        "countLog10": log10_int(exact_count),
        "countScientific": scientific_int(exact_count),
        "method": (
            "exact count of writable event-bit assignments satisfying the "
            "positive monotonic implications that could be proven from simple "
            "dominating source guards plus curated mutually-exclusive choice "
            "pairs, multiplied by the independent hidden-item/coin/town flag "
            "bits; uncertain/cyclic implications are dropped"
        ),
    }


def attach_flow_guards(scan):
    """Attach same-function dominating guard facts to effects and writes."""
    by_context = defaultdict(list)
    for guard in scan["flowGuards"]:
        by_context[(guard["file"], guard["scope"])].append(guard)

    def applicable(site):
        result = []
        for guard in by_context.get((site["file"], site.get("scope")), ()):
            if guard["branchLine"] < site["line"] < guard["endLine"]:
                result.append({
                    "event": guard["event"],
                    "bit": guard["bit"],
                    "required": guard["required"],
                    "mechanism": guard["mechanism"],
                    "line": guard["line"],
                })
        return result

    for collection_name in ("writes", "eventEffects"):
        for site in scan[collection_name]:
            guards = applicable(site)
            if guards:
                site["guards"] = guards


def annotate_dynamic_event_mechanisms(scan, symbols):
    """Add synthetic write effects for dynamic indexed flag-write mechanisms.

    Two mechanism families write event bits through computed indexing rather
    than literal event macro arguments, so the static macro scan cannot see
    the actual bits:

    - The Cinnabar gym quiz computes a gate index in hGymGateIndex and uses
      AdjustEventBit EVENT_CINNABAR_GYM_GATE0_UNLOCKED arithmetic plus
      CinnabarGymGateFlagAction/FLAG_SET to unlock one of the contiguous gate
      bits (engine/events/hidden_events/cinnabar_gym_quiz.asm).
    - The Route 23 guards compute a badge index in wWhichBadge and use
      EventFlagAddress hl, EVENT_PASSED_CASCADEBADGE_CHECK plus
      FlagActionPredef/FLAG_SET to mark one of the contiguous PASSED_*BADGE_CHECK
      bits (scripts/Route23.asm).

    The annotations are gated on both the constant family and the mechanism
    being present in the scanned sources, so they apply only where the
    disassembly actually exhibits the mechanism.
    """
    effects = scan["eventEffects"]
    added = []

    def add(bit, name, mechanism, evidence_file):
        effects.append({
            "event": name,
            "bit": bit,
            "op": "set",
            "macro": "dynamic-mechanism",
            "mechanism": mechanism,
            "scope": mechanism,
            "file": evidence_file,
            "line": 0,
        })
        added.append(bit)

    has_quiz = any(
        site["macro"] == "AdjustEventBit"
        and site["args"]
        and "CINNABAR_GYM_GATE0" in site["args"][0]
        for site in scan["macroSites"]
    )
    if has_quiz:
        gate_bits = sorted(
            (bit, name) for name, bit in symbols.items()
            if re.fullmatch(r"EVENT_CINNABAR_GYM_GATE\d+_UNLOCKED", name)
        )
        for bit, name in gate_bits:
            add(bit, name, "cinnabar-gym-quiz-gate", "engine/events/hidden_events/cinnabar_gym_quiz.asm")

    has_badge_write = any(
        re.search(r"EventFlagAddress\s+\w+,\s*EVENT_PASSED_CASCADEBADGE_CHECK", row["instruction"])
        for rows in scan["rows"].values()
        for row in rows
    )
    if has_badge_write:
        badge_bits = sorted(
            (bit, name) for name, bit in symbols.items()
            if re.fullmatch(r"EVENT_PASSED_\w+BADGE_CHECK", name)
        )
        for bit, name in badge_bits:
            add(bit, name, "route23-badge-check", "scripts/Route23.asm")
    return added


def parse_auxiliary_progression_bits(root):
    """Parse sizes of additional saved one-bit progression arrays.

    Beyond wEventFlags, the save contains three more progression bit arrays
    whose bits are one-time player-controlled actions:

    - wObtainedHiddenItemsFlags: one bit per hidden-item coordinate entry.
    - wObtainedHiddenCoinsFlags: one bit per hidden-coin coordinate entry.
    - wTownVisitedFlag: one bit per city map (fly destinations).

    Only table entries that actually exist are counted, not the (larger)
    wram array capacities, since unused entries are fixed-clear.
    """
    root = Path(root)
    result = {"hiddenItems": 0, "hiddenCoins": 0, "cityMaps": 0, "evidence": {}}

    def count_entries(relpath_, macro):
        path = root / relpath_
        if not path.exists():
            return 0
        entry_re = re.compile(rf"^\s+{macro}\s+\w")
        return sum(1 for _lineno, text in util.read_asm(path) if entry_re.match(text))

    result["hiddenItems"] = count_entries("data/events/hidden_item_coords.asm", "hidden_item")
    result["hiddenCoins"] = count_entries("data/events/hidden_coins.asm", "hidden_coin")
    result["evidence"]["hiddenItems"] = "data/events/hidden_item_coords.asm entries"
    result["evidence"]["hiddenCoins"] = "data/events/hidden_coins.asm entries"

    map_constants = root / "constants" / "map_constants.asm"
    if map_constants.exists():
        # NUM_CITY_MAPS is defined as const_value right after the contiguous
        # city block, so counting the map_const entries defined before that
        # line yields the number of city flags.
        cities = 0
        for _lineno, text in util.read_asm(map_constants):
            if "NUM_CITY_MAPS" in text and "const_value" in text:
                break
            if re.match(r"\s*map_const\s", text):
                cities += 1
        result["cityMaps"] = cities
        result["evidence"]["cityMaps"] = "constants/map_constants.asm city block before NUM_CITY_MAPS"
    return result


# Mutually exclusive one-of-a-kind choice events.  Each pair is backed by a
# single physical choice in the disassembly: picking one option makes the
# other unobtainable for the rest of the playthrough, so the pair can never be
# simultaneously set in a glitchless save.
MUTUAL_EXCLUSION_PAIRS = [
    (
        "EVENT_GOT_DOME_FOSSIL",
        "EVENT_GOT_HELIX_FOSSIL",
        "scripts/MtMoonB2F.asm: the super nerd takes whichever fossil the player does not pick",
    ),
    (
        "EVENT_GOT_HITMONLEE",
        "EVENT_GOT_HITMONCHAN",
        "scripts/FightingDojo.asm: the karate master gives only one of the two Hitmon",
    ),
]


def extract_game(root, include_rows=False):
    root = Path(root)
    events = parse_event_constants(root)
    progress = parse_progress_variables(root)
    script_constants, tables = parse_script_tables(root)
    symbols = dict(events["byName"])
    symbols.update(script_constants)
    scan = scan_sources(root, symbols, progress["variables"])
    attach_flow_guards(scan)
    infer_helper_callsite_values(scan, symbols)
    resolve_memory_copy_writes(scan, symbols)
    annotate_dynamic_event_mechanisms(scan, symbols)
    transitions, transition_diagnostics, target_entry = infer_transition_contexts(scan, tables)

    model = {
        "source": str(root),
        "events": events,
        "auxiliaryProgressionBits": parse_auxiliary_progression_bits(root),
        "progressVariables": progress,
        "scriptConstants": dict(sorted(script_constants.items())),
        "scriptTables": tables,
        "writes": scan["writes"],
        "transitions": transitions,
        "eventEffects": scan["eventEffects"],
        "eventChecks": scan["eventChecks"],
        "calls": scan["calls"],
        "macroSites": scan["macroSites"],
        "flowGuards": scan["flowGuards"],
        "functionText": scan["functionText"],
        "diagnostics": {
            "transition": transition_diagnostics,
            "asmFiles": len(scan["rows"]),
            "scopes": len(scan["scopes"]),
            "curScriptWrites": len(scan["writes"]),
            "eventEffects": len(scan["eventEffects"]),
            "eventChecks": len(scan["eventChecks"]),
            "flowGuards": len(scan["flowGuards"]),
        },
    }
    model["summary"] = summarize_model(model)
    if include_rows:
        model["rows"] = scan["rows"]
    return model


def write_json(model, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(model, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"wrote {path}")
