"""Pack leak scanner (IRB-211): agent-visible text that may give away the answer.

Run by ``bench pack validate`` (harness-side; it reads ``truth.yaml``, so it must never run
in an agent-facing process). Findings are **warnings**: telemetry and changes are supposed
to contain evidence, and only a human can tell evidence from a giveaway. Accept a finding
by adding it to the manifest's ``leak_allowlist`` with a reason.

Rules, applied to each text unit (a line of a runbook or history entry; one alert, change,
event or distinct log body together with its service fields):

- ``quotes-truth``: the unit contains a root cause's ``failure_mode`` or an
  ``accepted_phrasing`` word for word, or a run of 8 words from any truth text (triggers,
  contributing factors, expected evidence, timeline events).
- ``names-cause``: the unit names a root-cause component together with a cause keyword
  (a content word from that root cause's failure mode or accepted phrasings).
- ``fault-object``: a ``k8s/objects.jsonl`` object belongs to a fault injector (a Chaos
  Mesh experiment), or its labels or annotations name one. Needs no truth: such an object
  names the experiment outright.

Scanned: the manifest title, ``alert.json``, ``changes.json``, ``runbooks/*.md``,
``incident_history/*.md``, ``telemetry/events.json`` messages, distinct log bodies
(``logs.parquet``, needs pyarrow; bodies that differ only in numbers count once) and each
line of ``k8s/objects.jsonl`` (the object's strings, with kind, namespace and name).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import k8s
from .pack import Truth, load_truth

SHINGLE = 8
_WORD = re.compile(r"[a-z0-9]+")
_STOP_WORDS = """
a an and are as at be been by for from has have in into is it its of on or that the their
then there this to too was were when where which while with without after before during
over under than very more most less high low slow slowness latency error errors issue
issues problem service services system
"""
_STOP = frozenset(_STOP_WORDS.split())


@dataclass(frozen=True)
class Unit:
    location: str  # e.g. "changes.json[1]", "runbooks/checkout-api.md:3"
    text: str  # what is matched and shown
    context: str = ""  # extra fields (service, object) for component matching only
    count: int = 1
    fault: bool = False  # a fault injector's object (fault-object rule)


@dataclass(frozen=True)
class LeakWarning:
    location: str
    rule: str  # quotes-truth | names-cause | fault-object
    detail: str
    snippet: str
    count: int = 1

    def __str__(self) -> str:
        times = f" (x{self.count})" if self.count > 1 else ""
        return f"leak? {self.location}: {self.rule}: {self.detail}: {self.snippet!r}{times}"


@dataclass
class LeakReport:
    warnings: list[LeakWarning] = field(default_factory=list)
    allowlisted: list[tuple[LeakWarning, str]] = field(default_factory=list)
    unused_allowlist: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _contains(haystack: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(haystack[i : i + n] == needle for i in range(len(haystack) - n + 1))


def _snippet(text: str, limit: int = 120) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


# -- what to look for --------------------------------------------------------------------


@dataclass(frozen=True)
class _Cause:
    component: str
    component_words: tuple[str, ...]
    keywords: frozenset[str]
    phrases: tuple[tuple[str, tuple[str, ...]], ...]  # (original, words)


def keywords_for(phrases: list[str], components: set[str] = frozenset()) -> frozenset[str]:
    """Cause keywords: content words of ``phrases`` (4+ letters, not stopwords, not digits),
    minus the words of the given component ids."""
    comp = {w for c in components for w in _words(c)}
    return frozenset(
        w
        for p in phrases
        for w in _words(p)
        if len(w) >= 4 and w not in _STOP and w not in comp and not w.isdigit()
    )


def _causes(truth: Truth) -> list[_Cause]:
    out = []
    for rc in truth.root_causes:
        comp_words = tuple(_words(rc.component))
        phrases = [rc.failure_mode, *rc.accepted_phrasings]
        out.append(
            _Cause(
                rc.component,
                comp_words,
                keywords_for(phrases, {rc.component}),
                tuple((p, tuple(_words(p))) for p in phrases if _words(p)),
            )
        )
    return out


def _truth_shingles(truth: Truth) -> dict[tuple[str, ...], str]:
    texts = [rc.trigger or "" for rc in truth.root_causes]
    texts += truth.contributing_factors + truth.expected_evidence
    texts += [ev.event for ev in truth.timeline]
    out: dict[tuple[str, ...], str] = {}
    for t in texts:
        w = _words(t)
        for i in range(len(w) - SHINGLE + 1):
            out.setdefault(tuple(w[i : i + SHINGLE]), t)
    return out


# -- where to look -----------------------------------------------------------------------


def _strings(obj: Any, skip: frozenset[str] = frozenset()) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in skip:
                yield from _strings(v, skip)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v, skip)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _units(root: Path, skipped: list[str]) -> Iterator[Unit]:
    manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8")) or {}
    if isinstance(manifest.get("title"), str):
        yield Unit("manifest.yaml:title", manifest["title"])

    alert = _read_json(root / "alert.json")
    if isinstance(alert, dict):
        yield Unit("alert.json", " | ".join(_strings(alert, frozenset({"timestamp"}))))

    changes = _read_json(root / "changes.json")
    for i, ch in enumerate(changes if isinstance(changes, list) else []):
        if isinstance(ch, dict):
            yield Unit(
                f"changes.json[{i}]",
                str(ch.get("description", "")),
                " ".join(_strings(ch, frozenset({"timestamp", "description"}))),
            )

    for folder in ("runbooks", "incident_history"):
        d = root / folder
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.md")):
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if line.strip():
                    yield Unit(f"{folder}/{p.name}:{n}", line)

    events = root / "telemetry" / "events.json"
    if events.is_file():
        data = _read_json(events)
        for i, ev in enumerate(data if isinstance(data, list) else []):
            if isinstance(ev, dict) and isinstance(ev.get("message"), str):
                ctx = " ".join(str(ev.get(k, "")) for k in ("service", "object", "name"))
                yield Unit(f"telemetry/events.json[{i}]", ev["message"], ctx)

    yield from _k8s_units(root)

    logs = root / "telemetry" / "logs.parquet"
    if logs.is_file():
        try:
            import pyarrow.parquet as pq
        except ImportError:
            skipped.append("telemetry/logs.parquet (install the telemetry extra to scan logs)")
            return
        table = pq.read_table(logs, columns=["service", "body"])
        groups: dict[tuple[str, str], list[str]] = {}
        for service, body in zip(
            table.column("service").to_pylist(), table.column("body").to_pylist()
        ):
            if body is None:
                continue
            key = (service or "", re.sub(r"\d+", "#", body))
            groups.setdefault(key, []).append(body)
        for (service, _), bodies in sorted(groups.items()):
            yield Unit(
                f"telemetry/logs.parquet[service={service}]",
                bodies[0],
                service,
                count=len(bodies),
            )


def _k8s_units(root: Path) -> Iterator[Unit]:
    path = k8s.objects_path(root)
    if not path.is_file():
        return
    lines = [
        (n, json.loads(line))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if line.strip()
    ]
    objects = [(n, k8s.from_line(d)) for n, d in lines]
    names = k8s.fault_names(o for _, o in objects)
    for n, o in objects:
        yield Unit(
            f"{k8s.OBJECTS_FILE}:{n}",
            " | ".join(_strings(o.object)),
            f"{o.kind} {o.namespace or ''} {o.name}",
            fault=k8s.is_fault_object(o, names) or k8s.has_fault_traces(o.object),
        )


# -- the scan ----------------------------------------------------------------------------


def _check(unit: Unit, causes: list[_Cause], shingles: dict) -> list[LeakWarning]:
    words = _words(unit.text)
    all_words = words + _words(unit.context)
    snip = _snippet(unit.text)
    found = []
    if unit.fault:
        detail = "a fault injector's object, or one labelled by it: it names the experiment"
        found.append(LeakWarning(unit.location, "fault-object", detail, snip, unit.count))
    for c in causes:
        quoted = next((orig for orig, pw in c.phrases if _contains(words, list(pw))), None)
        if quoted:
            found.append(
                LeakWarning(unit.location, "quotes-truth", f"says {quoted!r}", snip, unit.count)
            )
            continue
        if _contains(all_words, list(c.component_words)):
            hits = sorted(c.keywords.intersection(words))
            if hits:
                detail = f"names root-cause component {c.component!r} with {hits}"
                found.append(LeakWarning(unit.location, "names-cause", detail, snip, unit.count))
    for i in range(len(words) - SHINGLE + 1):
        source = shingles.get(tuple(words[i : i + SHINGLE]))
        if source is not None:
            detail = f"repeats truth text {_snippet(source, 60)!r}"
            found.append(LeakWarning(unit.location, "quotes-truth", detail, snip, unit.count))
            break
    return found


def load_allowlist(manifest: dict[str, Any]) -> list[dict[str, str]]:
    raw = manifest.get("leak_allowlist") or []
    return [e for e in raw if isinstance(e, dict) and isinstance(e.get("location"), str)]


def location_matches(location: str, pattern: str) -> bool:
    """``*`` matches anything; every other character is literal (locations contain
    brackets, so shell-style globbing would misread them)."""
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(regex, location) is not None


def _allows(entry: dict[str, str], w: LeakWarning) -> bool:
    if not location_matches(w.location, entry["location"]):
        return False
    text = entry.get("text")
    return not text or text.lower() in w.snippet.lower()


def scan_pack(path: str | Path) -> LeakReport:
    """Scan a valid pack. Reads truth.yaml: harness-side only (invariant 1)."""
    root = Path(path)
    truth = load_truth(root)
    causes, shingles = _causes(truth), _truth_shingles(truth)
    manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8")) or {}
    allow = load_allowlist(manifest)
    used = [False] * len(allow)
    report = LeakReport()
    for unit in _units(root, report.skipped):
        for w in _check(unit, causes, shingles):
            match = next((i for i, e in enumerate(allow) if _allows(e, w)), None)
            if match is None:
                report.warnings.append(w)
            else:
                used[match] = True
                report.allowlisted.append((w, allow[match].get("reason", "")))
    report.unused_allowlist = [
        e["location"] + (f" ({e['text']!r})" if e.get("text") else "")
        for e, u in zip(allow, used)
        if not u
    ]
    return report
