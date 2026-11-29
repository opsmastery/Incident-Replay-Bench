"""``bench pack scrub``: replace identifying values in a pack with stable pseudonyms.

SPEC.md: hostnames, IPs, emails and tokens are hashed *consistently*, so relationships
survive (the same host is the same pseudonym in logs, traces, topology and truth) but
identities don't. Pseudonyms come from HMAC-SHA256 with a secret salt taken from an
environment variable: the same salt gives the same output (reproducible packs), and
without the salt nobody can confirm a guess.

What is replaced, in this order:

1. ``replace``: literal strings from a mapping file (company, product or person names),
   longest first. The operator writes this list; nothing finds names automatically.
2. secrets after a key (``password=...``, ``Authorization: Bearer ...``, ``api_key: ...``),
   JWTs, AWS access key ids and GitHub tokens -> ``redacted-<hash>``;
3. emails -> ``user-<hash>@example.invalid``;
4. hostnames under the ``domains`` you name -> ``host-<hash>.internal.example``;
5. IPv4 and IPv6 addresses (not loopback or unspecified) -> addresses in ``10.0.0.0/8``
   and ``fd00::/8``.

Trace and span ids, timestamps, metric names and enum columns are never touched, so
correlation and the clock keep working. ``truth.yaml`` is scrubbed too (it can name hosts),
which makes this an operator tool: it runs harness-side, never in an agent-facing process.
The source pack is never modified; the output goes to a new folder.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TEXT_SUFFIXES = frozenset({".json", ".jsonl", ".yaml", ".yml", ".md", ".txt", ".csv"})
# Columns left alone: ids keep correlation, enums and names keep meaning.
KEEP_COLUMNS = {
    "metrics": {"timestamp", "metric", "type", "value"},
    "logs": {"timestamp", "trace_id", "span_id"},
    "traces": {
        "trace_id", "span_id", "parent_span_id", "kind", "start_time", "end_time",
        "duration_ms", "status_code",
    },
}  # fmt: skip

_SECRET_AFTER_KEY = re.compile(
    r"(?i)\b(bearer|password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|authorization)(\"?\s*[:=]\s*\"?|\s+)(?!redacted-)([^\s\"',;&]{8,})"
)
_TOKENS = re.compile(
    r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}\b"  # JWT
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"  # AWS access key id
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}\b"  # GitHub token
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")


class ScrubError(ValueError):
    pass


@dataclass
class ScrubReport:
    counts: Counter = field(default_factory=Counter)  # kind -> replacements
    files: dict[str, int] = field(default_factory=dict)  # file -> replacements
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "counts": dict(sorted(self.counts.items())),
            "files": dict(sorted(self.files.items())),
            "skipped": self.skipped,
        }


class Scrubber:
    def __init__(
        self,
        salt: bytes,
        domains: tuple[str, ...] = (),
        replace: dict[str, str] | None = None,
    ) -> None:
        if len(salt) < 16:
            raise ScrubError("the salt must be at least 16 bytes (keep it secret)")
        self._salt = salt
        self.domains = tuple(sorted({d.lower().strip(".") for d in domains if d.strip(".")}))
        self.replace = dict(sorted((replace or {}).items(), key=lambda kv: -len(kv[0])))
        if any(not k for k in self.replace):
            raise ScrubError("replace: keys must be non-empty strings")
        self._host = (
            re.compile(
                r"(?i)(?<![\w.-])(?:[a-z0-9-]+\.)*(?:"
                + "|".join(re.escape(d) for d in self.domains)
                + r")(?![\w-])"
            )
            if self.domains
            else None
        )
        self.counts: Counter = Counter()

    def _h(self, kind: str, value: str) -> str:
        return hmac.new(self._salt, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()

    def _sub(self, kind: str, pattern: re.Pattern[str], text: str, fn: Callable) -> str:
        def repl(m: re.Match[str]) -> str:
            out = fn(m)
            if out != m.group(0):
                self.counts[kind] += 1
            return out

        return pattern.sub(repl, text)

    def _ipv4(self, m: re.Match[str]) -> str:
        try:
            ip = ipaddress.IPv4Address(m.group(0))
        except ValueError:
            return m.group(0)  # 999.1.1.1, a version string
        if ip.is_loopback or ip.is_unspecified:
            return m.group(0)
        b = bytes.fromhex(self._h("ipv4", str(ip))[:6])
        return f"10.{b[0]}.{b[1]}.{b[2]}"

    def _ipv6(self, m: re.Match[str]) -> str:
        try:
            ip = ipaddress.IPv6Address(m.group(0))
        except ValueError:
            return m.group(0)  # 14:05:00, a MAC-like string
        if ip.is_loopback or ip.is_unspecified:
            return m.group(0)
        h = self._h("ipv6", ip.exploded)
        return str(ipaddress.IPv6Address(bytes.fromhex("fd" + h[:30])))

    def text(self, value: str) -> str:
        """``value`` with every identifying string replaced by its pseudonym."""
        if not value:
            return value
        for old, new in self.replace.items():
            if old in value:
                self.counts["replace"] += value.count(old)
                value = value.replace(old, new)
        value = self._sub(
            "secret",
            _SECRET_AFTER_KEY,
            value,
            lambda m: f"{m.group(1)}{m.group(2)}redacted-{self._h('secret', m.group(3))[:8]}",
        )
        value = self._sub(
            "secret", _TOKENS, value, lambda m: f"redacted-{self._h('secret', m.group(0))[:8]}"
        )
        value = self._sub(
            "email",
            _EMAIL,
            value,
            lambda m: f"user-{self._h('email', m.group(0).lower())[:8]}@example.invalid",
        )
        if self._host is not None:
            value = self._sub(
                "host",
                self._host,
                value,
                lambda m: f"host-{self._h('host', m.group(0).lower())[:8]}.internal.example",
            )
        value = self._sub("ipv4", _IPV4, value, self._ipv4)
        return self._sub("ipv6", _IPV6, value, self._ipv6)

    def value(self, value: Any) -> Any:
        """Strings, and the strings inside maps and lists (Parquet map columns)."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, tuple):  # a map entry from pyarrow: (key, value)
            return tuple(self.value(v) for v in value)
        if isinstance(value, dict):
            return {k: self.value(v) for k, v in value.items()}
        return value


def _parquet(scrubber: Scrubber, path: Path, table_name: str) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    keep = KEEP_COLUMNS.get(table_name, set())
    columns = []
    for name in table.column_names:
        col = table.column(name)
        if name in keep or not (pa.types.is_string(col.type) or pa.types.is_map(col.type)):
            columns.append(col)
            continue
        columns.append(pa.array([scrubber.value(v) for v in col.to_pylist()], type=col.type))
    pq.write_table(pa.Table.from_arrays(columns, schema=table.schema), path)


def scrub_pack(src: str | Path, dst: str | Path, scrubber: Scrubber) -> ScrubReport:
    """Copy the pack at ``src`` to the new folder ``dst`` with identifying values
    replaced. Text files and the telemetry Parquet tables are scrubbed; other files are
    copied and listed in ``skipped``."""
    src, dst = Path(src), Path(dst)
    if not (src / "manifest.yaml").is_file():
        raise ScrubError(f"{src} is not a pack (no manifest.yaml)")
    if dst.exists():
        raise ScrubError(f"{dst} already exists; scrub into a new folder")
    if dst.resolve().is_relative_to(src.resolve()):
        raise ScrubError("the output folder must be outside the source pack")
    shutil.copytree(src, dst)
    report = ScrubReport()
    for path in sorted(p for p in dst.rglob("*") if p.is_file()):
        rel = path.relative_to(dst).as_posix()
        before = sum(scrubber.counts.values())
        if path.suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8")
            path.write_text(scrubber.text(text), encoding="utf-8")
        elif path.suffix == ".parquet" and rel.startswith("telemetry/"):
            _parquet(scrubber, path, path.stem)
        else:
            report.skipped.append(rel)
            continue
        changed = sum(scrubber.counts.values()) - before
        if changed:
            report.files[rel] = changed
    report.counts = Counter(scrubber.counts)
    return report
