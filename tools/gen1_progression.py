#!/usr/bin/env python3
"""Extract/count a conservative Gen 1 progression-state model.

Examples:
    python tools/gen1_progression.py --pokered /path/to/pokered \
        --pokeyellow /path/to/pokeyellow --out analysis/gen1_progression
"""

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from extract import gen1_progression  # noqa: E402


def compact_model(model):
    """Small human-readable result; the full model remains available in JSON."""
    summary = model["summary"]
    variables = summary["variables"]
    return {
        "source": model["source"],
        "diagnostics": model["diagnostics"],
        "eventBits": {
            "allocated": model["events"]["count"],
            "named": model["events"]["namedCount"],
            "writableNamed": summary["writableNamedEventBits"],
            "setOnly": summary["setOnlyEventBits"],
            "resetOnly": summary["resetOnlyEventBits"],
            "setAndReset": summary["setAndResetEventBits"],
            "dynamic": summary["dynamicEventBits"],
        },
        "progressBytes": {
            "labels": model["progressVariables"]["labelCount"],
            "independentStorage": model["progressVariables"]["storageCount"],
            "byteWidth": model["progressVariables"]["byteWidth"],
        },
        "scriptStates": {
            "product": summary["scriptStateProduct"],
            "productLog10": summary["scriptStateProductLog10"],
            "variableCount": len(variables),
            "medianReachableStates": sorted(v["reachableStateCount"] for v in variables.values())[len(variables) // 2] if variables else 0,
            "fullyUnresolvedVariables": sorted(
                name for name, info in variables.items()
                if info["writes"] and info["writes"] == info["unknownSourceWrites"]
            ),
        },
        "coarseUpperBound": {
            "log10": summary["coarseUpperBoundLog10"],
            "scientific": summary["coarseUpperBoundScientific"],
            "method": summary["method"],
        },
        "quiescentHeuristicUpperBound": {
            "scriptStateProduct": summary["quiescentScriptStateProduct"],
            "scriptStateProductLog10": summary["quiescentScriptStateProductLog10"],
            "log10": summary["quiescentUpperBoundLog10"],
            "scientific": summary["quiescentUpperBoundScientific"],
            "method": "same independence assumptions, after dropping script states heuristically identified as battle/text/async-movement transient states",
        },
        "guardConstrainedPrototype": {
            "eventAssignments": summary["eventConstraints"]["count"],
            "eventAssignmentsLog10": summary["eventConstraints"]["countLog10"],
            "positiveImplications": summary["eventConstraints"]["positiveImplications"],
            "candidateImplications": summary["eventConstraints"]["candidateImplications"],
            "cyclicImplicationsDropped": summary["eventConstraints"]["cyclicImplicationsDropped"],
            "quiescentLog10": summary["guardedQuiescentUpperBoundLog10"],
            "quiescentScientific": summary["guardedQuiescentUpperBoundScientific"],
            "fullScriptLog10": summary["guardedFullUpperBoundLog10"],
            "fullScriptScientific": summary["guardedFullUpperBoundScientific"],
            "method": summary["eventConstraints"]["method"],
        },
        "bitByteCoupling": {
            "log10": summary["coupledUpperBoundLog10"],
            "scientific": summary["coupledUpperBoundScientific"],
            "labeledBits": summary["bitByteCoupling"]["labeledBitsTotal"],
            "distinctRequiredBits": summary["bitByteCoupling"]["distinctRequiredBits"],
            "multiValueVariables": summary["bitByteCoupling"]["multiValueVariables"],
            "method": summary["bitByteCoupling"]["method"],
        },
    }


def extract_one(name, root, out_dir):
    model = gen1_progression.extract_game(root)
    full_path = Path(out_dir) / f"{name}_model.json"
    summary_path = Path(out_dir) / f"{name}_summary.json"
    gen1_progression.write_json(model, full_path)
    with summary_path.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(compact_model(model), f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"wrote {summary_path}")
    return compact_model(model)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pokered", help="path to pret/pokered")
    parser.add_argument("--pokeyellow", help="path to pret/pokeyellow")
    parser.add_argument("--out", default="analysis/gen1_progression")
    parser.add_argument("--print", action="store_true", dest="print_summary")
    args = parser.parse_args(argv)

    if not args.pokered and not args.pokeyellow:
        parser.error("at least one of --pokered or --pokeyellow is required")

    os.makedirs(args.out, exist_ok=True)
    results = {}
    if args.pokered:
        results["red_blue"] = extract_one("red_blue", args.pokered, args.out)
    if args.pokeyellow:
        results["yellow"] = extract_one("yellow", args.pokeyellow, args.out)

    comparison_path = Path(args.out) / "comparison.json"
    with comparison_path.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(results, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"wrote {comparison_path}")
    if args.print_summary:
        print(json.dumps(results, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
