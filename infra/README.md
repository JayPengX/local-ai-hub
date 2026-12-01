# Remote access setup (Phase A3)

Goal: from any phone or laptop, with nothing installed, open `https://ai.<domain>`,
pass a Cloudflare login, and chat. When the hub is Off, the same address shows a
friendly "Your local AI is off" page that reconnects by itself.

```
phone ──HTTPS──► Cloudflare edge ──► Access (login wall) ──► Worker (offline page)
                                                              │
                                              Cloudflare Tunnel (outbound from the PC)
                                                              │
                         PC: Open WebUI :8080 · dashboard :8601 · apps (e.g. show :8700)
```

- No ports are opened on your router, and your home IP stays hidden: `cloudflared`
  makes an **outgoing** connection to Cloudflare.
- Only the chat UI, the dashboard and registered apps are routed. The model server
  (`:11434`) and the arbiter (`:8600`) are never exposed; `hub/tunnel.py` refuses to.
- Turning the hub On is always done at the PC (no remote wake).

This PC uses the domain **from `config.yaml` → `tunnel.domain`** with these hostnames:

| Hostname | Goes to |
|---|---|
| `ai.<domain>` | Open WebUI (chat) |
| `hub.<domain>` | Hub dashboard |
| `<app>.<domain>` | each registered app with `public_hostname` (e.g. `show.<domain>`) |

## 0. Prerequisites

- The domain uses **Cloudflare DNS** (its nameservers point to Cloudflare). If it is
  registered elsewhere: Cloudflare dashboard → *Add a domain* → follow the steps to
  change the nameservers at your registrar. Free plan is enough.
- Cloudflare **Zero Trust** is enabled on the account (dashboard → *Zero Trust*; the
  free plan covers up to 50 users). Pick any team name; it becomes
  `<team>.cloudflareaccess.com`.
- The hub works locally first (Phases A1–A2): tray icon turns green and
  `http://127.0.0.1:8080` shows the chat. **Create your Open WebUI admin account
  locally before exposing it.**

## 1. Create the tunnel and DNS records

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup-tunnel.ps1
```

The first run opens a browser for `cloudflared tunnel login`: choose your domain and
authorize. The script then creates the tunnel `local-ai-hub`, stores its credentials
in `data\cloudflared\tunnel.json` (gitignored, keep it private), and creates proxied
CNAME records for every hostname. Re-run it after registering a new app with a
`public_hostname`.

Then in `config.yaml`:

```yaml
tunnel:
  enabled: true
  domain: <your domain>
```

Turn the hub Off and On again. The tray turns green only once the tunnel reports
ready (`http://127.0.0.1:20241/ready`).

## 2. Cloudflare Access (the login wall)

Do this **before** relying on the URLs; until then anyone who guesses the hostname
reaches the Open WebUI login page.

1. Zero Trust dashboard → **Access → Applications → Add an application → Self-hosted**.
2. Name: `Local AI Hub`. Session duration: `1 month` (or what you like).
3. **Public hostnames**: add one entry per hostname: `ai`, `hub`, and each app
   (`show`, …) on your domain.
4. **Policies → Add a policy**: name `Allowed people`, action **Allow**, include
   **Emails**: your email address. To let someone else in later, add their email here
   (and create them an Open WebUI account, see below).
5. **Login methods**: *One-time PIN* is on by default (a code is emailed to you).
   Optionally add *Google* under Settings → Authentication.
6. Save. Copy the application's **AUD tag** (Application → Overview / Basic information).

Optional but recommended, a second check in the dashboard itself, in `config.yaml`:

```yaml
tunnel:
  access:
    team_domain: <team>.cloudflareaccess.com
    audiences: ["<AUD tag>"]
```

With this set, the dashboard rejects any tunnel request without a valid Access token,
even if the Access policy is ever misconfigured.

Open WebUI keeps its own login as a second layer, with sign-ups disabled.

## 3. Offline page (Cloudflare Worker)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-worker.ps1
```

The first run opens a browser for `wrangler login`. The Worker is attached to every
hub hostname (`<host>/*` routes). It forwards requests normally; when the tunnel is
down (error 1033/530) or the origin answers 502–504 it serves the offline page, which
checks every 15 seconds and reloads into the app as soon as the hub answers. API
calls (non-HTML requests) get a JSON 503 instead of HTML. Re-run after adding apps.

Tests for the Worker: `node --test infra/worker/test/`.

## 4. Check it (acceptance test)

1. Hub **On**. On a phone using **mobile data** (Wi-Fi off), open `https://ai.<domain>`.
2. Cloudflare asks for your email → enter the emailed code → Open WebUI login → chat.
3. Turn the hub **Off** at the PC. Reload on the phone: the offline page appears.
4. Turn the hub **On**. Within ~15 s of the tray turning green, the phone redirects
   back into the chat by itself.
5. Install as an app: Safari → Share → *Add to Home Screen* (iPhone) or Chrome menu →
   *Install app* (Android).

## Adding another person later

1. Access policy → add their email.
2. Open WebUI → Admin Panel → Users → **+** → create their account (role *user*).
   Sign-ups stay disabled; the admin creates every account.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Offline page while the tray is green | Dashboard → Services → *Cloudflare Tunnel* → Log. Check `data\cloudflared\config.yml` and that `tunnel.json` exists. |
| Error 1033 instead of the offline page | The Worker is not deployed on that hostname: run `scripts\deploy-worker.ps1`. |
| Access loops back to the login | Clear cookies for the domain; check the email is in the policy. |
| Dashboard says "Cloudflare Access login required" | `tunnel.access.audiences` does not match the application's AUD tag. |
| A new app's hostname 404s | Re-run `scripts\setup-tunnel.ps1` and `scripts\deploy-worker.ps1`, add the hostname to the Access app, then turn the hub Off/On. |
| Works on Wi-Fi but not mobile data | DNS not proxied (orange cloud) or not yet propagated; wait a few minutes. |
