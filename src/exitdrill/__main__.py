"""exitdrill: run one eval set against the API you use and the fallback you
would switch to, and report what broke.

    exitdrill run            run the drill, save it under runs/, print the report
    exitdrill report [file]  print a saved run again (the latest by default)
    exitdrill history        one line per saved run

Exit status of `run`: 0 the fallback held, 1 it did not, 2 the drill could not
run (a target was not answering, which for a fallback is the finding).
"""
import argparse
import dataclasses
import datetime
import json
import pathlib
import statistics
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor

from . import targets as targets_module
from .checks import grade, validate


def load_cases(folder: pathlib.Path) -> tuple[list, dict]:
    cases, seen = [], set()
    for path in sorted(folder.glob("*.jsonl")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            case = json.loads(line)
            validate(case)
            if case["id"] in seen:
                raise ValueError(f"{path.name}:{n}: the id {case['id']!r} is used twice")
            seen.add(case["id"])
            cases.append(case)
    tools_file = folder / "tools.json"
    tools = {t["name"]: t for t in json.loads(tools_file.read_text())} if tools_file.exists() else {}
    return cases, tools


def run_target(target, cases, tools) -> dict:
    def one(case):
        offered = [tools[name] for name in case.get("tools", [])]
        reply = target.ask(case, offered)
        return case["id"], {**dataclasses.asdict(reply), "failures": grade(case, reply)}

    with ThreadPoolExecutor(max_workers=target.concurrency) as pool:
        return dict(pool.map(one, cases))


def verdict(run: dict) -> dict:
    """Sort every case by what the switch would do to it, per fallback."""
    cases = {c["id"]: c for c in run["cases"]}
    primary = run["targets"][0]["name"]
    passed = lambda name, cid: not run["results"][name][cid]["failures"]
    out = {}
    for target in run["targets"][1:]:
        name = target["name"]
        broke = [c for c in cases if passed(primary, c) and not passed(name, c)]
        both = [c for c in cases if not passed(primary, c) and not passed(name, c)]
        fixed = [c for c in cases if not passed(primary, c) and passed(name, c)]
        primary_passes = sum(passed(primary, c) for c in cases)
        held = primary_passes - len(broke)
        must = [c for c in broke if cases[c].get("must")]
        share = held / primary_passes if primary_passes else 0.0
        out[name] = {
            "broke": broke, "both": both, "fixed": fixed, "must": must, "share": share,
            "ok": not must and share >= run["threshold"],
        }
    return out


def render(run: dict) -> str:
    cases = {c["id"]: c for c in run["cases"]}
    kinds = sorted({c["kind"] for c in run["cases"]})
    names = [t["name"] for t in run["targets"]]
    passed = lambda name, cid: not run["results"][name][cid]["failures"]
    lines = [f"Exit drill, {run['when'][:16].replace('T', ' ')}, {len(cases)} cases", ""]

    width = max(len(f"{t['name']} ({t['label']})") for t in run["targets"])
    lines.append(f"{'':{width}}  " + "  ".join(f"{k:>9}" for k in kinds) + f"  {'all':>7}  {'median':>7}  {'slowest':>7}")
    for t in run["targets"]:
        results = run["results"][t["name"]]
        row = f"{t['name'] + ' (' + t['label'] + ')':{width}}  "
        for kind in kinds:
            ids = [c for c in cases if cases[c]["kind"] == kind]
            row += f"{sum(passed(t['name'], c) for c in ids):>6}/{len(ids):<2}  "
        seconds = [r["seconds"] for r in results.values()]
        row += f"{sum(passed(t['name'], c) for c in cases):>4}/{len(cases):<2}  {statistics.median(seconds):>6.1f}s  {max(seconds):>6.1f}s"
        lines.append(row)

    for name, v in verdict(run).items():
        lines += ["", f"Switching {names[0]} to {name}"]
        lines.append(f"  {'HELD' if v['ok'] else 'FAILED'}: it keeps {v['share']:.0%} of the cases {names[0]} passes (the bar is {run['threshold']:.0%})"
                     + (f", and breaks {len(v['must'])} marked must" if v["must"] else ""))
        # The last group passes on the fallback, so the failure worth printing is the primary's.
        for title, ids, whose in (("Broke on the switch", v["broke"], name),
                                  ("Failed on both, so look at the case", v["both"], name),
                                  (f"Passes only on the fallback, so {names[0]} failed", v["fixed"], names[0])):
            if not ids:
                continue
            lines.append(f"  {title} ({len(ids)}):")
            for cid in ids:
                mark = " [must]" if cases[cid].get("must") else ""
                lines.append(f"    {cid}{mark}: " + " | ".join(run["results"][whose][cid]["failures"]))
    return "\n".join(lines)


def cmd_run(args) -> int:
    config = tomllib.loads(pathlib.Path(args.targets).read_text())
    targets = targets_module.load(config)
    cases, tools = load_cases(pathlib.Path(args.evals))
    if args.kind:
        cases = [c for c in cases if c["kind"] in args.kind]
    down = {t.name: why for t in targets if (why := t.reachable())}
    if down:
        for name, why in down.items():
            print(f"{name} is not answering: {why}", file=sys.stderr)
        print("The drill did not run. If the one not answering is the fallback, that is the result.", file=sys.stderr)
        return 2
    run = {
        "when": datetime.datetime.now().isoformat(timespec="seconds"),
        "threshold": float(config.get("drill", {}).get("threshold", 0.9)),
        "targets": [{"name": t.name, "label": t.label} for t in targets],
        "cases": cases,
        "results": {},
    }
    for target in targets:
        print(f"asking {target.name} ({target.label}), {len(cases)} cases...", file=sys.stderr)
        run["results"][target.name] = run_target(target, cases, tools)
    folder = pathlib.Path(args.runs)
    folder.mkdir(exist_ok=True)
    path = folder / (run["when"].replace(":", "") + ".json")
    path.write_text(json.dumps(run, indent=1))
    print(render(run))
    print(f"\nsaved to {path}")
    return 0 if all(v["ok"] for v in verdict(run).values()) else 1


def saved(folder: str) -> list[pathlib.Path]:
    return sorted(pathlib.Path(folder).glob("*.json"))


def cmd_report(args) -> int:
    path = pathlib.Path(args.file) if args.file else (saved(args.runs) or [None])[-1]
    if path is None:
        print("no saved runs", file=sys.stderr)
        return 2
    print(render(json.loads(path.read_text())))
    return 0


def cmd_history(args) -> int:
    for path in saved(args.runs):
        run = json.loads(path.read_text())
        primary = run["targets"][0]["name"]
        n = len(run["cases"])
        ok = lambda name: sum(not r["failures"] for r in run["results"][name].values())
        parts = [f"{primary} {ok(primary)}/{n}"]
        for name, v in verdict(run).items():
            parts.append(f"{name} {ok(name)}/{n} {'held' if v['ok'] else 'FAILED'} (broke {len(v['broke'])})")
        print(f"{run['when'][:10]}  " + "  ".join(parts))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="exitdrill", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", default="runs", help="where runs are saved (default: runs)")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the drill")
    run.add_argument("--targets", default="targets.toml")
    run.add_argument("--evals", default="evals")
    run.add_argument("--kind", action="append", help="only cases of this kind (repeatable)")
    run.set_defaults(func=cmd_run)
    report = sub.add_parser("report", help="print a saved run")
    report.add_argument("file", nargs="?")
    report.set_defaults(func=cmd_report)
    history = sub.add_parser("history", help="one line per saved run")
    history.set_defaults(func=cmd_history)
    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
