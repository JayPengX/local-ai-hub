# Chat app (Open WebUI)

The hub runs [Open WebUI](https://github.com/open-webui/open-webui) as its ChatGPT-style
chat. Nothing is built from scratch here: this folder only installs and configures it.

- Install / upgrade: `powershell -ExecutionPolicy Bypass -File chat\install.ps1 [-Upgrade]`
  (own virtualenv in `.venv-webui`, so its many dependencies never clash with the hub's).
- Data: `data\open-webui\` (users, chats, documents, settings; gitignored).
  Back up with `scripts\backup.ps1`.
- It talks **only** to the arbiter, at `http://127.0.0.1:8600/c/open-webui/interactive/v1`,
  so every chat request is tagged `interactive` and jumps the GPU queue.
  Its direct Ollama connection is disabled.

## Settings the hub passes (see `hub/supervisor.py`)

| Variable | Value | Why |
|---|---|---|
| `ENABLE_SIGNUP` | `False` | Only the admin creates accounts. The very first account (created locally) still becomes admin. |
| `DEFAULT_USER_ROLE` | `pending` | Belt and braces if sign-ups are ever re-enabled. |
| `ENABLE_OLLAMA_API` | `False` | Never bypass the arbiter. |
| `OPENAI_API_BASE_URL` | arbiter route above | Priority tagging by route. |
| `WEBUI_URL` | `https://ai.<domain>` when the tunnel is on | Correct links and PWA install. |
| `WEBUI_SECRET_KEY` | random, stored in `data\secrets\` | Sessions survive restarts. |
| telemetry vars | off | Privacy. |

Add your own under `chat.env` in `config.yaml` (for example `ENABLE_RAG_WEB_SEARCH`).

## First run (do this on the PC, before enabling the tunnel)

1. Turn the hub On (tray icon) and open `http://127.0.0.1:8080`.
2. Create the **admin** account with a strong, unique password (a password manager helps).
3. Profile → Settings → Account: turn on **two-factor authentication** if your version
   offers it. Remote access is additionally protected by Cloudflare Access.
4. Admin Panel → Settings → Models: set `qwen3:8b` (or `default`) as the default model.
5. Workspace → Prompts / Models: add the presets below.

## Presets (Workspace → Models → +)

Create each as a custom model based on `qwen3:8b`, with this system prompt:

**Translator (EN ⇄ 繁中)**
> You are a professional translator between English and Traditional Chinese (Taiwan).
> If the user writes Chinese, translate to natural English; otherwise translate to natural
> Traditional Chinese with Taiwanese word choices (e.g. 軟體, 網路, 影片, 資訊). Output only the
> translation unless asked to explain.

**Coding helper**
> You are a senior software engineer. Answer concisely with working code. Prefer the
> standard library, explain trade-offs briefly, and point out bugs or security issues you
> notice. Use fenced code blocks with the language name.

**zh-TW writing**
> 你是一位台灣的中文寫作編輯。一律使用繁體中文與台灣慣用語（不要使用簡體字或中國大陸用語）。
> 幫使用者撰寫、潤飾或改寫文字，語氣自然流暢，並保留原意。

Tip: Qwen3 thinks step by step before answering, which is slower. Add `/no_think` at the
end of a system prompt (or a message) for quick answers, `/think` to turn it back on.

## Documents (RAG)

Workspace → Knowledge → create a collection and upload files, then type `#` in a chat to
attach it. Embeddings run on the CPU (Open WebUI's built-in sentence-transformers model,
downloaded into `data\hf-cache` on first use), so they never compete for VRAM.

## Install on your phone (PWA)

Open `https://ai.<domain>` → Safari: Share → *Add to Home Screen*; Chrome/Android: menu →
*Install app*. It opens full-screen like a native app.

## Voice (optional)

Open WebUI's built-in speech-to-text (local Whisper) and text-to-speech work out of the
box under Admin Panel → Settings → Audio. Local Whisper runs on the CPU by default; keep
it there so it does not take VRAM from the model.
