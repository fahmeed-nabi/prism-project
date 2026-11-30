"""Command-line entry point: ``prism <command>``."""

from __future__ import annotations

import argparse
import logging
import sys

from prism.core.config import PrismConfig
from prism.core.store import Store


def _gateway(args: argparse.Namespace) -> int:
    from prism.gateway.proxy import run_gateway

    cfg = PrismConfig.load(args.config)
    store = Store(args.db or cfg.db)
    run_gateway(args.host, args.port, store, cfg, args.upstream)
    return 0


def _mock(args: argparse.Namespace) -> int:
    from prism.bench.mock_llm import MockLLM

    server = MockLLM().serve(args.host, args.port)
    print(f"mock LLM on http://{args.host}:{server.server_port}", flush=True)
    server.serve_forever()
    return 0


def _hook(args: argparse.Namespace) -> int:
    from prism.adapters.claude_code.hook import main as hook_main

    return hook_main()


def _mcp(args: argparse.Namespace) -> int:
    from prism.adapters.mcp_generic.server import main as mcp_main

    return mcp_main()


def _capabilities(args: argparse.Namespace) -> int:
    from prism.adapters.base import PROFILES, capability_matrix
    from prism.core.module import REGISTRY
    from prism.core.runtime import load_builtin_modules

    load_builtin_modules()
    names = args.modules or sorted(n for n in REGISTRY if not n.startswith("_"))
    matrix = capability_matrix(names)
    width = max(len(n) for n in names)
    print(" " * width + "  " + "  ".join(f"{p:<12}" for p in PROFILES))
    for n in names:
        cells = ["ok" if not matrix[p][n] else "no: " + ",".join(matrix[p][n]) for p in PROFILES]
        print(f"{n:<{width}}  " + "  ".join(f"{c:<12}" for c in cells))
    print("\nnative features that overlap a module (per-module policy: native = combine|defer|override)")
    for prof in PROFILES.values():
        for f in prof.native:
            how = f"off via {f.disable}" if f.disable else "cannot be turned off"
            print(f"  {prof.name:<12} {f.overlaps:<16} {f.name} [{how}]")
    return 0


def _bench_run(args: argparse.Namespace) -> int:
    import os
    import time
    from pathlib import Path

    from prism.bench.conditions import CONDITIONS
    from prism.bench.recovery import Plan, RecoveryPolicy
    from prism.bench.runner import SUBSCRIPTION_PI, Bench
    from prism.bench.tasks import SYNTHETIC

    if args.resume and not args.out:
        print("--resume needs --out <the run directory to continue>")
        return 2
    saved = Path(args.out or "", "plan.json")
    if args.plan:
        plan = Plan.load(args.plan)
    elif args.resume and saved.is_file() and not (args.tasks or args.conditions):
        plan = Plan.load(saved)  # continue exactly the matrix that was started
    else:
        plan = Plan.grid(args.tasks.split(",") if args.tasks else list(SYNTHETIC),
                         args.conditions.split(",") if args.conditions else list(CONDITIONS),
                         args.reps, args.model, args.harnesses.split(","))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not args.mock and not api_key:
        if "pi" in plan.harnesses:
            print(SUBSCRIPTION_PI)
            return 2
        print("no ANTHROPIC_API_KEY: using the Claude Code login (subscription usage); "
              "costs are reported at API list prices", flush=True)
    out = args.out or f"runs/bench-{time.strftime('%Y%m%d-%H%M%S')}{'-mock' if args.mock else ''}"
    bench = Bench(out, mock=args.mock, api_key=api_key, max_turns=args.max_turns)
    policy = RecoveryPolicy(wait_on_limit=not args.no_wait, max_utilization=args.max_utilization,
                            max_utilization_7d=args.max_weekly_utilization)
    bench.execute(plan, resume=args.resume, policy=policy)
    print(f"results: {out}/results.jsonl")
    return 0


def _bench_report(args: argparse.Namespace) -> int:
    from prism.bench.report import load, markdown, summarize

    rows = load(args.results)
    if args.conditions:
        keep = set(args.conditions.split(",")) | {args.baseline}
        rows = [r for r in rows if r["condition"] in keep]
    text = markdown(summarize(rows, args.baseline), args.title)
    if args.out:
        from pathlib import Path

        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def _store_paths(runs: list[str]) -> list:
    from pathlib import Path

    return [Path(r) / "prism.sqlite" if Path(r).is_dir() else Path(r) for r in runs]


def _planner_calibrate(args: argparse.Namespace) -> int:
    from prism.planner.priors import DEFAULT_PATH, calibrate

    priors = calibrate(_store_paths(args.runs))
    out = args.out or DEFAULT_PATH
    priors.save(out)
    for module, by in sorted(priors.options.items()):
        for cls, p in sorted(by.items()):
            print(f"{module:<14} {cls:<12} n={p.n:<4} ratio={p.ratio:.2f} p_expand={p.p_expand:.2f} "
                  f"expand_tokens={p.expand_tokens:,.0f} expand_calls={p.expand_calls:.1f} "
                  f"p_fail={p.p_fail:.2f} ({p.n_fail} runs)")
    for label, table in (("native leave", priors.native), ("leave", priors.leave)):
        for cls, p in sorted(table.items()):
            print(f"{label:<14} {cls:<12} n={p.n:<4} p_expand={p.p_expand:.2f} "
                  f"expand_tokens={p.expand_tokens:,.0f} expand_calls={p.expand_calls:.1f} "
                  f"p_fail={p.p_fail:.2f} ({p.n_fail} runs)")
    for module, by in sorted(priors.outcomes.items()):
        for cls, o in sorted(by.items()):
            print(f"{'outcome':<14} {module:<12} {cls:<12} {o.usd_per_mtok:+8.2f} $/MTok "
                  f"(se {o.se_per_mtok:.2f}, {o.runs} runs, {o.tokens:,.0f} tokens)")
    print(f"worker ${priors.worker_usd_per_token * 1e6:.3f}/MTok, {priors.worker_seconds}s per call; "
          f"{priors.remaining_calls} main calls remain after a tool result; a run costs "
          f"${priors.run_usd:.3f}\nwrote {out}")
    return 0


def _planner_replay(args: argparse.Namespace) -> int:
    from prism.planner.planner import Planner
    from prism.planner.priors import Priors
    from prism.planner.replay import compare, decisions, leave_one_task_out, markdown

    decs = [d for p in _store_paths(args.runs) for d in decisions(p, args.condition)]
    kw = {"readback": args.readback, "tie_margin": args.tie_margin, "pessimism": args.pessimism,
          "leave_debt": args.leave_debt, "failure_usd": args.failure_usd,
          "relative_expand": args.relative_expand, "measured_turn": args.measured_turn,
          "outcome_priors": args.outcome_priors}
    if args.loto:
        result = leave_one_task_out(decs, _store_paths(args.calibrate_from or args.runs), **kw)
        title = "Leave-one-task-out priors"
    else:
        planner = Planner(Priors.load(args.priors), **kw)
        result = compare(decs, lambda _task: planner)
        title = f"Priors {planner.priors.source}"
    print(markdown(result, f"{title} (readback={args.readback}, tie_margin={args.tie_margin}, "
                           f"pessimism={args.pessimism}, leave_debt={args.leave_debt}, "
                           f"failure_usd={args.failure_usd}, relative_expand={args.relative_expand}, "
                           f"measured_turn={args.measured_turn}, outcome_priors={args.outcome_priors})"))
    return 0


def _bench_swe(args: argparse.Namespace) -> int:
    from prism.bench.tasks import swe

    if args.swe_cmd == "fetch":
        for inst in swe.fetch(args.ids):
            print(f"{inst.instance_id}: {inst.repo} v{inst.version}, {len(inst.fail_to_pass)} FAIL_TO_PASS, "
                  f"{len(inst.pass_to_pass)} PASS_TO_PASS -> {inst.task_id}")
        return 0
    if args.swe_cmd == "regrade":
        from pathlib import Path

        tasks = [i if i.startswith(swe.TASK_PREFIX) else swe.TASK_PREFIX + i for i in args.ids] or None
        changed = swe.regrade(Path(args.out), tasks)
        for r in changed:
            was = r["regraded_from"]
            print(f"{r['run_id']}: {was['success']} ({was['check_detail']}) -> {r['success']} ({r['check_detail']})")
        print(f"{len(changed)} records changed in {Path(args.out) / 'results.jsonl'}")
        return 0
    insts = swe.load_instances()
    ids = args.ids or sorted(insts)
    missing = [i for i in ids if i not in insts]
    if missing:
        print(f"not fetched: {', '.join(missing)} (prism bench swe fetch <id>...)")
        return 2
    if args.swe_cmd == "list":
        for i in ids:
            inst, loc = insts[i], insts[i].local
            state = ("ok" if loc.get("ok") else "FAILED" if loc else "unvalidated")
            extra = (f", {len(loc['fail_to_pass'])}/{len(inst.fail_to_pass)} f2p "
                     f"{len(loc['pass_to_pass'])}/{len(inst.pass_to_pass)} p2p hold here"
                     if loc.get("ok") else f": {loc.get('error', '')}" if loc else "")
            print(f"{inst.task_id:<40} {inst.repo:<18} v{inst.version:<8} {inst.difficulty:<16} "
                  f"python {inst.spec.python}  {state}{extra}")
        return 0
    if args.swe_cmd == "targets":
        from prism.bench.tasks import swe_read

        print(f"{'instance':<28} {'review diff':<18} fix (file:function)")
        for i in ids:
            try:
                d = swe_read.describe(insts[i])
            except RuntimeError as e:
                print(f"{i:<28} {e}")
                continue
            print(f"{i:<28} {d['depth']:>3} commits {d['lines']:>6,} lines  {', '.join(d['qualnames']) or '(no source file)'}")
        return 0
    failed = 0
    for i in ids:
        inst = insts[i]
        print(f"validating {i} ...", flush=True)
        try:
            result = swe.validate(inst)
        except Exception as e:  # noqa: BLE001 - one bad instance must not stop the rest
            result = {"ok": False, "error": f"{type(e).__name__}: {str(e)[-500:]}"}
            inst.local = result
        inst.save()
        if result.get("ok"):
            print(f"  ok: {len(result['fail_to_pass'])} FAIL_TO_PASS, {len(result['pass_to_pass'])} "
                  f"PASS_TO_PASS hold here (dropped {len(result['f2p_dropped'])}/"
                  f"{len(result['p2p_dropped'])}); tests take {result['test_seconds']}s")
        else:
            failed += 1
            why = result.get("error") or ", ".join(
                f"{t.rsplit('::', 1)[-1]}: {result['f2p_before'][t]} -> {result['f2p_after'][t]}"
                for t in result.get("f2p_dropped", []))
            print(f"  FAILED: {why}")
    return 1 if failed else 0


def _bench_backfill(args: argparse.Namespace) -> int:
    from pathlib import Path

    from prism.bench.backfill import PROJECTS, backfill
    from prism.core.store import Store

    for p in _store_paths(args.runs):
        counts = backfill(Store(p), Path(args.projects) if args.projects else PROJECTS)
        print(f"{p}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="prism")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gateway", help="run the Layer A proxy")
    g.add_argument("--host", default="127.0.0.1")
    g.add_argument("--port", type=int, default=8787)
    g.add_argument("--config", help="TOML/JSON config (default: $PRISM_CONFIG)")
    g.add_argument("--db", help="SQLite path (default: config prism.db)")
    g.add_argument("--upstream", default="https://api.anthropic.com")
    g.set_defaults(fn=_gateway)

    m = sub.add_parser("mock", help="run the offline mock Anthropic upstream")
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8788)
    m.set_defaults(fn=_mock)

    h = sub.add_parser("hook", help="Claude Code PreToolUse/PostToolUse hook (stdin JSON)")
    h.set_defaults(fn=_hook)
    sub.add_parser("mcp", help="stdio MCP server exposing prism_expand").set_defaults(fn=_mcp)
    c = sub.add_parser("capabilities", help="print the module x harness capability matrix")
    c.add_argument("modules", nargs="*")
    c.set_defaults(fn=_capabilities)

    b = sub.add_parser("bench", help="PrismBench").add_subparsers(dest="bench_cmd", required=True)
    br = b.add_parser("run", help="run a task x condition matrix")
    br.add_argument("--tasks", help="comma-separated (default: all synthetic tasks; SWE-bench tasks "
                                    "swe_<instance_id> are named explicitly)")
    br.add_argument("--conditions", help="comma-separated (default: all)")
    br.add_argument("--reps", type=int, default=1)
    br.add_argument("--harnesses", default="claude_code", help="comma-separated: claude_code,pi")
    br.add_argument("--model", default="claude-sonnet-4-6")
    br.add_argument("--max-turns", type=int, default=60)
    br.add_argument("--mock", action="store_true", help="offline scripted upstream (no spend)")
    br.add_argument("--out")
    br.add_argument("--plan", help="JSON plan: {model, reps, harnesses, cells: [{task, conditions}]}")
    br.add_argument("--resume", action="store_true",
                    help="continue the plan saved in --out, skipping completed runs")
    br.add_argument("--no-wait", action="store_true",
                    help="stop at a usage limit instead of sleeping until it resets")
    br.add_argument("--max-utilization", type=float, default=0.9,
                    help="pause before a run once the 5-hour usage window is this full")
    br.add_argument("--max-weekly-utilization", type=float, default=0.95,
                    help="stop once the weekly usage window is this full")
    br.set_defaults(fn=_bench_run)
    pl = sub.add_parser("planner", help="the Planner").add_subparsers(dest="planner_cmd", required=True)
    pc = pl.add_parser("calibrate", help="measure the cost model's priors from bench runs")
    pc.add_argument("runs", nargs="+", help="bench out dirs (or prism.sqlite files)")
    pc.add_argument("--out", help="priors JSON (default: the package's priors_default.json)")
    pc.set_defaults(fn=_planner_calibrate)
    pr = pl.add_parser("replay", help="price logged Planner decisions again under other priors")
    pr.add_argument("runs", nargs="+", help="bench out dirs (or prism.sqlite files) with plan events")
    pr.add_argument("--condition", default="", help="only runs of this condition, e.g. C7_planner")
    pr.add_argument("--priors", help="priors JSON (default: the package's priors_default.json)")
    pr.add_argument("--loto", action="store_true",
                    help="leave-one-task-out: priors for each task calibrated without its runs")
    pr.add_argument("--calibrate-from", nargs="+", help="stores for --loto (default: the runs)")
    pr.add_argument("--readback", action="store_true", help="v2: price read-backs as their own class")
    pr.add_argument("--tie-margin", type=float, default=0.0, help="v2: margin a module must beat leave by")
    pr.add_argument("--pessimism", type=float, default=0.0,
                    help="v2: z of the upper bound on p_expand; unmeasured classes read back in full")
    pr.add_argument("--leave-debt", action="store_true",
                    help="v3: charge leaving an output alone for its own measured re-reads")
    pr.add_argument("--failure-usd", type=float, default=0.0,
                    help="price of a wrong answer, times each option's measured failure rate (F30)")
    pr.add_argument("--relative-expand", action="store_true",
                    help="price an expansion as the measured share of the output, times its size (F36)")
    pr.add_argument("--measured-turn", action="store_true",
                    help="price one more turn at what the run's recent main-model calls cost (F36)")
    pr.add_argument("--outcome-priors", action="store_true",
                    help="v5: price a module by its measured end-to-end effect on the class (F37)")
    pr.set_defaults(fn=_planner_replay)
    sw = b.add_parser("swe", help="SWE-bench Verified instances as tasks (swe_<instance_id>: fix the issue; "
                                  "swe_locate_<id>, swe_review_<id>: find the fix, review the fix)")
    swsub = sw.add_subparsers(dest="swe_cmd", required=True)
    for name, helptext, ids_help in (
            ("fetch", "download instances from the dataset into the package", "instance ids"),
            ("validate", "prove instances on this machine (base fails, gold patch passes)",
             "instance ids (default: all fetched)"),
            ("list", "show fetched instances and their validation", "instance ids (default: all)"),
            ("targets", "the reading tasks' ground truth per instance (swe_locate_/swe_review_: the "
                        "functions the fix changed, the review commit's depth and size)",
             "instance ids (default: all)")):
        sp = swsub.add_parser(name, help=helptext)
        sp.add_argument("ids", nargs="+" if name == "fetch" else "*", help=ids_help)
        sp.set_defaults(fn=_bench_swe)
    rg = swsub.add_parser("regrade", help="grade finished runs again from their work trees "
                                         "(after a checker fix) and rewrite results.jsonl")
    rg.add_argument("out", help="bench out dir")
    rg.add_argument("ids", nargs="*", help="instance ids (default: every SWE run in the dir)")
    rg.set_defaults(fn=_bench_swe)
    bf = b.add_parser("backfill-targets",
                      help="fill tool_call targets/sources from Claude Code transcripts (runs before 2026-10-21)")
    bf.add_argument("runs", nargs="+", help="bench out dirs (or prism.sqlite files)")
    bf.add_argument("--projects", help=r"Claude Code projects dir (default: ~\.claude\projects)")
    bf.set_defaults(fn=_bench_backfill)
    rp = b.add_parser("report", help="summarize results.jsonl")
    rp.add_argument("results", help="results.jsonl or its directory")
    rp.add_argument("--out", help="write markdown here")
    rp.add_argument("--title", default="PrismBench results")
    rp.add_argument("--baseline", default="C0_baseline",
                    help="condition the deltas are paired against, e.g. C0_recheck")
    rp.add_argument("--conditions", help="comma-separated conditions to show (plus the baseline)")
    rp.set_defaults(fn=_bench_report)

    dm = sub.add_parser("demo", help="one task side by side, with and without Prism, on a web page")
    dsub = dm.add_subparsers(dest="demo_cmd", required=True)
    for name, helptext in (("live", "launch the runs when Start is pressed"),
                           ("replay", "play recorded runs back at their real pace"),
                           ("export", "write a recorded replay as one HTML file that runs anywhere")):
        d = dsub.add_parser(name, help=helptext)
        d.add_argument("--task", default="diff_review")
        d.add_argument("--conditions", default="C0_baseline,C7_planner",
                       help="comma-separated, the baseline first")
        d.add_argument("--results", nargs="+", default=["runs/full-cc"],
                       help="bench out dirs summarized in the benchmark view (key 2)")
        d.add_argument("--planner", default="C7_planner",
                       help="the Planner condition the benchmark view shows, e.g. C11_planner_v5")
        if name != "export":
            d.add_argument("--port", type=int, default=8800)
            d.add_argument("--no-browser", action="store_true")
        if name == "live":
            d.add_argument("--out", default="runs/demo", help="bench out dir for the live runs")
            d.add_argument("--mock", action="store_true", help="offline scripted upstream (rehearsal)")
            d.add_argument("--model", default="claude-sonnet-4-6")
        else:
            d.add_argument("--from", dest="source", default="runs/full-cc", help="bench out dir")
            d.add_argument("--rep", type=int, help="default: the typical rep (median Prism cost)")
        if name != "live":
            d.add_argument("--speed", type=float, default=1.0, help="times real time")
        if name == "export":
            d.add_argument("--out", default="dist/prism-demo.html", help="the HTML file to write")
        d.set_defaults(fn=_demo)
    return p


def _demo(args: argparse.Namespace) -> int:
    import webbrowser

    from prism.demo.server import Demo, make_server

    conditions = args.conditions.split(",")
    if args.demo_cmd == "export":
        from pathlib import Path

        from prism.demo.export import export_html

        demo = Demo.replay(args.source, args.task, conditions, args.rep, args.speed)
        demo.results = [Path(r) for r in args.results]
        demo.planner = args.planner
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(export_html(demo), encoding="utf-8")
        print(f"wrote {out} ({out.stat().st_size // 1024} KB) from {', '.join(demo.run_ids)}")
        return 0
    if args.demo_cmd == "live":
        if not args.mock:
            print("live: each press of Start runs the task once per condition on your Claude Code "
                  "login (subscription usage)", flush=True)
        demo = Demo.live(args.out, args.task, conditions, mock=args.mock, model=args.model)
    else:
        demo = Demo.replay(args.source, args.task, conditions, args.rep, args.speed)
        print(f"replaying {', '.join(demo.run_ids)}", flush=True)
    from pathlib import Path

    demo.results = [Path(r) for r in args.results]
    demo.planner = args.planner
    server = make_server(demo, port=args.port)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"demo on {url}  (space: start, r: reset, 1/2/3: run/benchmark/real-code view; "
          "Ctrl+C to quit)",
          flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    # Reports contain non-ASCII (Δ, ×); Windows consoles default to cp1252.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
