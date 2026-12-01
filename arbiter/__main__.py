"""Run the arbiter: ``python -m arbiter --config config.yaml``."""

from __future__ import annotations

import argparse
import logging

import uvicorn

from .app import create_app
from .settings import load


def main() -> None:
    p = argparse.ArgumentParser(prog="arbiter")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--log-level", default="info")
    args = p.parse_args()
    logging.basicConfig(level=args.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load(args.config)
    app = create_app(cfg)
    # Bind to localhost only: the arbiter must never be exposed through the tunnel.
    uvicorn.run(app, host=cfg.arbiter.host, port=cfg.arbiter.port,
                log_level=args.log_level.lower(), access_log=False)


if __name__ == "__main__":
    main()
