"""Agent registry: which agents the benchmark runs, and which packs apply to each (IRB-312).

``agents/registry.yaml`` lists every agent under test: its name, pinned version, license,
repository, the adapter ``bench run`` builds for it, and the pack tags it supports. Not
every agent can work every incident (K8sGPT only reads Kubernetes state), so an agent
whose ``pack_tags`` don't match a pack's ``tags`` is **not applicable** to that pack: the
run is skipped and reported as such, never counted as a failure.

Pack tags are harness-only (they can hint at the cause); this module runs in ``bench run``
and ``bench score``, never in an agent-facing process, and never shows tags to an agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REGISTRY_VERSION = 1
DEFAULT_REGISTRY = Path("agents") / "registry.yaml"
_REQUIRED = ("name", "version", "license", "repo", "adapter")
_KNOWN = frozenset((*_REQUIRED, "pack_tags", "notes"))


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class AgentEntry:
    id: str
    name: str
    version: str
    license: str
    repo: str
    adapter: str  # a built-in agent name (``claude``) or ``package.module:Class``
    pack_tags: tuple[str, ...] = ()  # empty: every pack; else the pack needs one of these
    notes: str = ""

    def applies_to(self, pack_tags: Any) -> tuple[bool, str | None]:
        """Whether this agent applies to a pack with ``pack_tags``, and why not."""
        if not self.pack_tags:
            return True, None
        have = {str(t).strip().lower() for t in pack_tags or []}
        if have & set(self.pack_tags):
            return True, None
        need = ", ".join(self.pack_tags)
        return False, f"{self.id} supports only packs tagged {need}"

    def card(self) -> dict[str, Any]:
        """The facts a harness card records (no notes: they are prose for people)."""
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "license": self.license,
            "repo": self.repo,
            "adapter": self.adapter,
            "pack_tags": list(self.pack_tags),
        }


@dataclass(frozen=True)
class Registry:
    agents: dict[str, AgentEntry] = field(default_factory=dict)
    path: Path | None = None

    def get(self, agent_id: str) -> AgentEntry | None:
        return self.agents.get(agent_id)


def parse_registry(data: Any, source: str = "registry") -> Registry:
    if not isinstance(data, dict):
        raise RegistryError(f"{source}: must be a mapping")
    version = data.get("registry_version")
    if version != REGISTRY_VERSION:
        raise RegistryError(f"{source}: registry_version must be {REGISTRY_VERSION}")
    raw = data.get("agents")
    if not isinstance(raw, dict) or not raw:
        raise RegistryError(f"{source}: agents must be a non-empty mapping of id to entry")
    agents = {}
    for agent_id, entry in raw.items():
        where = f"{source}: agents.{agent_id}"
        if not isinstance(entry, dict):
            raise RegistryError(f"{where} must be a mapping")
        unknown = set(entry) - _KNOWN
        if unknown:
            raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
        missing = [k for k in _REQUIRED if not str(entry.get(k) or "").strip()]
        if missing:
            raise RegistryError(f"{where}: missing {', '.join(missing)}")
        tags = entry.get("pack_tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
            raise RegistryError(f"{where}: pack_tags must be a list of tags")
        agents[str(agent_id)] = AgentEntry(
            id=str(agent_id),
            name=str(entry["name"]),
            version=str(entry["version"]),
            license=str(entry["license"]),
            repo=str(entry["repo"]),
            adapter=str(entry["adapter"]),
            pack_tags=tuple(sorted({t.strip().lower() for t in tags})),
            notes=str(entry.get("notes") or ""),
        )
    return Registry(agents)


def load_registry(path: str | Path | None = None) -> Registry | None:
    """The registry at ``path``, or at ``agents/registry.yaml`` if that exists; ``None``
    when no path is given and there is no default file (agents then run unregistered)."""
    if path is None:
        if not DEFAULT_REGISTRY.is_file():
            return None
        path = DEFAULT_REGISTRY
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise RegistryError(f"{path}: {e.strerror or e}") from None
    except yaml.YAMLError as e:
        raise RegistryError(f"{path}: not valid YAML ({e})") from None
    reg = parse_registry(data, str(path))
    return Registry(reg.agents, path)
