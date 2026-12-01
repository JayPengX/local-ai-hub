# GPU Arbiter API

**API version: 1.0.0** (sent on every response as `X-Arbiter-Version`).

The arbiter is the only way apps on this PC reach the model server. It speaks the
OpenAI HTTP API, adds priorities and GPU leases, and keeps exactly one model in VRAM.

- Base URL: `http://127.0.0.1:8600` (localhost only; never routed through the tunnel).
- Hub-started apps get it in the environment: `HUB_ARBITER_BASE` (no `/v1`) and
  `HUB_ARBITER_URL` (with `/v1`). If `arbiter.api_key` is set, apps also get
  `HUB_ARBITER_API_KEY` and must send `Authorization: Bearer <key>`.

Versioning: a minor bump (1.x) only adds fields or endpoints. A major bump (2.0)
breaks something. Apps declare what they need in `hub-app.yaml`
(`requires_arbiter_api: ">=1.0,<2"`); the hub refuses to start an app whose
requirement it does not meet.

## Identifying yourself

| Header | Values | Default |
|---|---|---|
| `X-Client` | your app name, e.g. `neverending-lane` | `unknown` |
| `X-Priority` | `interactive` \| `normal` \| `background` | `normal` |

Apps that cannot set headers can put both in the URL instead:
`/c/{client}/{priority}/v1/...` (Open WebUI uses `/c/open-webui/interactive/v1`).

Use `interactive` only for a human waiting on the answer (chat). Use `normal` for
work a viewer will see soon, and `background` for everything else.

## OpenAI-compatible endpoints

| Method | Path | Scheduled |
|---|---|---|
| GET | `/v1/models` | no (also lists configured aliases such as `default`) |
| POST | `/v1/chat/completions` | yes (streaming supported) |
| POST | `/v1/completions` | yes |
| POST | `/v1/embeddings` | yes |

Request and response bodies are passed through unchanged, except that `model` is
resolved: `default` (or a missing model) becomes the hub's default model, and any
alias in `arbiter.aliases` is replaced by its target.

Structured output works as the model server supports it. With Ollama, send
`response_format: {"type": "json_schema", "json_schema": {"name": "...", "schema": {...}}}`
or `{"type": "json_object"}`.

### Extra response headers

| Header | Meaning |
|---|---|
| `X-Arbiter-Version` | API version (every response) |
| `X-Arbiter-Client`, `X-Arbiter-Priority` | how the request was classified |
| `X-Arbiter-Model` | the resolved model name |
| `X-Arbiter-Queue-Ms` | how long the request waited for the GPU |
| `X-Arbiter-Warning` | set when serving the request swapped out a model another client still had work for (`swap_policy: warn`) |

### Scheduling rules

1. Waiting requests are served by priority (`interactive` > `normal` > `background`),
   then first come, first served.
2. At most `max_concurrency` requests run at once (default 1), all on the same model.
3. A request for a different model waits until the GPU is idle, then the old model is
   unloaded and the new one loaded (a *swap*). Lower-priority requests are held back
   while a swap waits, so they cannot starve it. `swap_policy` decides what happens
   if another client still has work for the loaded model: `allow`, `warn` (header
   above), or `block` (HTTP 409).
4. Requests are never pre-empted once running. Keep background generations short
   (a few hundred tokens) so chat never waits long.

### Errors

Errors use the OpenAI shape: `{"error": {"message", "type", "code"}}`.

| Status | Type | When | What to do |
|---|---|---|---|
| 400 | `invalid_request_error` | bad JSON or unknown `X-Priority` | fix the request |
| 401 | `auth_error` | `api_key` set and missing/wrong | send the key |
| 409 | `SwapBlocked` | swap refused by `swap_policy: block` | retry later or use the loaded model |
| 502 | `upstream_error` | model server unreachable | back off and retry |
| 503 | `QueueTimeout` | waited longer than `queue_timeout_s`; has `Retry-After` | back off and retry |

When the hub is Off, nothing listens on the port: treat connection errors like 503.

## GPU leases (non-LLM GPU work)

Ask for a lease before running anything else on the GPU (TTS, image models). The
arbiter keeps a VRAM budget (free VRAM at start minus a reserve) and grants a lease
when the model plus existing leases leave room. If only the LLM is in the way, it
waits for running LLM requests to finish, unloads the model and grants the lease;
LLM requests that need the model back wait until the lease is released or expires.

### `POST /arbiter/lease`

```json
{"client": "neverending-lane", "vram_mb": 2500, "priority": "background",
 "max_seconds": 300, "wait_s": 30}
```

- `wait_s` (0–600, default 0): long-poll up to this long for the grant.
- Response **200** when granted, **202** when queued, **413** if `vram_mb` can never fit.

```json
{"id": "lease_3f2a…", "client": "neverending-lane", "vram_mb": 2500,
 "priority": "background", "max_seconds": 300, "status": "granted",
 "created_at": 1764580000.1, "granted_at": 1764580000.2, "expires_at": 1764580300.2,
 "unloaded_model": "qwen3:8b", "note": ""}
```

`status` is one of `queued`, `granted`, `released`, `expired`, `rejected`.

### `GET /arbiter/lease/{id}?wait_s=30`

Current state (long-polls while queued). 404 once released or expired.

### `DELETE /arbiter/lease/{id}`

Release (or cancel while queued). Always release as soon as the GPU work is done;
leases expire after `max_seconds` (capped by `max_lease_seconds`) regardless.

## Status

### `GET /arbiter/status`

```json
{
  "api_version": "1.0.0",
  "uptime_s": 812,
  "model_server": {"kind": "ollama", "url": "http://127.0.0.1:11434", "healthy": true,
                   "default_model": "qwen3:8b"},
  "gpu": {"name": "NVIDIA GeForce RTX 5060", "total_mb": 8151, "used_mb": 7420, "free_mb": 731},
  "loaded_model": "qwen3:8b",
  "budget_mb": 6074, "model_vram_mb": 5630, "leases_mb": 0, "free_mb": 444,
  "swap_policy": "warn", "max_concurrency": 1,
  "queue_depth": 1,
  "queue": {"neverending-lane": {"active_llm": 1, "queued_llm": 1}},
  "active": [{"client": "neverending-lane", "priority": "normal", "model": "qwen3:8b", "running_s": 4.2}],
  "waiting": [{"kind": "llm", "client": "neverending-lane", "priority": "background",
               "model": "qwen3:8b", "vram_mb": null, "waiting_s": 3.9}],
  "leases": [],
  "served": {"open-webui": 12, "neverending-lane": 48},
  "recent_events": [{"t": 1764580000.0, "kind": "model_load", "model": "qwen3:8b", "client": "hub"}]
}
```

### Other endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | liveness, `{"ok": true, "version": "1.0.0"}` (no auth) |
| POST | `/arbiter/preload` | `{"model": null}` loads the default (or given) model now |
| POST | `/arbiter/unload` | unloads every model (409 while requests run); used at switch-off |

## Changelog

- **1.0.0**: first release: pass-through, priorities, route-based client tags,
  one-model swaps with policy, leases, status, preload/unload.
