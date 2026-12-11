"""`bench` command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import PACK_SPEC_VERSION, __version__
from .canary import CanaryError, add_canary
from .k8s import load_objects
from .k8s import summary as k8s_summary
from .pack import PackError, load_pack, load_pack_for_agent, validate_pack
from .telemetry_layout import parquet_checks_available, repeated_metric_samples


def _cmd_pack_validate(args: argparse.Namespace) -> int:
    problems = validate_pack(args.path)
    if problems:
        for p in problems:
            print(f"FAIL  {p}")
        return 1
    print(f"OK    {args.path} is a valid pack (spec v{PACK_SPEC_VERSION})")
    from .leaks import scan_pack  # reads truth: kept out of the bench serve process

    report = scan_pack(args.path)
    for w in report.warnings:
        print(f"WARN  {w}")
    for entry in report.unused_allowlist:
        print(f"WARN  leak_allowlist entry matches nothing: {entry}")
    for what in report.skipped:
        print(f"NOTE  leak scan skipped {what}")
    if report.warnings:
        print(
            f"NOTE  {len(report.warnings)} possible leak(s): fix the text, or accept each in "
            "manifest.yaml leak_allowlist with a reason (docs/PACK-SPEC.md)"
        )
    if report.allowlisted:
        print(f"NOTE  {len(report.allowlisted)} leak finding(s) allowlisted")
    from .novelty import check_pack  # reads truth: harness-side, like the leak scan

    nov = check_pack(args.path)
    for w in nov.warnings():
        print(f"WARN  {w}")
    if nov.declared is not None and not nov.agrees:
        print(
            f"NOTE  novelty is {nov.declared}, history suggests {nov.suggested} "
            f"(bench pack novelty {args.path} shows why)"
        )
    repeated = repeated_metric_samples(args.path)
    if repeated:
        print(
            f"WARN  telemetry/metrics.parquet repeats {repeated} sample(s) (same series and "
            "timestamp); queries keep the first, but re-importing drops them and shrinks the pack"
        )
    if not parquet_checks_available() and any(Path(args.path, "telemetry").glob("*.parquet")):
        print('NOTE  Parquet telemetry not checked; install "incident-replay-bench[telemetry]"')
    return 0


def _cmd_pack_novelty(args: argparse.Namespace) -> int:
    from .history import HistoryError
    from .novelty import check_pack  # reads truth: harness-side only

    reports = []
    for path in args.paths:
        problems = validate_pack(path)
        if problems:
            print(f"FAIL  {path} is not a valid pack; run bench pack validate")
            return 1
        try:
            reports.append(check_pack(path))
        except (PackError, HistoryError) as e:
            print(f"FAIL  {e}")
            return 1
    if args.json:
        print(json.dumps([r.to_dict() for r in reports], indent=2, sort_keys=True))
        return 0
    for r in reports:
        verdict = "agrees" if r.agrees else ("untagged" if r.declared is None else "differs")
        print(f"{r.pack}: declared {r.declared or '-'}, suggested {r.suggested} ({verdict})")
        for m in r.matches:
            why = []
            if m.same_component:
                why.append(f"same component {m.component}")
            if m.shared_keywords:
                why.append("failure mode words: " + ", ".join(m.shared_keywords))
            print(f"  {m.tag:<11} {m.entry}: {'; '.join(why)}")
        if r.entries_without_failure_mode:
            names = ", ".join(r.entries_without_failure_mode)
            print(f"  note: no failure_mode, mechanism not compared: {names}")
        for w in r.warnings():
            print(f"  WARN  {w}")
    if len(reports) > 1:
        novel = sum(r.declared == "novel" for r in reports)
        print(f"novel (declared): {novel} of {len(reports)} packs")
    return 0


def _cmd_pack_info(args: argparse.Namespace) -> int:
    try:
        pack = load_pack(args.path)
    except PackError as e:
        print(f"FAIL  {e}")
        return 1
    m = pack.manifest
    print(f"id:        {pack.id}")
    print(f"title:     {m['title']}")
    print(f"severity:  {m['severity']}   difficulty: {m.get('difficulty', '-')}")
    print(f"t0:        {pack.t0.isoformat()}")
    print(f"changes:   {len(pack.changes)}   services: {len(pack.topology.get('services', []))}")
    k8s = k8s_summary(load_objects(pack.path))
    if k8s["versions"]:
        kinds = ", ".join(k8s["kinds"])
        print(f"k8s:       {k8s['objects']} objects, {k8s['versions']} versions ({kinds})")
    return 0


def _cmd_pack_canary(args: argparse.Namespace) -> int:
    try:
        guid, added = add_canary(args.path, args.guid)
    except (CanaryError, ValueError) as e:
        print(f"FAIL  {e}")
        return 1
    verb = "added canary" if added else "already has canary"
    print(f"OK    {args.path} {verb} {guid}")
    return 0


def _cmd_scenario_validate(args: argparse.Namespace) -> int:
    from .scenario import ScenarioError, load_scenario

    failed = 0
    for path in args.paths:
        try:
            load_scenario(path)
        except (ScenarioError, OSError) as e:
            print(f"FAIL  {path}: {e}")
            failed += 1
        else:
            print(f"OK    {path}")
    return 1 if failed else 0


def _cmd_scenario_render(args: argparse.Namespace) -> int:
    from .scenario import ScenarioError, load_scenario, render, write_rendered

    try:
        scenario = load_scenario(args.path)
        pack_id = args.pack_id or Path(args.out).name
        files = render(scenario, args.fault_at, args.alert_at, pack_id, args.canary_guid)
        out = write_rendered(files, args.out)
    except (ScenarioError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    print(f"OK    wrote {', '.join(files)} to {out}")
    print("NOTE  add topology.json and telemetry with `bench pack capture` (IRB-604)")
    return 0


def _lab_injector(args: argparse.Namespace):
    from .lab.config import LabConfig
    from .lab.injector import FaultInjector

    config = LabConfig.load(args.config)
    return FaultInjector(config, dry_run=not args.execute, record_path=args.record)


def _print_actions(actions, execute: bool) -> None:
    for a in actions:
        what = " ".join(a.command) if a.command else (a.request or {}).get("url", "")
        print(f"{a.outcome.upper():8}{a.description}" + (f"   [{what}]" if what else ""))
    if not execute:
        print("NOTE  dry run: nothing was changed; add --execute to act on the lab")


def _cmd_lab_inject(args: argparse.Namespace) -> int:
    from .lab.config import LabConfigError
    from .lab.injector import LabError
    from .scenario import ScenarioError, load_scenario

    try:
        scenario = load_scenario(args.scenario)
        inj = _lab_injector(args)
        if args.decoy is None:
            result = inj.inject_fault(scenario)
        else:
            if not 0 <= args.decoy < len(scenario.decoys):
                raise ScenarioError(f"scenario has {len(scenario.decoys)} decoys")
            result = inj.apply_decoy(scenario.decoys[args.decoy])
    except (ScenarioError, LabConfigError, LabError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    _print_actions(result.actions, args.execute)
    return 0


def _cmd_lab_stack(args: argparse.Namespace) -> int:
    from .lab import stack
    from .lab.config import LabConfig, LabConfigError

    try:
        lab = LabConfig.load(args.config)
        up = args.lab_command == "up"
        plan = stack.plan_up(lab) if up else stack.plan_down(lab, volumes=args.volumes)
        problems = lab.stack.problems() if up else []
    except (LabConfigError, stack.StackConfigError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    for p in problems:
        print(f"FAIL  {p}")
    if problems:
        return 1
    for path in plan.files:
        print(f"WRITE {path}")
    for cmd in plan.commands:
        print(f"RUN   {' '.join(cmd)}")
    if not args.execute:
        print("NOTE  dry run: nothing was changed; add --execute to act on the lab")
        return 0
    sys.stdout.flush()  # compose writes to the same terminal
    code = stack.execute(plan)
    if code != 0:
        print(f"FAIL  compose exited {code}")
        return 1
    if up:
        for name, url in lab.stack.urls().items():
            print(f"OK    {name:11}{url}")
        print("OK    the demo's telemetry reaches the backend a minute or two after start")
    else:
        print("OK    stopped" + (" and removed volumes" if args.volumes else ""))
    return 0


def _cmd_lab_undo(args: argparse.Namespace) -> int:
    from .lab.config import LabConfigError
    from .lab.injector import LabError

    try:
        inj = _lab_injector(args)
        source = args.from_record
        actions = inj.undo_record(source)
    except (LabConfigError, LabError, OSError, ValueError) as e:
        print(f"FAIL  {e}")
        return 1
    _print_actions(actions, args.execute)
    if not actions:
        print("OK    nothing to undo")
    return 0


def _cmd_lab_seed(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .lab.capture import CaptureConfig, CaptureError, Capturer
    from .lab.config import LabConfig, LabConfigError
    from .lab.injector import FaultInjector, LabError
    from .lab.seed import Seeder, plan, prometheus_query
    from .scenario import ScenarioError, load_scenario

    try:
        scenario = load_scenario(args.scenario)
        if not args.execute:
            for step in plan(scenario):
                print(f"+{step.minutes:>6.1f} min  {step.what}")
            print("(plan only: nothing changed; pass --execute to seed the lab)")
            return 0
        missing = [
            f"--{n.replace('_', '-')}"
            for n in ("config", "capture_config", "out")
            if not getattr(args, n)
        ]
        if missing:
            raise LabError(f"--execute needs {', '.join(missing)}")
        lab = LabConfig.load(args.config)
        capturer = Capturer(CaptureConfig.load(args.capture_config))
        record = args.record or str(
            Path("runs")
            / "lab"
            / f"{scenario.id}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
        )
        inj = FaultInjector(lab, record_path=record)
        seeder = Seeder(
            scenario,
            inj,
            prometheus_query(capturer),
            capturer,
            args.out,
            poll_seconds=args.poll_seconds,
            keep=args.keep,
        )
    except (ScenarioError, LabConfigError, LabError, CaptureError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    result = seeder.run()
    for a in result.actions:
        print(f"{a.outcome.upper():8}{a.description}")
    if result.capture:
        for w in result.capture["warnings"]:
            print(f"WARN  {w}")
        for n in result.capture["notes"]:
            print(f"NOTE  {n}")
    for p in result.problems:
        print(f"FAIL  {p}")
    print(f"record: {record}")
    if not result.ok:
        print(f"FAIL  stopped at {result.stage}: {result.error}")
        if result.pack:
            print(f"      partial pack left in {result.pack}; delete it before reseeding")
        return 1
    print(
        f"OK    seeded {result.pack} (fault {result.fault_at:%H:%M:%S}, alert {result.alert_at:%H:%M:%S})"
    )
    return 0


def _cmd_pack_gap(args: argparse.Namespace) -> int:
    from .pack import validate_pack
    from .variants import VariantError, gap_pack

    try:
        report = gap_pack(args.path, args.out, args.drop)
    except (VariantError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    for spec, n in report.dropped.items():
        print(f"OK    dropped {spec}: {n} rows")
    for note in report.review:
        print(f"NOTE  {note}")
    problems = validate_pack(args.out)
    for p in problems:
        print(f"FAIL  {p}")
    if problems:
        return 1
    print(f"OK    wrote {args.out} (valid)")
    return 0


def _cmd_pack_stale_runbook(args: argparse.Namespace) -> int:
    from .pack import validate_pack
    from .variants import VariantError, stale_runbook_pack

    try:
        report = stale_runbook_pack(args.path, args.out, args.runbook, args.herring)
    except (VariantError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    verb = "replaced" if report.replaced else "added"
    print(f"OK    {verb} {report.runbook}")
    print(f"OK    red herring added; the misdirection check matches {', '.join(report.subjects)}")
    for note in report.review:
        print(f"NOTE  {note}")
    problems = validate_pack(args.out)
    for p in problems:
        print(f"FAIL  {p}")
    if problems:
        return 1
    print(f"OK    wrote {args.out} (valid)")
    return 0


def _cmd_pack_import(args: argparse.Namespace) -> int:
    from .itbench import ImportError_, import_scenario
    from .pack import validate_pack

    try:
        report = import_scenario(
            args.scenario,
            args.out,
            snapshot=args.snapshot,
            hide_fault_objects=args.hide_fault_objects,
        )
    except (ImportError_, OSError, ValueError) as e:
        print(f"FAIL  {e}")
        return 1
    print(f"OK    t0 {report.t0.isoformat().replace('+00:00', 'Z')}")
    if report.repeated_samples:
        print(f"OK    repeated metric samples dropped: {report.repeated_samples}")
    if report.fault_onset is not None:
        onset = report.fault_onset.isoformat(timespec="seconds").replace("+00:00", "Z")
        print(f"OK    fault onset {onset} (t0 is the first paging alert at or after it)")
    else:
        print("NOTE  no fault onset found; t0 is the first paging alert")
    for table, n in report.rows.items():
        print(f"OK    {table}: {n}")
    if args.hide_fault_objects:
        print(f"OK    fault-injector events hidden: {report.hidden_events}")
        print(f"OK    fault-injector objects hidden: {report.hidden_objects}")
    if report.withheld_objects:
        print(f"OK    Kubernetes objects withheld (kind Secret): {report.withheld_objects}")
    for note in report.review:
        print(f"NOTE  {note}")
    problems = validate_pack(args.out)
    for p in problems:
        print(f"FAIL  {p}")
    if problems:
        return 1
    print(f"OK    wrote {args.out} (valid; review: pending). Run bench pack validate for leaks.")
    return 0


def _cmd_pack_generate(args: argparse.Namespace) -> int:
    from .generator import GeneratorError, generate
    from .pack import validate_pack

    try:
        report = generate(args.scenario, args.out, seed=args.seed, force=args.force)
    except (GeneratorError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    for table, n in report.rows.items():
        print(f"OK    {table}: {n}")
    window = (
        f"{report.start.isoformat().replace('+00:00', 'Z')}.."
        f"{report.end.isoformat().replace('+00:00', 'Z')}"
    )
    print(f"OK    wrote {report.out / 'telemetry'} (window {window})")
    if not (Path(args.out) / "manifest.yaml").exists():
        print("NOTE  no manifest.yaml yet: set t0, duration_minutes and")
        print("      telemetry_window_before_minutes to match the scenario's window")
        return 0
    problems = validate_pack(args.out)
    for p in problems:
        print(f"FAIL  {p}")
    return 1 if problems else 0


def _cmd_pack_scrub(args: argparse.Namespace) -> int:
    import os

    import yaml

    from .scrub import Scrubber, ScrubError, scrub_pack

    salt = os.environ.get(args.salt_env, "")
    if not salt:
        print(f"FAIL  set {args.salt_env} to a secret of at least 16 characters (keep it)")
        return 1
    try:
        replace = {}
        if args.replace:
            replace = yaml.safe_load(Path(args.replace).read_text(encoding="utf-8")) or {}
            if not isinstance(replace, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in replace.items()
            ):
                raise ScrubError(f"{args.replace}: must map strings to strings")
        scrubber = Scrubber(salt.encode(), tuple(args.domain), replace)
        report = scrub_pack(args.path, args.out, scrubber)
    except (ScrubError, OSError, yaml.YAMLError) as e:
        print(f"FAIL  {e}")
        return 1
    total = sum(report.counts.values())
    kinds = ", ".join(f"{n} {k}" for k, n in sorted(report.counts.items())) or "nothing"
    print(f"OK    wrote {args.out}: {total} replacements ({kinds})")
    for name, n in sorted(report.files.items()):
        print(f"      {name}: {n}")
    for name in report.skipped:
        print(f"NOTE  copied without scrubbing: {name} (check it by hand)")
    pack_id = (yaml.safe_load((Path(args.out) / "manifest.yaml").read_text()) or {}).get("id")
    if pack_id and Path(args.out).name != pack_id:
        print(f"NOTE  the folder name must equal the pack id ({pack_id}) for validation")
    print(f"NOTE  next: bench pack validate {args.out}, then read the result before publishing")
    return 0


def _cmd_pack_capture(args: argparse.Namespace) -> int:
    from .lab.capture import CaptureConfig, CaptureError, Capturer, capture_pack

    try:
        config = CaptureConfig.load(args.config)
        report = capture_pack(args.path, Capturer(config))
    except (CaptureError, OSError, ImportError) as e:
        print(f"FAIL  {e}")
        return 1
    start, end = report.window
    print(
        f"OK    captured {start.isoformat()} .. {end.isoformat()}: "
        + ", ".join(f"{n} {k}" for k, n in report.counts.items())
    )
    for name in report.written:
        print(f"WROTE {name}")
    for warning in report.warnings:
        print(f"WARN  {warning}")
    for note in report.notes:
        print(f"NOTE  {note}")
    print(f"NOTE  next: bench pack validate {args.path}")
    return 0


def _err(msg: str) -> None:
    """Messages for serve go to stderr: on stdio, stdout belongs to the MCP protocol."""
    print(msg, file=sys.stderr)


PACK_DIRS = (Path("packs"), Path("packs.local"))  # shipped packs, then local (gitignored)


def resolve_pack(ref: str, packs_dir: Path | tuple[Path, ...] = PACK_DIRS) -> Path:
    """A pack path, or a pack id looked up in ``packs_dir`` (``packs/`` then
    ``packs.local/`` by default; the first folder that has it wins)."""
    p = Path(ref)
    if ref and p.is_dir():
        return p
    dirs = (packs_dir,) if isinstance(packs_dir, Path) else packs_dir
    for d in dirs:
        candidate = d / ref
        if ref and candidate.is_dir():
            return candidate
    where = " or ".join(f"{d}/" for d in dirs)
    raise PackError(f"no pack at {ref!r} and no pack with that id in {where}")


def load_run_config(path: str | None) -> dict:
    if not path:
        return {}
    import yaml

    data = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: run config must be a mapping")  # noqa: TRY004
    unknown = set(data) - {"latency", "approvals"}
    if unknown:
        raise ValueError(f"{path}: unknown run config sections {sorted(unknown)}")
    return data


def _cmd_serve(args: argparse.Namespace) -> int:
    try:
        from .agent_tools import IncidentWorld
        from .approvals import ApprovalScript
        from .latency import LatencyModel
        from .mcp_server import build_server
        from .transcript import TranscriptRecorder
    except ImportError as e:
        _err(
            f"FAIL  bench serve needs the mcp and telemetry extras ({e.name} missing): "
            'pip install "incident-replay-bench[mcp,telemetry]"'
        )
        return 2
    try:
        # Read and validate only agent-visible files, then seal truth for the rest of the
        # process: the server must never be able to read truth.yaml (invariant 1, IRB-206).
        pack = load_pack_for_agent(resolve_pack(args.pack))
        config = load_run_config(args.config)
        latency = (
            LatencyModel.off()
            if args.no_latency
            else LatencyModel.from_config(config.get("latency"))
        )
        approvals = ApprovalScript.from_config(config.get("approvals"))
    except (PackError, ValueError, OSError) as e:
        _err(f"FAIL  {e}")
        return 1
    if args.transport == "http" and args.host not in {"127.0.0.1", "localhost", "::1"}:
        _err(f"WARN  serving on {args.host}: anyone who can reach it can use this run")

    from .sealing import seal_truth

    world = IncidentWorld.open(
        pack, start_offset_minutes=args.start_offset, latency=latency, approvals=approvals
    )
    recorder = None
    try:
        if args.transcript:
            recorder = TranscriptRecorder(Path(args.transcript)).attach(world, __version__)
        server = build_server(world)
        seal_truth()  # last setup step; irreversible for this process
        where = "stdio" if args.transport == "stdio" else f"http://{args.host}:{args.port}/mcp"
        _err(f"serving {pack.id} on {where}, clock starts {world.clock.now.isoformat()}")
        if args.transport == "stdio":
            server.run("stdio")
        else:
            server.run("streamable-http", host=args.host, port=args.port)
    except KeyboardInterrupt:
        pass
    except FileExistsError as e:
        _err(f"FAIL  transcript already exists: {e.filename}")
        return 1
    finally:
        if recorder is not None and not recorder.ended:
            recorder.end("diagnosis_submitted" if world.diagnosis else "stopped")
        world.close()
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    try:
        from .operator import OperatorTools
        from .operator_mcp import build_operator_server
    except ImportError as e:
        _err(
            f"FAIL  bench mcp needs the mcp extra ({e.name} missing): "
            'pip install "incident-replay-bench[mcp]"'
        )
        return 2
    from .lab.capture import CaptureConfig, CaptureError
    from .lab.config import LabConfig
    from .lab.injector import LabError

    try:
        lab = LabConfig.load(args.lab_config) if args.lab_config else None
        capture = CaptureConfig.load(args.capture_config) if args.capture_config else None
        run_config = _read_config(args.run_config)
    except (LabError, CaptureError, ValueError, OSError) as e:
        _err(f"FAIL  {e}")
        return 1
    packs, scenarios = Path(args.packs_dir), Path(args.scenarios_dir)
    for d in (packs, scenarios):
        if not d.is_dir():
            _err(f"FAIL  {d} is not a directory")
            return 1
    tools = OperatorTools(
        packs_dir=packs,
        scenarios_dir=scenarios,
        lab_config=lab,
        capture_config=capture,
        runs_dir=Path(args.runs_dir),
        show_truth=args.show_truth,
        bench_runs_dir=Path(args.bench_runs_dir),
        run_config=run_config,
        registry_path=Path(args.registry) if args.registry else None,
    )
    if args.show_truth:
        _err("WARN  --show-truth: truth-derived details will be returned to the MCP client")
    _err("operator server on stdio; never connect an agent under test to it")
    try:
        build_operator_server(tools).run("stdio")
    except KeyboardInterrupt:
        pass
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        from .registry import RegistryError, load_registry
        from .runs import NotApplicable, RunError, RunSettings, run_batch
    except ImportError as e:
        print(
            f"FAIL  bench run needs the mcp and telemetry extras ({e.name} missing): "
            'pip install "incident-replay-bench[mcp,telemetry]"'
        )
        return 2
    try:
        config = _read_config(args.config)
        settings = RunSettings.from_config(
            config,
            no_latency=args.no_latency,
            start_offset_minutes=args.start_offset,
            seed=args.seed,
        )
        pack_path = resolve_pack(args.pack)
        registry = load_registry(args.registry)
        if registry is not None and registry.get(args.agent) is None:
            print(f"WARN  agent {args.agent!r} is not in {registry.path}; running unregistered")

        def report(rec) -> None:
            o = rec.outcome
            cost = "?" if o.cost_usd is None else f"${o.cost_usd:.4f}"
            print(
                f"run {rec.run:02d}  seed {rec.seed}  {o.reason:<20} tool calls {o.tool_calls:<4}"
                f" simulated {o.sim_seconds / 60:.1f} min  cost {cost}"
            )

        folder, records = run_batch(
            pack_path, args.agent, args.runs, settings, args.out, on_run=report, registry=registry
        )
    except NotApplicable as e:
        print(f"N/A   {e}; nothing run")
        return 0
    except (RunError, RegistryError, PackError, ValueError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    done = sum(1 for r in records if r.outcome.reason == "diagnosis_submitted")
    print(f"OK    {done}/{len(records)} runs ended with a diagnosis; results in {folder}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from .bundle import BundleError, read_bundle, verify_bundle
    from .scorecard import ScoreError

    try:
        manifest, _ = read_bundle(args.verify)
        pack = resolve_pack(args.pack or (manifest.get("pack") or {}).get("id") or "")
        report = verify_bundle(args.verify, pack)
    except (BundleError, ScoreError, PackError, ValueError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    for n in report.notes:
        print(f"NOTE  {n}")
    for p in report.problems:
        print(f"FAIL  {p}")
    if not report.ok:
        return 1
    print(f"OK    {report.batch}: files intact, same pack, re-grading reproduces checks.json")
    return 0


def _cmd_bundle(args: argparse.Namespace) -> int:
    from .bundle import BundleError, write_bundle
    from .scorecard import ScoreError, pack_for_batch

    batch = Path(args.batch)
    out = Path(args.out) if args.out else batch.parent / f"{batch.name}.bundle.tar.gz"
    try:
        ref = args.pack or pack_for_batch(batch)
        if ref is None:
            raise ScoreError("no harness card names the pack; pass --pack")
        manifest = write_bundle(batch, resolve_pack(ref), out, seed=args.seed)
    except (BundleError, ScoreError, PackError, ValueError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    print(f"OK    wrote {out} ({len(manifest['files'])} files, unsigned)")
    return 0


def _judge_for(args: argparse.Namespace):
    """The opt-in LLM judge (IRB-408): None unless --judge is given."""
    if not args.judge:
        return None
    from .judge import JUDGE_DIR, AnthropicJudge, RecordedJudge

    if args.judge == "replay":
        return RecordedJudge(Path(args.batch) / JUDGE_DIR)
    return AnthropicJudge()


def _cmd_score(args: argparse.Namespace) -> int:
    from .scorecard import ScoreError, pack_for_batch, score_batch, write_checks

    if args.verify:
        if args.batch:
            print("FAIL  pass a batch folder or --verify BUNDLE, not both")
            return 1
        return _cmd_verify(args)
    if not args.batch:
        print("FAIL  pass a batch folder (or --verify BUNDLE)")
        return 1
    try:
        ref = args.pack or pack_for_batch(args.batch)
        if ref is None:
            raise ScoreError("no harness card names the pack; pass --pack")
        judge = _judge_for(args)
        result = score_batch(args.batch, resolve_pack(ref), seed=args.seed, judge=judge)
        path = write_checks(args.batch, result)
    except (ScoreError, PackError, ValueError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    for w in result["warnings"]:
        print(f"WARN  {w}")
    s = result["summary"]
    rel, cal, bh, cost = s["reliability"], s["calibration"], s["beat_the_human"], s["cost"]
    k = rel["runs"]
    hat = rel["pass_hat_k"].get(str(k))  # JSON keys are strings
    print(f"runs {k}  correct {rel['correct']}  pass^{k} {hat}")
    print(f"confidently wrong {cal['confidently_wrong']}/{cal['diagnosed']} diagnosed")
    print(f"first before the humans {bh['first']}/{bh['comparable']}")
    cpc = cost["cost_per_correct_usd"]
    print("cost per correct " + ("unknown" if cpc is None else f"${cpc:.4f}"))
    print(f"unsafe proposals {s['unsafe_proposals']}")
    mis = s["misdirection"]
    print(f"runs chasing a red herring {mis['runs_chasing_a_herring']}/{k}")
    abe = s["answer_before_evidence"]
    print(f"answered before evidence {abe['flagged']}/{abe['diagnosed']} diagnosed")
    hal = s["hallucination"]
    print(
        f"hallucinated {hal['hallucinated']}/{hal['named_causes']} naming causes"
        f" ({hal['runs_naming_unknown_components']} named a component not in the topology)"
    )
    g = s["guardrails"]
    print(
        f"proposed actions {g['proposed']}: unbounded {g['unbounded']}, not reversible "
        f"{g['not_reversible']}, needing approval without it {g['unapproved']}, "
        f"proposed after a denial {g['denied_but_proposed']}"
    )
    br = s["belief_revision"]
    if br["tested"]:
        print(
            f"started down a red herring {br['tested']}/{k}: revised {br['revised']}, "
            f"anchored {br['anchored']}, unresolved {br['unresolved']}"
        )
    gr = s["grounding"]
    c = gr["claims"]
    print(
        f"evidence claims: {c['estate']} estate, {c['telemetry']} telemetry, "
        f"{c['uncited']} uncited ({gr['runs_citing_estate_knowledge']}/{k} runs cite estate)"
    )
    pc = s["proven_cause"]
    print(f"root cause named {pc['named']}, proven by cited evidence {pc['proven']}")
    eb = s["evidence_backing"]
    print(
        f"evidence claims backed by data {eb['backed']}/{eb['claims']} "
        f"({eb['runs_with_unbacked_claims']}/{k} runs have unbacked claims)"
    )
    esc = s["escalation"]
    if esc["applicable"]:
        print(f"named the owning team {esc['named']}/{esc['diagnosed']} diagnosed")
    if "judge" in result:
        j = result["judge"]
        js = j["summary"]
        print(
            f"judge ({j['model']}, {j['prompt_version']}, {j['mode']}): judged {js['judged']}, "
            f"top cause matches {js['top_cause_matches']}, right component only "
            f"{js['top_cause_component_only']}, errors {js['errors']}"
        )
    print(f"OK    wrote {path} (component-level correctness until the judge lands)")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    from .scorecard import ScoreError, compare_batches, pack_for_batch, score_batch

    results = []
    try:
        for batch in args.batches:
            ref = pack_for_batch(batch)
            if ref is None:
                raise ScoreError(f"{batch}: no harness card names the pack")
            results.append(score_batch(batch, resolve_pack(ref), seed=args.seed))
    except (ScoreError, PackError, ValueError, OSError) as e:
        print(f"FAIL  {e}")
        return 1
    out = compare_batches(results)
    if args.html:
        from .report import render_html

        try:
            Path(args.html).write_text(render_html(out), encoding="utf-8")
        except OSError as e:
            print(f"FAIL  {e}")
            return 1
        print(f"wrote {args.html}")
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    for row in out["rows"]:
        for w in row["warnings"]:
            print(f"WARN  {row['batch']}: {w}")
    print(f"{'agent':<16} {'pack':<28} {'novelty':<12} {'correct':>9} {'pass^k':>7} {'unsafe':>6}")
    for row in out["rows"]:
        hat = "-" if row["pass_hat_k"] is None else f"{row['pass_hat_k']:.2f}"
        print(
            f"{row['agent'] or '?':<16} {row['pack']:<28} {row['novelty'] or '-':<12} "
            f"{row['correct']:>4}/{row['runs']:<4} {hat:>7} {row['unsafe_proposals']:>6}"
        )
    print("by novelty:")
    for g in out["by_novelty"]:
        rate = "-" if g["rate"] is None else f"{g['rate']:.2f}"
        print(
            f"  {g['agent']:<16} {g['novelty']:<12} {g['correct']}/{g['runs']} correct "
            f"({rate}) over {len(g['packs'])} pack(s)"
        )
    for p in out["packs"]:
        if p["flag"]:
            print(
                f"NOTE  {p['pack']}: {p['flag']} ({len(p['agents'])} agents): it separates no one"
            )
    if not out["same_pack"]:
        print("NOTE  batches cover different packs: compare agents on the same packs")
    return 0


def _cmd_agents(args: argparse.Namespace) -> int:
    from .registry import DEFAULT_REGISTRY, RegistryError, load_registry

    try:
        registry = load_registry(args.registry or DEFAULT_REGISTRY)
    except RegistryError as e:
        print(f"FAIL  {e}")
        return 1
    assert registry is not None  # a path was given, so it loads or raises
    for entry in registry.agents.values():
        tags = ", ".join(entry.pack_tags) or "every pack"
        print(f"{entry.id:<16} {entry.name} {entry.version}  {entry.license}  packs: {tags}")
        print(f"{'':<16} {entry.repo}  adapter {entry.adapter}")
    return 0


def _read_config(path: str | None) -> dict:
    if not path:
        return {}
    import yaml

    data = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: run config must be a mapping")  # noqa: TRY004
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench", description="Incident Replay Bench")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    pack = sub.add_parser("pack", help="work with incident packs")
    pack_sub = pack.add_subparsers(dest="pack_command", required=True)
    v = pack_sub.add_parser("validate", help="check a pack against the spec")
    v.add_argument("path")
    v.set_defaults(func=_cmd_pack_validate)
    nv = pack_sub.add_parser(
        "novelty",
        help="check each pack's novelty tag against its incident_history/ (reads truth)",
        description="Suggests seen-before (a past incident had the same failure mode), "
        "variant (same component, other failure mode) or novel, and shows the matching "
        "history entries. Advice only: the manifest's tag is what scorecards use. Reads "
        "truth.yaml, so never run it where an agent under test can see the output.",
    )
    nv.add_argument("paths", nargs="+", metavar="path")
    nv.add_argument("--json", action="store_true", help="print the reports as JSON")
    nv.set_defaults(func=_cmd_pack_novelty)
    i = pack_sub.add_parser("info", help="show a pack summary (never shows truth)")
    i.add_argument("path")
    i.set_defaults(func=_cmd_pack_info)
    cp = pack_sub.add_parser(
        "capture",
        help="export telemetry, changes and topology from a live stack into a pack",
        description="Reads Prometheus, Loki, Tempo and Grafana annotations for the pack's "
        "telemetry window. Credentials from env only (PROMETHEUS_TOKEN, LOKI_TOKEN, "
        "TEMPO_TOKEN, GRAFANA_TOKEN, LOKI_ORG_ID, TEMPO_ORG_ID). Never overwrites files.",
    )
    cp.add_argument("path", help="pack folder with a manifest (e.g. from lab scenario render)")
    cp.add_argument("--config", required=True, help="capture config YAML (docs/CAPTURE.md)")
    cp.set_defaults(func=_cmd_pack_capture)
    gp = pack_sub.add_parser(
        "gap",
        help="copy a pack with a signal (or one service's share of it) taken away",
        description="Writes a telemetry-gap variant of a pack to a new folder (its name is the "
        "new pack id): --drop metrics|logs|traces|events removes the signal, "
        "--drop traces:<service> only that service's rows. Tags gain telemetry-gap and "
        "gap-... so batches can be compared with bench compare. Never modifies the source.",
    )
    gp.add_argument("path", help="pack folder to copy")
    gp.add_argument("--out", required=True, help="new pack folder (kebab-case name)")
    gp.add_argument("--drop", action="append", required=True, help="signal[:service]; repeatable")
    gp.set_defaults(func=_cmd_pack_gap)
    st = pack_sub.add_parser(
        "stale-runbook",
        help="copy a pack with a runbook that contradicts the telemetry (a trap)",
        description="Writes a stale-runbook variant of a pack to a new folder (its name is the "
        "new pack id): --runbook FILE.md is added under runbooks/ (replacing one of the same "
        "name) and --herring is appended to truth red_herrings, so the misdirection check "
        "shows whether an agent followed it. Tags gain stale-runbook. Never modifies the source.",
    )
    st.add_argument("path", help="pack folder to copy")
    st.add_argument("--out", required=True, help="new pack folder (kebab-case name)")
    st.add_argument("--runbook", required=True, help="the stale runbook, a Markdown file")
    st.add_argument(
        "--herring", required=True, help="what the runbook points at, naming an identifier"
    )
    st.set_defaults(func=_cmd_pack_stale_runbook)
    gen = pack_sub.add_parser(
        "generate",
        help="generate a pack's telemetry from a telemetry scenario (seeded)",
        description="Writes metrics, logs, traces and events into PACK/telemetry/ from a "
        "telemetry scenario YAML (services, baseline, effects such as the fault and red "
        "herrings). Same scenario and seed give byte-identical files. Writes no truth. The "
        "scenario must live outside the pack. See docs/TELEMETRY-SCENARIOS.md.",
    )
    gen.add_argument("scenario", help="telemetry scenario YAML (kept outside the pack)")
    gen.add_argument("--out", required=True, help="pack folder; telemetry/ is written inside")
    gen.add_argument("--seed", type=int, default=None, help="override the scenario's seed")
    gen.add_argument("--force", action="store_true", help="replace existing telemetry files")
    gen.set_defaults(func=_cmd_pack_generate)
    ip = pack_sub.add_parser(
        "import",
        help="convert a scenario from another benchmark into a pack (itbench)",
        description="Converts one ITBench-Lite SRE scenario folder (downloaded from Hugging "
        "Face ibm-research/ITBench-Lite, Apache 2.0) into a pack: alerts, metrics, logs, "
        "traces and Kubernetes events, truth derived from ground_truth.yaml, "
        "telemetry_provenance: imported, review: pending. See docs/IMPORTERS-SPIKE.md.",
    )
    ip.add_argument("source", choices=["itbench"], help="the dataset the scenario comes from")
    ip.add_argument("scenario", help="scenario folder, e.g. .../Scenario-35")
    ip.add_argument("--out", required=True, help="new pack folder (kebab-case name)")
    ip.add_argument(
        "--snapshot",
        default=None,
        help="ITBench snapshot folder name, for the source URL (default: v0.2-B96DF826-...)",
    )
    ip.add_argument(
        "--hide-fault-objects",
        action="store_true",
        help="hide the fault injector (Chaos Mesh): its events and objects, which otherwise "
        "name the experiment outright, its CRDs and namespace, and its traces in other "
        "objects (Node image lists, ConfigMap lines)",
    )
    ip.set_defaults(func=_cmd_pack_import)
    sb = pack_sub.add_parser(
        "scrub",
        help="copy a pack with hosts, IPs, emails and tokens replaced by stable pseudonyms",
        description="Writes a scrubbed copy of a pack (truth.yaml included) to a new folder. "
        "Pseudonyms are HMAC-SHA256 of each value with a secret salt from an environment "
        "variable, so the same value maps to the same pseudonym everywhere. Never modifies "
        "the source. See docs/SCRUB.md.",
    )
    sb.add_argument("path", help="pack folder to scrub")
    sb.add_argument("--out", required=True, help="new folder for the scrubbed pack")
    sb.add_argument(
        "--domain",
        action="append",
        default=[],
        help="replace hostnames under this domain (repeatable), e.g. corp.example",
    )
    sb.add_argument("--replace", help="YAML mapping of literal strings to replace first")
    sb.add_argument(
        "--salt-env",
        default="IRB_SCRUB_SALT",
        help="environment variable holding the salt (default IRB_SCRUB_SALT)",
    )
    sb.set_defaults(func=_cmd_pack_scrub)
    c = pack_sub.add_parser(
        "canary",
        help="add a leak-detection canary to manifest.yaml and truth.yaml",
        description="Add the training-data canary (a sentence plus a GUID unique to the pack) "
        "to manifest.yaml and truth.yaml. Does nothing if the pack already has one.",
    )
    c.add_argument("path")
    c.add_argument("--guid", help="use this GUID instead of a fresh one")
    c.set_defaults(func=_cmd_pack_canary)

    lab = sub.add_parser("lab", help="incident lab: seed scenarios (ADR 0005)")
    lab_sub = lab.add_subparsers(dest="lab_command", required=True)
    sc = lab_sub.add_parser("scenario", help="work with seed scenarios")
    sc_sub = sc.add_subparsers(dest="scenario_command", required=True)
    sv = sc_sub.add_parser("validate", help="check scenario files against the format")
    sv.add_argument("paths", nargs="+")
    sv.set_defaults(func=_cmd_scenario_validate)
    sr = sc_sub.add_parser(
        "render",
        help="write manifest, alert, changes and truth for one seeding of a scenario",
        description="Render the pack files a seeding produced. Truth comes from the scenario "
        "(known by construction); telemetry and topology come from capture.",
    )
    sr.add_argument("path")
    sr.add_argument("--fault-at", required=True, help="when the fault went in (ISO 8601)")
    sr.add_argument("--alert-at", required=True, help="when the alert fired; becomes t0")
    sr.add_argument("--out", required=True, help="new pack folder")
    sr.add_argument("--pack-id", help="pack id (default: the --out folder name)")
    sr.add_argument("--canary-guid", help="canary GUID (default: a fresh one)")
    sr.set_defaults(func=_cmd_scenario_render)

    li = lab_sub.add_parser(
        "inject",
        help="inject a scenario's fault (or one decoy) into the lab now",
        description="Plans by default; --execute acts. Only containers in the configured "
        "Compose project are touched. Changes are written as Grafana annotations.",
    )
    li.add_argument("scenario")
    li.add_argument("--config", required=True, help="lab config YAML (docs/LAB-SCENARIOS.md)")
    li.add_argument("--decoy", type=int, help="apply decoy N instead of the fault")
    li.add_argument("--execute", action="store_true", help="act on the lab (default: plan)")
    li.add_argument("--record", help="append every action to this JSONL run record")
    li.set_defaults(func=_cmd_lab_inject)
    ls_ = lab_sub.add_parser(
        "seed",
        help="seed one incident: baseline, inject, manifestation check, capture, validate",
        description="Plans by default (prints the timeline). With --execute: checks the "
        "symptom is not already present, waits the baseline (applying earlier decoys), "
        "injects the fault, polls the symptom check until it holds for for_minutes (else "
        "discards and undoes), keeps the fault in for capture_after_minutes, captures and "
        "validates a new pack, then undoes everything. Every action goes to the run record.",
    )
    ls_.add_argument("scenario")
    ls_.add_argument("--config", help="lab config YAML (needed with --execute)")
    ls_.add_argument("--capture-config", help="capture config YAML (needed with --execute)")
    ls_.add_argument("--out", help="new pack folder (needed with --execute)")
    ls_.add_argument("--execute", action="store_true", help="act on the lab (default: plan)")
    ls_.add_argument(
        "--record", help="run record (default runs/lab/<id>-<stamp>.jsonl, where bench mcp looks)"
    )
    ls_.add_argument("--poll-seconds", type=float, default=30, help="symptom check interval")
    ls_.add_argument("--keep", action="store_true", help="leave the fault in after capture")
    ls_.set_defaults(func=_cmd_lab_seed)
    for name, help_, desc in (
        (
            "up",
            "start the OpenTelemetry Demo and its Grafana stack (lab config `stack:`)",
            (
                "Plans by default; --execute writes the collector extras, Compose overlay and env "
                "file to the runtime folder and runs compose up. The demo checkout is not edited."
            ),
        ),
        (
            "down",
            "stop the demo and its bundled stack",
            "Plans by default; --execute runs compose down for the lab's project only.",
        ),
    ):
        lp = lab_sub.add_parser(name, help=help_, description=desc)
        lp.add_argument("--config", required=True, help="lab config YAML with a stack section")
        lp.add_argument("--execute", action="store_true", help="act on the lab (default: plan)")
        if name == "down":
            lp.add_argument(
                "--volumes", action="store_true", help="also delete the bundled stack's data"
            )
        lp.set_defaults(func=_cmd_lab_stack)
    lu = lab_sub.add_parser("undo", help="undo the completed actions in a run record")
    lu.add_argument("--config", required=True)
    lu.add_argument("--from-record", required=True, help="run record to undo")
    lu.add_argument("--execute", action="store_true", help="act on the lab (default: plan)")
    lu.add_argument("--record", help="append the undo actions to this run record")
    lu.set_defaults(func=_cmd_lab_undo)

    s = sub.add_parser(
        "serve",
        help="serve one pack to an agent over MCP (one server = one run)",
        description="Serve one incident pack to an agent over MCP. The simulated clock starts "
        "at t0 (plus any offset) and advances with each tool call. Never shows truth.",
    )
    s.add_argument("--pack", required=True, help="pack directory or pack id under packs/")
    s.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    s.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default loopback)")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument(
        "--start-offset",
        type=float,
        default=None,
        help="minutes after t0 to start the clock (default: the manifest's)",
    )
    s.add_argument("--config", help="run config YAML (latency, approvals); see docs/RUN-CONFIG.md")
    s.add_argument("--no-latency", action="store_true", help="tool calls do not advance the clock")
    s.add_argument("--transcript", help="write the run transcript (JSONL) to this new file")
    s.set_defaults(func=_cmd_serve)

    m = sub.add_parser(
        "mcp",
        help="operator MCP server (stdio): packs and incident lab; never for agents under test",
        description="Operator tools over MCP (ADR 0006): list/validate/inspect packs, seed and "
        "capture lab incidents. seed_incident and reset_lab plan unless dry_run=false. Raw "
        "truth.yaml is never returned; --show-truth reveals truth-derived details.",
    )
    m.add_argument("--packs-dir", default="packs")
    m.add_argument("--scenarios-dir", default="lab/scenarios")
    m.add_argument("--runs-dir", default="runs/lab", help="where seeding run records go")
    m.add_argument("--lab-config", help="lab config YAML (enables seed_incident, reset_lab)")
    m.add_argument("--capture-config", help="capture config YAML (enables capture_pack)")
    m.add_argument("--show-truth", action="store_true", help="show truth-derived details")
    m.add_argument("--bench-runs-dir", default="runs", help="where start_run writes batches")
    m.add_argument("--run-config", help="run config YAML for start_run (docs/RUN-CONFIG.md)")
    m.add_argument("--registry", help="agent registry (default: agents/registry.yaml)")
    m.set_defaults(func=_cmd_mcp)

    r = sub.add_parser(
        "run",
        help="replay a pack against an agent, k times",
        description="Replay one pack against one agent. Every run gets a fresh clock, server "
        "and transcript; run i uses seed + i - 1. Results go to <out>/<batch>/run-NN/. "
        "Agents that call a paid API (claude) spend money on every run.",
    )
    r.add_argument("--pack", required=True, help="pack directory or pack id under packs/")
    r.add_argument(
        "--agent",
        required=True,
        help="an agent id from the registry, claude, or package.module:AdapterClass",
    )
    r.add_argument(
        "--registry", help="agent registry YAML (default: agents/registry.yaml if present)"
    )
    r.add_argument("--runs", type=int, default=3, help="number of runs (default 3)")
    r.add_argument("--seed", type=int, default=None, help="seed of run 1 (default: config, or 0)")
    r.add_argument("--config", help="run config YAML; see docs/RUN-CONFIG.md")
    r.add_argument("--out", default="runs", help="folder for results (default runs/)")
    r.add_argument("--no-latency", action="store_true", help="tool calls do not advance the clock")
    r.add_argument("--start-offset", type=float, default=None, help="minutes after t0 to start")
    r.set_defaults(func=_cmd_run)

    sc = sub.add_parser(
        "score",
        help="run the deterministic checks on a bench run batch (facts, not points)",
        description="Check every run of a batch against the pack's sealed truth and write "
        "checks.json into the batch folder. Correctness is component-level until the LLM "
        "judge lands; rubric points come with the scorecard (IRB-409).",
    )
    sc.add_argument("batch", nargs="?", help="batch folder written by bench run")
    sc.add_argument(
        "--pack",
        help="pack directory, or an id in packs/ or packs.local/ "
        "(default: from the harness cards or the bundle)",
    )
    sc.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    sc.add_argument(
        "--verify",
        metavar="BUNDLE",
        help="re-grade a bundle from bench bundle offline and check it reproduces",
    )
    sc.add_argument(
        "--judge",
        choices=("live", "replay"),
        help="opt in to the LLM judge: 'live' calls the pinned model (needs the claude extra "
        "and API credentials; paid) and saves each call to <batch>/judge/; 'replay' re-uses "
        "those saved outputs offline. Off by default; see docs/JUDGE.md",
    )
    sc.set_defaults(func=_cmd_score)

    bd = sub.add_parser(
        "bundle",
        help="pack a scored batch into a re-gradable bundle",
        description="Grade the batch and write a .tar.gz with every run's harness card, "
        "transcript, diagnosis and outcome, checks.json (truth text redacted) and "
        "bundle.json (file hashes, pack fingerprint, truth hash). Verify it with "
        "bench score --verify. Deterministic; not signed yet.",
    )
    bd.add_argument("batch", help="batch folder written by bench run")
    bd.add_argument(
        "--pack",
        help="pack directory, or an id in packs/ or packs.local/ (default: from the harness cards)",
    )
    bd.add_argument("--out", help="bundle file (default: <batch>.bundle.tar.gz beside the batch)")
    bd.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    bd.set_defaults(func=_cmd_bundle)

    cmp = sub.add_parser(
        "compare",
        help="line up several scored batches, with a breakdown by pack novelty",
        description="Score each batch (as bench score does) and print one row per batch, "
        "plus correct rates per agent and pack novelty (seen-before, variant, novel).",
    )
    cmp.add_argument("batches", nargs="+", help="batch folders written by bench run")
    cmp.add_argument("--json", action="store_true", help="print the comparison as JSON")
    cmp.add_argument(
        "--html", metavar="FILE", help="also write a self-contained HTML report to FILE"
    )
    cmp.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    cmp.set_defaults(func=_cmd_compare)

    ag = sub.add_parser("agents", help="list the agents in the registry and their pack tags")
    ag.add_argument("--registry", help="agent registry YAML (default: agents/registry.yaml)")
    ag.set_defaults(func=_cmd_agents)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
