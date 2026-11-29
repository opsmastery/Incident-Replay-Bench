"""``bench pack gap``: a copy of a pack with telemetry taken away (telemetry-gap variants).

Real estates have patchy telemetry: a service without traces, logs that never shipped.
A gap variant drops one or more signals from an existing pack so the same incident can be
replayed with less to go on, and ``bench compare`` shows how much each agent's results
fall off.

Drop specs:

- ``metrics``, ``logs``, ``traces``, ``events``: the whole signal (its file is removed);
- ``<signal>:<service>``: only that service's rows (``traces:payment`` drops the payment
  service's spans, leaving its callers' spans with no children there, as an uninstrumented
  service would).

Everything else (alert, changes, topology, runbooks, history, truth) is copied unchanged.
The new pack's ``id`` is its folder name; its harness-only ``tags`` gain
``telemetry-gap`` and one ``gap-...`` tag per drop, so batches can be grouped by variant.
Truth is copied as is: if its ``expected_evidence`` names the dropped signal, review it
(the report lists what to check). The source pack is never modified.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SIGNALS = ("metrics", "logs", "traces", "events")
_SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class VariantError(ValueError):
    pass


@dataclass(frozen=True)
class Drop:
    signal: str
    service: str | None = None

    @classmethod
    def parse(cls, spec: str) -> Drop:
        signal, _, service = spec.strip().partition(":")
        if signal not in SIGNALS:
            raise VariantError(f"drop {spec!r}: signal must be one of {', '.join(SIGNALS)}")
        if _ and not _SERVICE.match(service):
            raise VariantError(f"drop {spec!r}: name a service after the colon")
        return cls(signal, service or None)

    @property
    def tag(self) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", (self.service or "").lower()).strip("-")
        return f"gap-{self.signal}" + (f"-{slug}" if slug else "")

    def __str__(self) -> str:
        return self.signal + (f":{self.service}" if self.service else "")


@dataclass
class GapReport:
    dropped: dict[str, int] = field(default_factory=dict)  # drop spec -> rows removed
    removed_files: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)  # things a person should check

    def to_dict(self) -> dict[str, Any]:
        return {
            "dropped": self.dropped,
            "removed_files": self.removed_files,
            "review": self.review,
        }


def _drop_parquet(path: Path, service: str) -> int:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    if "service" not in table.column_names:
        raise VariantError(f"{path.name} has no service column")
    keep = pc.invert(pc.fill_null(pc.equal(table["service"], service), False))
    kept = table.filter(keep)
    pq.write_table(kept, path)
    return table.num_rows - kept.num_rows


def _drop_events(path: Path, service: str) -> int:
    import json

    events = json.loads(path.read_text(encoding="utf-8"))
    kept = [e for e in events if e.get("service") != service]
    path.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
    return len(events) - len(kept)


def _rows(path: Path) -> int:
    if path.suffix == ".json":
        import json

        return len(json.loads(path.read_text(encoding="utf-8")))
    import pyarrow.parquet as pq

    return pq.ParquetFile(path).metadata.num_rows


def gap_pack(src: str | Path, dst: str | Path, drops: list[str]) -> GapReport:
    """Copy the pack at ``src`` to the new folder ``dst`` without the telemetry in
    ``drops``. Raises :class:`VariantError` when a drop removes nothing (a typo in a
    service name would otherwise give a variant identical to its source)."""
    src, dst = Path(src), Path(dst)
    if not (src / "manifest.yaml").is_file():
        raise VariantError(f"{src} is not a pack (no manifest.yaml)")
    if not drops:
        raise VariantError("name at least one signal to drop")
    parsed = [Drop.parse(d) for d in drops]
    if len(set(parsed)) != len(parsed):
        raise VariantError("the same drop is named twice")
    if dst.exists():
        raise VariantError(f"{dst} already exists; write the variant to a new folder")
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", dst.name):
        raise VariantError(f"{dst.name!r}: the folder name is the pack id and must be kebab-case")
    whole = {d.signal for d in parsed if d.service is None}
    if any(d.service and d.signal in whole for d in parsed):
        raise VariantError("a signal is dropped whole and per service: name it once")

    shutil.copytree(src, dst)
    report = GapReport()
    try:
        tel = dst / "telemetry"
        for d in parsed:
            name = "events.json" if d.signal == "events" else f"{d.signal}.parquet"
            path = tel / name
            if not path.is_file():
                raise VariantError(f"drop {d}: the pack has no telemetry/{name}")
            if d.service is None:
                report.dropped[str(d)] = _rows(path)
                path.unlink()
                report.removed_files.append(f"telemetry/{name}")
                continue
            n = (
                _drop_events(path, d.service)
                if d.signal == "events"
                else _drop_parquet(path, d.service)
            )
            if n == 0:
                raise VariantError(f"drop {d}: no {d.signal} from service {d.service!r}")
            report.dropped[str(d)] = n

        manifest_path = dst / "manifest.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        manifest["id"] = dst.name
        tags = list(manifest.get("tags") or [])
        for tag in ("telemetry-gap", *(d.tag for d in parsed)):
            if tag not in tags:
                tags.append(tag)
        manifest["tags"] = tags
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise

    if (tel / "README.md").is_file():
        report.review.append(
            "telemetry/README.md is agent-visible: make sure it doesn't list the dropped data"
        )
    report.review.append(
        "truth.yaml expected_evidence may cite the dropped signal; adjust it (with review) "
        "if the variant should be scored on the evidence that is left"
    )
    return report
