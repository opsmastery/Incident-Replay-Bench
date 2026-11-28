"""`bench` command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import PACK_SPEC_VERSION, __version__
from .canary import CanaryError, add_canary
from .leaks import scan_pack
from .pack import PackError, load_pack, load_pack_for_agent, validate_pack
from .telemetry_layout import parquet_checks_available


def _cmd_pack_validate(args: argparse.Namespace) -> int:
    problems = validate_pack(args.path)
    if problems:
        for p in problems:
            print(f"FAIL  {p}")
        return 1
    print(f"OK    {args.path} is a valid pack (spec v{PACK_SPEC_VERSION})")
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
    if not parquet_checks_available() and any(Path(args.path, "telemetry").glob("*.parquet")):
        print('NOTE  Parquet telemetry not checked; install "incident-replay-bench[telemetry]"')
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


def _err(msg: str) -> None:
    """Messages for serve go to stderr: on stdio, stdout belongs to the MCP protocol."""
    print(msg, file=sys.stderr)


def resolve_pack(ref: str, packs_dir: Path = Path("packs")) -> Path:
    """A pack path, or a pack id looked up in ``packs_dir``."""
    p = Path(ref)
    if p.is_dir():
        return p
    candidate = packs_dir / ref
    if candidate.is_dir():
        return candidate
    raise PackError(f"no pack at {ref!r} and no pack with that id in {packs_dir}/")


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


def _cmd_run(args: argparse.Namespace) -> int:
    print("bench run is not implemented yet (Sprint 3). See docs/SPRINTS.md.")
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench", description="Incident Replay Bench")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    pack = sub.add_parser("pack", help="work with incident packs")
    pack_sub = pack.add_subparsers(dest="pack_command", required=True)
    v = pack_sub.add_parser("validate", help="check a pack against the spec")
    v.add_argument("path")
    v.set_defaults(func=_cmd_pack_validate)
    i = pack_sub.add_parser("info", help="show a pack summary (never shows truth)")
    i.add_argument("path")
    i.set_defaults(func=_cmd_pack_info)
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

    r = sub.add_parser("run", help="replay a pack against an agent")
    r.add_argument("--pack", required=True)
    r.add_argument("--agent", required=True)
    r.add_argument("--runs", type=int, default=3)
    r.set_defaults(func=_cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
