# Architecture

```
            ┌──────────────── Windows PC (RTX 5060, 8 GB) ───────────────────┐
 any device │  Ollama :11434 (CUDA, one model in VRAM)                        │
 browser ──►│        ▲                                                        │
 (Cloudflare│  GPU Arbiter :8600  (priorities, swaps, leases, status)         │
  Tunnel +  │     ▲              ▲                    ▲                       │
  Access +  │  Open WebUI :8080  Dashboard :8601     Registered apps (:8700…) │
  Worker)   │                                                                 │
            │  Tray app = supervisor: On / Off / status, watchdog, keep-awake │
            └─────────────────────────────────────────────────────────────────┘
```

## Processes

| Process | Started by | Port | Exposed remotely |
|---|---|---|---|
| Tray app (`pythonw -m tray`) | Windows login | none | no |
| Ollama (`ollama serve`) | supervisor | 11434 | **never** |
| Arbiter (`python -m arbiter`) | supervisor | 8600 | **never** |
| Open WebUI (`open-webui serve`) | supervisor | 8080 | `ai.<domain>` |
| Dashboard (in the tray process) | supervisor | 8601 | `hub.<domain>` |
| Apps (from `hub-app.yaml`) | supervisor | their own | `<public_hostname>.<domain>` |
| `cloudflared tunnel run` | supervisor | metrics 20241 | is the tunnel |

Every child is spawned hidden and added to a Windows **job object** with
*kill-on-close*: if the tray process dies for any reason, Windows kills all children,
so nothing keeps holding the GPU.

## Turning On (`hub/supervisor.py: Hub.turn_on`)

1. Stop any foreign Ollama (its own tray app) so the hub owns port 11434 and VRAM.
2. Record the VRAM baseline (used by the desktop and other programs).
3. Start, waiting for each health check: Ollama (`/api/version`) → arbiter (`/health`)
   → Open WebUI (`/health`) → dashboard (`/health`).
4. Start apps with `autostart_with_hub: true` (idle). An app failing does not fail the hub.
5. Start the tunnel and wait for `cloudflared`'s `/ready`.
6. Set the Windows power request (if *Keep PC awake while On*), remember "on", turn green.
7. Preload the default model in the background so the first chat is fast.

Any core service failing turns the icon red with the reason; Off still works.

## Turning Off (`Hub.turn_off`)

1. Apps: POST their `stop` URL (they must save cleanly), wait, then kill the tree.
2. Tunnel stops (the offline page takes over remotely).
3. `POST /arbiter/unload` empties VRAM, then Open WebUI, dashboard, arbiter and Ollama
   stop in reverse order; stray Ollama runners are killed.
4. Clear the power request; poll VRAM until it is back within
   `vram_free_tolerance_mb` of the baseline and report it.

## Watchdog, sleep and wake

Every `watchdog_interval_s` while On, each service is checked (process alive + health
URL). A dead process is restarted at once; an unhealthy one after three failed checks.
A gap in wall-clock time much larger than the interval means the PC slept: every
service is checked immediately and the tunnel is restarted if it is not ready.

## Arbiter scheduling (`arbiter/scheduler.py`)

One priority queue holds LLM requests and lease requests. `_dispatch()` walks it in
priority order and admits what fits:

- LLM request, same model as loaded: admitted if a slot is free.
- LLM request, different model: needs the GPU idle (sets *drain* so lower-priority
  requests do not keep it busy), then the swap policy decides (allow / warn / block),
  the old model is unloaded and the new one loaded.
- Lease: granted if the VRAM budget has room. If only the loaded model is in the way,
  it drains the LLM, unloads it and grants the lease.

The budget is the free VRAM measured when the arbiter starts, minus `gpu_reserve_mb`,
so whatever the desktop already uses is respected. Real model footprints are learned
from Ollama's `/api/ps` and replace the estimate.

## App registry (`hub/registry.py`)

`apps.manifests` in `config.yaml` lists app folders (or `hub-app.yaml` files). Each
manifest is validated: localhost-only URLs, a single-label `public_hostname` not
clashing with `ai`/`hub` or another app, and `requires_arbiter_api` satisfied by this
hub's API version. Valid apps get a supervisor service, a tunnel route, a dashboard
card and these environment variables: `HUB_APP_NAME`, `HUB_ARBITER_URL`,
`HUB_ARBITER_BASE`, `HUB_ARBITER_API_KEY`, `HUB_PUBLIC_URL`.

## Security model

- Remote: Cloudflare Access (allow-listed emails) in front of every hostname, plus
  Open WebUI's own login (sign-ups disabled), plus an optional Access-JWT check in the
  dashboard. The PC's IP is never exposed, no inbound ports.
- Local: everything binds to `127.0.0.1`. The arbiter can additionally require an API key.
- Repo: `.gitignore` excludes data, configs, credentials and weights; gitleaks runs in a
  pre-commit hook and in CI.
