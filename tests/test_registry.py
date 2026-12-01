"""Manifest parsing, version specs and tunnel ingress."""

from __future__ import annotations

from pathlib import Path

import pytest

from hub.config import HubConfig
from hub.registry import ManifestError, load_all, load_manifest, version_satisfies
from hub.tunnel import ingress_rules, public_urls

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "dummy-app"

GOOD = """
name: neverending-lane
display_name: "Neverending Lane"
start: "powershell -File scripts/start.ps1"
stop:  "http://127.0.0.1:8700/api/shutdown"
health: "http://127.0.0.1:8700/health"
local_url: "http://127.0.0.1:8700"
public_hostname: "show"
autostart_with_hub: true
requires_arbiter_api: ">=1.0"
"""


def write(tmp_path: Path, text: str, sub: str = "app") -> Path:
    d = tmp_path / sub
    d.mkdir(parents=True, exist_ok=True)
    (d / "hub-app.yaml").write_text(text, encoding="utf-8")
    return d


def test_example_manifest_loads():
    m = load_manifest(EXAMPLE)
    assert m.name == "dummy-app"
    assert m.stop_is_url
    assert m.cwd == EXAMPLE


def test_plan_manifest_loads(tmp_path):
    m = load_manifest(write(tmp_path, GOOD))
    assert m.public_hostname == "show"
    assert m.autostart_with_hub is True
    assert m.title == "Neverending Lane"


@pytest.mark.parametrize("field,value", [
    ("name", "Bad Name"),
    ("local_url", "http://0.0.0.0:8700"),
    ("local_url", "http://192.168.1.5:8700"),
    ("public_hostname", "a.b"),
])
def test_invalid_fields(tmp_path, field, value):
    text = GOOD.replace(
        next(line for line in GOOD.splitlines() if line.startswith(field + ":")),
        f'{field}: "{value}"')
    with pytest.raises(ManifestError):
        load_manifest(write(tmp_path, text))


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ManifestError):
        load_manifest(write(tmp_path, GOOD + "\nfoo: bar\n"))


def test_incompatible_api_version(tmp_path):
    text = GOOD.replace('">=1.0"', '">=2.0"')
    with pytest.raises(ManifestError, match="needs arbiter API"):
        load_manifest(write(tmp_path, text))


@pytest.mark.parametrize("version,spec,ok", [
    ("1.0.0", ">=1.0", True),
    ("1.2.3", ">=1.0,<2", True),
    ("2.0.0", ">=1.0,<2", False),
    ("1.0.0", "==1.0", True),
    ("1.4.0", "^1.2", True),
    ("2.1.0", "^1.2", False),
    ("0.9.0", ">=1.0", False),
])
def test_version_satisfies(version, spec, ok):
    assert version_satisfies(version, spec) is ok


def test_load_all_reports_duplicates(tmp_path):
    a = write(tmp_path, GOOD, "a")
    b = write(tmp_path, GOOD, "b")
    apps, errors = load_all([str(a), str(b), str(tmp_path / "missing")], Path)
    assert [x.name for x in apps] == ["neverending-lane"]
    assert len(errors) == 2


def test_reserved_hostnames(tmp_path):
    a = write(tmp_path, GOOD.replace('"show"', '"ai"'), "a")
    apps, errors = load_all([str(a)], Path)
    assert not apps and "already taken" in errors[0]


def test_ingress_routes_chat_dashboard_apps_never_arbiter(tmp_path):
    cfg = HubConfig.model_validate({"tunnel": {"enabled": True, "domain": "example.org"}})
    app = load_manifest(write(tmp_path, GOOD))
    rules = ingress_rules(cfg, [app])
    hosts = {r.get("hostname"): r["service"] for r in rules}
    assert hosts["ai.example.org"] == "http://127.0.0.1:8080"
    assert hosts["hub.example.org"] == "http://127.0.0.1:8601"
    assert hosts["show.example.org"] == "http://127.0.0.1:8700"
    assert rules[-1] == {"service": "http_status:404"}
    services = " ".join(r["service"] for r in rules)
    assert ":8600" not in services and ":11434" not in services
    assert public_urls(cfg, [app])["neverending-lane"] == "https://show.example.org"


def test_ingress_refuses_to_expose_arbiter(tmp_path):
    cfg = HubConfig.model_validate({"tunnel": {"enabled": True, "domain": "example.org"}})
    bad = load_manifest(write(tmp_path, GOOD.replace("8700", "8600")))
    with pytest.raises(ValueError, match="never routed"):
        ingress_rules(cfg, [bad])
