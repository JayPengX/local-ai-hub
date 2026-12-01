// Offline-page Worker for the Local AI Hub hostnames (ai., hub., and app hostnames).
//
// Forwards every request to the origin (the Cloudflare Tunnel). If the hub is off
// (tunnel down => 530/1033, or a 502/503/504 from the origin), it answers with a
// friendly page that checks again every 15 s and reloads as soon as the hub is back.

const OFFLINE_STATUSES = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);
const RETRY_SECONDS = 15;

export default {
  async fetch(request) {
    const isProbe = request.headers.get("x-hub-probe") === "1";
    let response;
    try {
      response = await fetch(request);
    } catch (err) {
      return offline(request, isProbe, "unreachable");
    }
    if (OFFLINE_STATUSES.has(response.status)) {
      return offline(request, isProbe, String(response.status));
    }
    return response;
  },
};

function wantsHtml(request) {
  if (request.method !== "GET") return false;
  const accept = request.headers.get("accept") || "";
  return accept.includes("text/html");
}

function offline(request, isProbe, reason) {
  const headers = {
    "cache-control": "no-store",
    "x-hub-offline": "1",
    "x-hub-offline-reason": reason,
    "retry-after": String(RETRY_SECONDS),
  };
  if (isProbe || !wantsHtml(request)) {
    return new Response(
      JSON.stringify({ error: { message: "The local AI hub is off.", type: "hub_offline", code: 503 } }),
      { status: 503, headers: { ...headers, "content-type": "application/json" } },
    );
  }
  const host = new URL(request.url).hostname;
  return new Response(page(host), {
    status: 503,
    headers: { ...headers, "content-type": "text/html; charset=utf-8" },
  });
}

function page(host) {
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0f1115">
<title>Local AI is off</title>
<style>
  :root { --bg:#f6f7f9; --card:#fff; --text:#16181d; --muted:#646b78; --line:#e3e6eb; --accent:#2f6fed; }
  @media (prefers-color-scheme: dark) { :root { --bg:#0f1115; --card:#171a21; --text:#e7e9ee; --muted:#9aa1ad; --line:#262a33; --accent:#6b9bff; } }
  * { box-sizing: border-box; }
  body { margin:0; min-height:100vh; min-height:100dvh; display:grid; place-items:center; padding:16px;
         background:var(--bg); color:var(--text); font:16px/1.5 system-ui,-apple-system,"Segoe UI","Noto Sans TC",sans-serif; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:28px 24px; max-width:440px; width:100%; text-align:center; }
  .ring { width:56px; height:56px; border-radius:50%; border:8px solid var(--line); margin:0 auto 16px; position:relative; }
  .ring::after { content:""; position:absolute; inset:-8px; border-radius:50%; border:8px solid transparent;
                 border-top-color:var(--accent); animation:spin 1.6s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) { .ring::after { animation:none; } }
  h1 { font-size:20px; margin:0 0 8px; }
  p { margin:0 0 8px; color:var(--muted); }
  .zh { margin-top:14px; }
  .status { font-size:13px; margin-top:16px; color:var(--muted); }
  button { margin-top:12px; font:inherit; font-size:14px; padding:8px 14px; border-radius:10px; border:1px solid var(--line);
           background:var(--bg); color:var(--text); cursor:pointer; }
</style>
</head>
<body>
<main class="card">
  <div class="ring" aria-hidden="true"></div>
  <h1>Your local AI is off right now.</h1>
  <p>This page will connect automatically when it's switched on.</p>
  <p class="zh" lang="zh-Hant">你的本地 AI 目前已關閉。開啟後，此頁面會自動連線。</p>
  <div class="status" id="status" role="status">Checking every ${RETRY_SECONDS} seconds…</div>
  <button type="button" id="now">Check now</button>
</main>
<script>
  const statusEl = document.getElementById("status");
  let timer = null, left = ${RETRY_SECONDS};
  async function probe() {
    statusEl.textContent = "Checking…";
    try {
      const r = await fetch(location.href, { cache: "no-store", redirect: "manual",
                                              headers: { "x-hub-probe": "1" } });
      // Back online (or Access wants a fresh login, which shows as a redirect): reload.
      if (r.type === "opaqueredirect" || !r.headers.get("x-hub-offline")) { location.reload(); return; }
    } catch (e) { /* still offline or network blip */ }
    left = ${RETRY_SECONDS};
    tick();
  }
  function tick() {
    clearTimeout(timer);
    statusEl.textContent = "Still off. Checking again in " + left + " s…";
    if (left-- <= 0) { probe(); return; }
    timer = setTimeout(tick, 1000);
  }
  document.getElementById("now").onclick = probe;
  document.addEventListener("visibilitychange", () => { if (!document.hidden) probe(); });
  tick();
</script>
</body>
</html>`;
}
