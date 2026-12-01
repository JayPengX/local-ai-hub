"""Hub command line.

    python -m hub run            # turn everything On in the foreground; Ctrl+C turns it Off
    python -m hub check          # validate config.yaml and app manifests
    python -m hub tunnel-config  # print the cloudflared ingress that would be used
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading

import yaml

from . import tunnel
from .config import load
from .registry import load_all


def main() -> None:
    p = argparse.ArgumentParser(prog="hub")
    p.add_argument("--config", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("check")
    sub.add_parser("tunnel-config")
    args = p.parse_args()
    cfg = load(args.config)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "check":
        apps, errors = load_all(cfg.apps.manifests, cfg.resolve)
        print(f"config: {cfg.path}")
        print(f"model server: {cfg.model_server.kind} {cfg.model_server.url} "
              f"(default {cfg.model_server.default_model})")
        print(f"arbiter: {cfg.arbiter.url}  chat: {cfg.chat.url}  dashboard: {cfg.dashboard.url}")
        for a in apps:
            print(f"app ok: {a.name} -> {a.local_url} (hostname: {a.public_hostname})")
        for e in errors:
            print(f"app ERROR: {e}")
        sys.exit(1 if errors else 0)

    if args.cmd == "tunnel-config":
        apps, _ = load_all(cfg.apps.manifests, cfg.resolve)
        print(yaml.safe_dump({"ingress": tunnel.ingress_rules(cfg, apps)}, sort_keys=False))
        return

    from .supervisor import Hub

    hub = Hub(cfg)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: stop.set())
    ok = hub.turn_on()
    print(json.dumps({"on": ok, "message": hub.message, **{
        "dashboard": cfg.dashboard.url, "chat": cfg.chat.url if cfg.chat.enabled else None}}))
    try:
        while not stop.wait(1):
            pass
    finally:
        report = hub.turn_off()
        print(json.dumps(report))


if __name__ == "__main__":
    main()
