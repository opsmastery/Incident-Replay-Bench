"""Re-gradable scorecard bundles (IRB-423): ``bench bundle`` and ``bench score --verify``.

A bundle is one ``.tar.gz`` holding everything needed to re-grade a batch offline: each
run's harness card, transcript, diagnosis and outcome, the batch's ``checks.json`` and a
``bundle.json`` manifest with the sha256 of every file, the pack's agent-visible
fingerprint and the sha256 of its ``truth.yaml``. Anyone with the same pack can run
``bench score --verify`` to check the files are intact, the pack is the one that was
scored, and re-grading reproduces the published checks.

The bundled ``checks.json`` has fields that quote truth text redacted
(:func:`scorecard.redact_truth_text`), so a bundle can be published without giving the
pack's answer away; verification compares redacted to redacted. The truth file's hash
reveals nothing about its content.

Bundles are deterministic: the same batch, pack and seed give byte-identical files
(sorted members, zeroed times and owners). Signing (Sigstore or minisign) is not done
yet; ``signature`` is ``null`` until a signing identity is chosen.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__
from .harness_card import pack_fingerprint
from .scorecard import (
    CHECKS_FILE,
    CHECKS_VERSION,
    _run_folders,
    redact_truth_text,
    score_batch,
)

BUNDLE_VERSION = 1
BUNDLE_FILE = "bundle.json"
RUN_FILES = ("harness-card.yaml", "transcript.jsonl", "diagnosis.json", "outcome.json")
_MAX_MEMBER_BYTES = 256 * 1024 * 1024


class BundleError(ValueError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dumps(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _truth_sha256(pack: Path) -> str:
    return _sha256((pack / "truth.yaml").read_bytes())


def _graded(batch: Path, pack: Path, seed: int) -> dict[str, Any]:
    return redact_truth_text(score_batch(batch, pack, seed=seed))


def write_bundle(
    batch: str | Path, pack: str | Path, out: str | Path, seed: int = 0
) -> dict[str, Any]:
    """Grade ``batch`` against ``pack`` and write the bundle to ``out`` (a new file).
    Returns the ``bundle.json`` manifest."""
    batch, pack, out = Path(batch), Path(pack), Path(out)
    if out.exists():
        raise BundleError(f"{out} already exists")
    top = batch.name
    members: dict[str, bytes] = {}
    for folder in _run_folders(batch):
        for name in RUN_FILES:
            path = folder / name
            if path.is_file():
                members[f"{top}/{folder.name}/{name}"] = path.read_bytes()
    members[f"{top}/{CHECKS_FILE}"] = _dumps(_graded(batch, pack, seed))
    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "harness_version": __version__,
        "checks_version": CHECKS_VERSION,
        "batch": top,
        "pack": {
            "id": pack.name,
            "sha256": pack_fingerprint(pack)["sha256"],
            "truth_sha256": _truth_sha256(pack),
        },
        "score_seed": seed,
        "files": {name: _sha256(data) for name, data in sorted(members.items())},
        "signature": None,
        "note": "checks.json has truth text redacted; re-grade with bench score --verify",
    }
    members[f"{top}/{BUNDLE_FILE}"] = _dumps(manifest)

    raw = io.BytesIO()
    with (
        gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for name in sorted(members):
            data = members[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw.getvalue())
    return manifest


def read_bundle(path: str | Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The manifest and every member's bytes. Only regular files under one top folder are
    accepted: absolute paths, ``..``, links and devices are refused, so reading a bundle
    can never write outside its own space."""
    members: dict[str, bytes] = {}
    try:
        with tarfile.open(path, mode="r:gz") as tar:
            for info in tar:
                name = PurePosixPath(info.name)
                if not info.isfile():
                    raise BundleError(f"{info.name}: only regular files are allowed")
                if name.is_absolute() or ".." in name.parts or len(name.parts) < 2:
                    raise BundleError(f"{info.name}: unsafe or unexpected path")
                if info.size > _MAX_MEMBER_BYTES:
                    raise BundleError(f"{info.name}: too large")
                if info.name in members:
                    raise BundleError(f"{info.name}: appears twice")
                f = tar.extractfile(info)
                members[info.name] = f.read() if f else b""
    except (tarfile.TarError, OSError, EOFError) as e:
        raise BundleError(f"{path}: not a readable bundle ({e})") from e
    tops = {PurePosixPath(n).parts[0] for n in members}
    if len(tops) != 1:
        raise BundleError("a bundle holds exactly one batch folder")
    top = tops.pop()
    raw = members.get(f"{top}/{BUNDLE_FILE}")
    if raw is None:
        raise BundleError(f"no {BUNDLE_FILE} in the bundle")
    try:
        manifest = json.loads(raw)
    except ValueError as e:
        raise BundleError(f"{BUNDLE_FILE} is not JSON") from e
    if manifest.get("bundle_version") != BUNDLE_VERSION:
        raise BundleError(f"unsupported bundle_version {manifest.get('bundle_version')!r}")
    if manifest.get("batch") != top:
        raise BundleError(f"{BUNDLE_FILE} names batch {manifest.get('batch')!r}, not {top!r}")
    return manifest, members


def _diff(a: Any, b: Any, path: str = "", out: list[str] | None = None) -> list[str]:
    out = [] if out is None else out
    if len(out) >= 10:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}.{k}" if path else str(k))
            else:
                _diff(a[k], b[k], f"{path}.{k}" if path else str(k), out)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            _diff(x, y, f"{path}[{i}]", out)
    elif a != b:
        out.append(path or "(root)")
    return out


@dataclass
class VerifyReport:
    batch: str
    pack_id: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "batch": self.batch,
            "pack": self.pack_id,
            "problems": self.problems,
            "notes": self.notes,
        }


def verify_bundle(path: str | Path, pack: str | Path) -> VerifyReport:
    """Check a bundle's file hashes, that ``pack`` is the pack it was scored against, and
    that re-grading reproduces its ``checks.json`` (truth text redacted on both sides)."""
    manifest, members = read_bundle(path)
    top = manifest["batch"]
    pack = Path(pack)
    report = VerifyReport(batch=top, pack_id=str((manifest.get("pack") or {}).get("id")))
    listed = manifest.get("files") or {}
    present = {n for n in members if n != f"{top}/{BUNDLE_FILE}"}
    for name in sorted(set(listed) - present):
        report.problems.append(f"missing file {name}")
    for name in sorted(present - set(listed)):
        report.problems.append(f"file not in {BUNDLE_FILE}: {name}")
    for name in sorted(present & set(listed)):
        if _sha256(members[name]) != listed[name]:
            report.problems.append(f"{name} does not match its sha256")
    if report.problems:
        return report  # tampered or damaged: re-grading it would prove nothing

    want = manifest.get("pack") or {}
    if pack_fingerprint(pack)["sha256"] != want.get("sha256"):
        report.problems.append("the pack's agent-visible files differ from the ones scored")
    if _truth_sha256(pack) != want.get("truth_sha256"):
        report.problems.append("the pack's truth.yaml differs from the one scored")
    if manifest.get("harness_version") != __version__:
        report.notes.append(
            f"bundled with harness {manifest.get('harness_version')}, verifying with {__version__}"
        )
    if manifest.get("signature") is None:
        report.notes.append("unsigned: integrity is checked against bundle.json only")

    with tempfile.TemporaryDirectory() as tmp:
        for name, data in members.items():
            dest = Path(tmp, *PurePosixPath(name).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        graded = _graded(Path(tmp) / top, pack, int(manifest.get("score_seed") or 0))
    regraded = json.loads(_dumps(graded))  # the same JSON round trip as the published copy
    published = json.loads(members[f"{top}/{CHECKS_FILE}"])
    for doc in (regraded, published):
        doc.pop("harness_version", None)
    diffs = _diff(published, regraded)
    if diffs:
        report.problems.append("re-grading does not reproduce checks.json: " + ", ".join(diffs))
    return report
