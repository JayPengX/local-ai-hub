# Changelog

All notable changes to this project. Versions follow [Semantic Versioning](https://semver.org/).
The arbiter HTTP contract has its own version, tracked in `docs/arbiter-api.md` and noted here.

## [0.1.0] - 2026-12-01

### Added
- GPU Arbiter (arbiter API **1.0.0**): OpenAI-compatible pass-through with streaming,
  `X-Priority` / `X-Client` and route-based tagging, one model in VRAM with swap policy,
  GPU leases, status, preload/unload.
- Hub supervisor: ordered On/Off of Ollama → arbiter → Open WebUI → dashboard → apps →
  Cloudflare Tunnel, health checks, watchdog with restart and sleep/wake recovery,
  Windows power request while On, VRAM-freed check on Off, job object so no child
  outlives the hub.
- App registry (`hub-app.yaml`), dashboard with app start/stop, logs, VRAM, queue, leases.
- Tray app with On/Off/Starting/Error icon, remembered state, autostart at login.
- Cloudflare Tunnel config generation, Access JWT check, offline-page Worker.
- Benchmarks of candidate models (`BENCHMARKS.md`), setup and backup scripts, CI.
