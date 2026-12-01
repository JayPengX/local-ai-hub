"""App registry: apps plug into the hub with a ``hub-app.yaml`` manifest in their own repo."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from arbiter import API_VERSION

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class ManifestError(ValueError):
    pass


class AppManifest(BaseModel):
    model_config = {"extra": "forbid"}

    name: str
    display_name: str | None = None
    start: str
    stop: str | None = None  # URL (POSTed, must do a clean save) or a command
    health: str | None = None  # URL; any 2xx/3xx/4xx below 500 counts as up
    local_url: str
    public_hostname: str | None = None  # subdomain, e.g. "show" -> show.<domain>
    autostart_with_hub: bool = False
    requires_arbiter_api: str = ">=1.0"
    description: str | None = None
    env: dict[str, str] = Field(default_factory=dict)

    # set by load_manifest
    manifest_path: Path | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("name must be lowercase letters, digits and dashes")
        return v

    @field_validator("public_hostname")
    @classmethod
    def _host(cls, v: str | None) -> str | None:
        if v is not None and not NAME_RE.match(v):
            raise ValueError("public_hostname must be a single DNS label, e.g. 'show'")
        return v

    @field_validator("local_url", "health")
    @classmethod
    def _local(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/.*)?$", v):
            raise ValueError("must be a http://127.0.0.1:<port> URL (apps stay on localhost)")
        return v

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def cwd(self) -> Path:
        return self.manifest_path.parent if self.manifest_path else Path.cwd()

    @property
    def stop_is_url(self) -> bool:
        return bool(self.stop and re.match(r"^https?://", self.stop))


def _parse_version(v: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", v)
    if not parts:
        raise ManifestError(f"bad version {v!r}")
    nums = [int(p) for p in parts[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def version_satisfies(version: str, spec: str) -> bool:
    """Tiny PEP 440-ish check for specs like '>=1.0', '>=1.2,<2', '==1.0.0', '^1.0'."""
    have = _parse_version(version)
    for clause in [c.strip() for c in spec.split(",") if c.strip()]:
        m = re.match(r"^(>=|<=|==|!=|>|<|\^|~=)?\s*(\d+(?:\.\d+){0,2})$", clause)
        if not m:
            raise ManifestError(f"cannot parse version spec {clause!r}")
        op, want = m.group(1) or "==", _parse_version(m.group(2))
        if op == "^" or op == "~=":
            ok = have >= want and have[0] == want[0]
        else:
            ok = {
                ">=": have >= want, "<=": have <= want, ">": have > want,
                "<": have < want, "==": have == want, "!=": have != want,
            }[op]
        if not ok:
            return False
    return True


def load_manifest(path: str | Path, api_version: str = API_VERSION) -> AppManifest:
    path = Path(path)
    if path.is_dir():
        path = path / "hub-app.yaml"
    if not path.exists():
        raise ManifestError(f"manifest not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ManifestError(f"{path}: invalid YAML: {exc}") from exc
    try:
        m = AppManifest.model_validate(data)
    except Exception as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    m.manifest_path = path.resolve()
    if not version_satisfies(api_version, m.requires_arbiter_api):
        raise ManifestError(
            f"{m.name} needs arbiter API {m.requires_arbiter_api}, hub provides {api_version}"
        )
    return m


def load_all(paths: list[str], resolve) -> tuple[list[AppManifest], list[str]]:
    """Load every manifest; returns (apps, errors). Duplicate names/hostnames are errors."""
    apps, errors = [], []
    seen_names, seen_hosts = set(), {"ai", "hub"}
    for p in paths:
        try:
            m = load_manifest(resolve(p))
        except ManifestError as exc:
            errors.append(str(exc))
            continue
        if m.name in seen_names:
            errors.append(f"duplicate app name {m.name!r} ({p})")
            continue
        if m.public_hostname and m.public_hostname in seen_hosts:
            errors.append(f"hostname {m.public_hostname!r} already taken ({p})")
            continue
        seen_names.add(m.name)
        if m.public_hostname:
            seen_hosts.add(m.public_hostname)
        apps.append(m)
    return apps, errors
