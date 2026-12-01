# Local AI Hub

A private, local AI that runs on one Windows PC with an NVIDIA GPU and is usable
**from anywhere** through a ChatGPT-style web app, with nothing installed on the
devices you use to reach it.

- **One model server** (Ollama, CUDA) shared by every app on the PC.
- **A GPU Arbiter** in front of it so apps take turns on the GPU: chat jumps the queue,
  background apps wait, non-LLM GPU work takes a lease. [API](docs/arbiter-api.md)
- **Open WebUI** as the chat app, with sign-in, presets, documents, and phone install.
- **A tray toggle**: 🟢 On means available remotely; ⚪ Off stops everything and frees
  the GPU completely.
- **Remote access** through Cloudflare Tunnel + Access, with a friendly offline page that
  reconnects automatically when the hub comes back on.
- **App registry**: other local apps (like the *Neverending Lane* show) plug in with a
  `hub-app.yaml` manifest and get started, stopped, routed and shown on the dashboard.

See [docs/architecture.md](docs/architecture.md) for how it fits together.

## Requirements

| | |
|---|---|
| OS | Windows 10/11 |
| GPU | NVIDIA, 8 GB VRAM or more (built and tuned on an RTX 5060 8 GB), recent driver |
| RAM | 16 GB minimum, 32 GB recommended |
| Disk | ~10 GB for tools + ~6 GB per model (models can live on another drive) |
| Remote access | a domain on Cloudflare (free plan) |

## Setup

```powershell
git clone https://github.com/<you>/local-ai-hub.git
cd local-ai-hub
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

`setup.ps1` installs Git, Python 3.12, uv, Ollama, cloudflared, gitleaks and Node.js with
winget; creates `config.yaml` from [config.example.yaml](config.example.yaml); creates the
Python environments; installs Open WebUI; downloads the default model; turns off
Ollama's own autostart (the hub starts it); and registers the tray app at login.

Then:

1. Start the tray app: `scripts\hub.ps1 tray` (it also starts at every login).
2. Left-click the tray icon. It turns 🟡, then 🟢 when every health check passes.
3. Open `http://127.0.0.1:8080` and create the **admin** account (only the first account
   can sign up; after that, the admin creates accounts). See [chat/README.md](chat/README.md)
   for presets and phone install.
4. Dashboard: `http://127.0.0.1:8601` (or tray menu → *Open Dashboard*).
5. Remote access: follow [infra/README.md](infra/README.md).

## Everyday use

| Action | How |
|---|---|
| Turn on/off | left-click the tray icon (or right-click → Turn On / Turn Off) |
| Chat | tray → *Open Chat*, or `https://ai.<domain>` from anywhere |
| See what's using the GPU | dashboard, or hover the tray icon |
| Keep the PC from sleeping while On | tray → Settings → *Keep PC awake while On* (default on) |
| Back up chats | `scripts\backup.ps1 -Destination "$env:OneDrive\Backups\local-ai-hub"` |
| Run without the tray | `scripts\hub.ps1 run` (Ctrl+C turns it off) |

The hub remembers whether it was On or Off and restores that at login (default Off).

## Adding an app

1. Put a `hub-app.yaml` in the app's repo (example: [examples/dummy-app](examples/dummy-app)).
2. Add the app folder under `apps.manifests` in `config.yaml`.
3. Re-run `scripts\setup-tunnel.ps1` and `scripts\deploy-worker.ps1` if it has a
   `public_hostname`, and add the hostname to the Cloudflare Access application.
4. Turn the hub Off and On. The app appears on the dashboard and tray menu.

Apps talk to the GPU only through the arbiter ([API](docs/arbiter-api.md)), and must
answer their `stop` URL with a clean save.

## Configuration

All options are documented in [config.example.yaml](config.example.yaml). Real
`config.yaml`, `data\` (chats, logs, secrets, tunnel credentials) and model weights are
gitignored and never committed.

## Development

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,tray]"
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ruff check .
node --test infra/worker/test/
git config core.hooksPath .githooks   # gitleaks before each commit
```

Tests mock the model server, so CI needs no GPU. Model benchmarks:
`.venv\Scripts\python scripts\benchmark.py qwen3:8b` (see [BENCHMARKS.md](BENCHMARKS.md)).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Tray icon red | Hover it for the reason; dashboard → Services → Log shows details. Logs are in `data\logs\`. |
| "Model server" fails to start | Another Ollama is running: quit Ollama from its own tray icon, or reboot. Check `models_dir` exists. |
| Chat fails to start the first time | Open WebUI's first start downloads its embedding model and migrates its DB; it can take a few minutes. Check `data\logs\chat.log`. |
| First answer is slow | The model loads on first use (~10–40 s). `preload_default_model: true` loads it at switch-on. |
| VRAM not freed after Off | The tray tooltip/dashboard reports it. Another program (a game, a browser tab using WebGPU) may hold VRAM; Task Manager → Performance → GPU. |
| Remote access problems | See the table in [infra/README.md](infra/README.md). |
| Hub won't come back after sleep | It self-heals within one watchdog interval (15 s). If not, turn it Off and On. |
