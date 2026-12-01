"""JSON Schemas shipped with the package (pack spec v0, the diagnosis format and checks.json)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from functools import cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator

SCHEMA_NAMES = (
    "manifest",
    "truth",
    "diagnosis",
    "events",
    "scenario",
    "checks",
    "telemetry-scenario",
)


def schema(name: str) -> dict[str, Any]:
    """Return a shipped JSON Schema by name: manifest, truth, diagnosis, events, scenario or
    checks."""
    if name not in SCHEMA_NAMES:
        raise ValueError(f"unknown schema {name!r}; expected one of {SCHEMA_NAMES}")
    path = resources.files("replay_bench").joinpath("schemas", f"{name}.schema.json")
    text = path.read_text()
    return json.loads(text)


@cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(schema(name))


def _jsonable(value: Any) -> Any:
    """YAML turns unquoted timestamps into datetimes; schemas expect strings."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def _location(path: Any) -> str:
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out


_REQUIRED_RE = re.compile(r"^'(?P<name>[^']+)' is a required property$")


def schema_problems(filename: str, name: str, data: Any) -> list[str]:
    """Validate ``data`` against schema ``name``; return sorted, located problem strings."""
    problems = []
    for err in _validator(name).iter_errors(_jsonable(data)):
        loc = _location(err.absolute_path)
        prefix = f"{filename}: {loc} " if loc else f"{filename}: "
        m = _REQUIRED_RE.match(err.message) if err.validator == "required" else None
        if m:
            problems.append(f"{prefix}missing field '{m['name']}'")
        else:
            problems.append(f"{prefix.rstrip()}: {err.message}" if loc else prefix + err.message)
    return sorted(problems)
