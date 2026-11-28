"""`bench` command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import PACK_SPEC_VERSION, __version__
from .pack import PackError, load_pack, validate_pack
from .telemetry_layout import parquet_checks_available


def _cmd_pack_validate(args: argparse.Namespace) -> int:
    problems = validate_pack(args.path)
    if problems:
        for p in problems:
            print(f"FAIL  {p}")
        return 1
    print(f"OK    {args.path} is a valid pack (spec v{PACK_SPEC_VERSION})")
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
