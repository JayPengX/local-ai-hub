"""The hub supervisor: turns every service On and Off in order, watches health,
restarts what dies (including after sleep/wake) and keeps the PC awake while On.

Used in-process by the tray app (``tray``) and by ``python -m hub run``.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import httpx

from arbiter.gpu import gpu_info

from . import proc, tunnel
from .config import HubConfig
from .power import KeepAwake
from .registry import AppManifest, load_all

log = logging.getLogger("hub")


class HubState(str, Enum):
    OFF = "off"
    STARTING = "starting"
    ON = "on"
    STOPPING = "stopping"
    ERROR = "error"


@dataclass(eq=False)
class Service:
    name: str
    title: str
    kind: str  # core | app | tunnel
    cmd: list[str] | str | None = None
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    health_url: str | None = None
    stop_url: str | None = None
    stop_cmd: str | None = None
    start_timeout_s: float = 120.0
    required: bool = True
    local_url: str | None = None
    # in-process services (the dashboard) provide these instead of cmd
    start_fn: Callable[[], None] | None = None
    stop_fn: Callable[[], None] | None = None
    alive_fn: Callable[[], bool] | None = None

    proc: object | None = None
    state: str = "stopped"  # stopped | starting | running | unhealthy | error | stopping
    error: str = ""
    fails: int = 0
    restarts: int = 0
    started_at: float | None = None
    manual_stop: bool = False  # stopped from the dashboard: don't auto-start it again

    def alive(self) -> bool:
        if self.alive_fn:
            return self.alive_fn()
        return self.proc is not None and self.proc.poll() is None  # type: ignore[attr-defined]

    def as_dict(self) -> dict:
        return {
            "name": self.name, "title": self.title, "kind": self.kind, "state": self.state,
            "error": self.error, "restarts": self.restarts, "local_url": self.local_url,
            "pid": getattr(self.proc, "pid", None),
            "uptime_s": round(time.time() - self.started_at) if self.started_at else None,
        }


class Hub:
    def __init__(self, cfg: HubConfig, on_change: Callable[[Hub], None] | None = None,
                 dashboard: bool = True) -> None:
        self.cfg = cfg
        self.on_change = on_change
        self.state = HubState.OFF
        self.message = "Off"
        self.lock = threading.RLock()
        self.keep_awake = KeepAwake()
        self.services: dict[str, Service] = {}
        self.apps: list[AppManifest] = []
        self.app_errors: list[str] = []
        self.baseline_vram_mb: int | None = None
        self.last_off_report: dict | None = None
        self._watchdog: threading.Thread | None = None
        self._stop_watch = threading.Event()
        self._with_dashboard = dashboard
        self._dashboard_server = None
        self._dashboard_thread: threading.Thread | None = None
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        self.reload_apps()

    # ----------------------------------------------------------------- state
    @property
    def state_file(self) -> Path:
        return self.cfg.data_dir / "hub-state.json"

    def remembered_state(self) -> str:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8")).get("last_state", "off")
        except Exception:
            return "off"

    def _remember(self, state: str) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps({"last_state": state, "t": time.time()}),
                                   encoding="utf-8")

    def _set(self, state: HubState, message: str) -> None:
        self.state, self.message = state, message
        log.info("hub %s: %s", state.value, message)
        if self.on_change:
            try:
                self.on_change(self)
            except Exception:
                log.exception("on_change callback failed")

    # -------------------------------------------------------------- services
    def reload_apps(self) -> None:
        self.apps, self.app_errors = load_all(self.cfg.apps.manifests, self.cfg.resolve)
        for e in self.app_errors:
            log.warning("app manifest: %s", e)

    def _secret(self, name: str) -> str:
        p = self.cfg.data_dir / "secrets" / name
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
        p.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_urlsafe(32)
        p.write_text(value, encoding="utf-8")
        return value

    def build_services(self) -> dict[str, Service]:
        cfg, root = self.cfg, self.cfg.root
        ms, arb, chat = cfg.model_server, cfg.arbiter, cfg.chat
        out: dict[str, Service] = {}

        env = {
            "OLLAMA_HOST": f"{ms.host}:{ms.port}",
            "OLLAMA_KEEP_ALIVE": ms.keep_alive,
            "OLLAMA_CONTEXT_LENGTH": str(ms.context_length),
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_NUM_PARALLEL": str(arb.max_concurrency),
            "OLLAMA_FLASH_ATTENTION": "1",
            "OLLAMA_KV_CACHE_TYPE": "q8_0",
            "OLLAMA_NOHISTORY": "1",
        }
        if ms.models_dir:
            env["OLLAMA_MODELS"] = str(cfg.resolve(ms.models_dir))
        env.update(ms.env)
        out["model_server"] = Service(
            name="model_server", title="Model server (Ollama)", kind="core",
            cmd=[proc.resolve_exe(ms.exe, root), "serve"], cwd=root, env=env,
            health_url=f"{ms.url}/api/version",
            start_timeout_s=60,
        )
        out["arbiter"] = Service(
            name="arbiter", title="GPU Arbiter", kind="core",
            cmd=[sys.executable, "-m", "arbiter", "--config", str(cfg.path)], cwd=root,
            env={"PYTHONUNBUFFERED": "1"}, health_url=f"{arb.url}/health", start_timeout_s=30,
        )
        exe = cfg.resolve(chat.exe)
        if chat.enabled:
            webui_data = cfg.data_dir / "open-webui"
            webui_data.mkdir(parents=True, exist_ok=True)
            # Open WebUI hard-codes tempfile.mkdtemp(dir='/tmp'); on Windows that is
            # <drive of cwd>:\tmp, which usually doesn't exist.
            (Path(webui_data.anchor) / "tmp").mkdir(exist_ok=True)
            public = (f"https://{cfg.tunnel.fqdn(cfg.tunnel.chat_hostname)}"
                      if cfg.tunnel.enabled else chat.url)
            cenv = {
                "DATA_DIR": str(webui_data),
                "HF_HOME": str(cfg.data_dir / "hf-cache"),
                "WEBUI_SECRET_KEY": self._secret("webui_secret_key"),
                "WEBUI_URL": public,
                "CORS_ALLOW_ORIGIN": ";".join(dict.fromkeys(
                    [public, chat.url, f"http://localhost:{chat.port}"])),
                "ENABLE_OLLAMA_API": "False",
                "ENABLE_OPENAI_API": "True",
                "OPENAI_API_BASE_URL": f"{arb.url}/c/{chat.client_name}/{chat.priority}/v1",
                "OPENAI_API_KEY": arb.api_key or "arbiter",
                "ENABLE_SIGNUP": "False",
                "DEFAULT_USER_ROLE": "pending",
                "ENABLE_COMMUNITY_SHARING": "False",
                "ENABLE_VERSION_UPDATE_CHECK": "False",
                "SCARF_NO_ANALYTICS": "true",
                "DO_NOT_TRACK": "true",
                "ANONYMIZED_TELEMETRY": "false",
                "PYTHONUTF8": "1",
            }
            cenv.update(chat.env)
            out["chat"] = Service(
                name="chat", title="Chat (Open WebUI)", kind="core",
                cmd=[str(exe), "serve", "--host", chat.host, "--port", str(chat.port)],
                cwd=webui_data, env=cenv, health_url=f"{chat.url}/health",
                start_timeout_s=240, local_url=chat.url,
            )
        if self._with_dashboard:
            out["dashboard"] = Service(
                name="dashboard", title="Hub dashboard", kind="core",
                health_url=f"{cfg.dashboard.url}/health", start_timeout_s=20,
                local_url=cfg.dashboard.url, start_fn=self._start_dashboard,
                stop_fn=self._stop_dashboard,
                alive_fn=lambda: bool(self._dashboard_thread and self._dashboard_thread.is_alive()),
            )
        for app in self.apps:
            aenv = {
                "HUB_APP_NAME": app.name,
                "HUB_ARBITER_URL": f"{arb.url}/v1",
                "HUB_ARBITER_BASE": arb.url,
                "HUB_ARBITER_API_KEY": arb.api_key or "",
                "PYTHONUNBUFFERED": "1",
                **app.env,
            }
            if cfg.tunnel.enabled and app.public_hostname:
                aenv["HUB_PUBLIC_URL"] = f"https://{cfg.tunnel.fqdn(app.public_hostname)}"
            out[f"app:{app.name}"] = Service(
                name=f"app:{app.name}", title=app.title, kind="app", cmd=app.start,
                cwd=app.cwd, env=aenv, health_url=app.health,
                stop_url=app.stop if app.stop_is_url else None,
                stop_cmd=None if app.stop_is_url else app.stop,
                start_timeout_s=120, required=False, local_url=app.local_url,
            )
        if cfg.tunnel.enabled:
            out["tunnel"] = Service(
                name="tunnel", title="Cloudflare Tunnel", kind="tunnel",
                cmd=None, cwd=root, health_url=f"http://{cfg.tunnel.metrics}/ready",
                start_timeout_s=60,
            )
        # keep runtime info of services that are already running
        for name in list(out):
            old = self.services.get(name)
            if old and old.alive():
                out[name] = old
        return out

    def _start_service(self, svc: Service) -> bool:
        svc.state, svc.error, svc.fails = "starting", "", 0
        try:
            if svc.start_fn:
                svc.start_fn()
            else:
                cmd = svc.cmd
                if svc.name == "tunnel":
                    conf = tunnel.write_config(self.cfg, self.apps)
                    cmd = [proc.resolve_exe(self.cfg.tunnel.exe, self.cfg.root), "tunnel",
                           "--config", str(conf), "run"]
                svc.proc = proc.spawn(cmd, cwd=svc.cwd or self.cfg.root, env=svc.env,
                                      log_path=self.cfg.logs_dir / f"{svc.name.replace(':', '-')}.log")
        except Exception as exc:
            svc.state, svc.error = "error", f"failed to start: {exc}"
            log.error("%s: %s", svc.name, svc.error)
            return False
        svc.started_at = time.time()
        if self._wait_healthy(svc, svc.start_timeout_s):
            svc.state = "running"
            return True
        if not svc.alive():
            svc.error = svc.error or "process exited during start-up (see its log)"
        else:
            svc.error = svc.error or f"not healthy after {svc.start_timeout_s:.0f}s"
        svc.state = "error"
        log.error("%s: %s", svc.name, svc.error)
        return False

    def _healthy(self, svc: Service) -> bool:
        if not svc.health_url:
            return svc.alive()
        try:
            r = httpx.get(svc.health_url, timeout=3.0)
            return r.status_code < 500
        except httpx.HTTPError:
            return False

    def _wait_healthy(self, svc: Service, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not svc.alive() and not svc.start_fn:
                return False
            if self._healthy(svc):
                return True
            time.sleep(1.0)
        return False

    def _stop_service(self, svc: Service) -> None:
        if svc.state == "stopped" and not svc.alive():
            return
        svc.state = "stopping"
        try:
            if svc.stop_url and svc.alive():
                try:
                    httpx.post(svc.stop_url, timeout=self.cfg.hub.stop_timeout_s)
                except httpx.HTTPError as exc:
                    log.warning("%s: stop URL failed: %s", svc.name, exc)
            elif svc.stop_cmd and svc.alive():
                p = proc.spawn(svc.stop_cmd, cwd=svc.cwd or self.cfg.root, env=svc.env,
                               log_path=self.cfg.logs_dir / f"{svc.name.replace(':', '-')}.log")
                try:
                    p.wait(timeout=self.cfg.hub.stop_timeout_s)
                except Exception:
                    proc.kill_tree(p.pid)
            if svc.stop_fn:
                svc.stop_fn()
            elif svc.proc is not None:
                if svc.stop_url or svc.stop_cmd:
                    try:
                        svc.proc.wait(timeout=self.cfg.hub.stop_timeout_s)  # type: ignore[attr-defined]
                    except Exception:
                        pass
                proc.kill_tree(svc.proc.pid)  # type: ignore[attr-defined]
        finally:
            svc.proc = None
            svc.state = "stopped"
            svc.started_at = None

    # --------------------------------------------------------------- on / off
    def turn_on(self) -> bool:
        with self.lock:
            if self.state in (HubState.ON, HubState.STARTING):
                return self.state == HubState.ON
            self._set(HubState.STARTING, "Starting…")
            self.reload_apps()
            self._evict_foreign_model_servers()
            info = gpu_info()
            self.baseline_vram_mb = info.used_mb if info else None
            self.services = self.build_services()
            self._remember("on")
            ok = self._bring_up()
            self._start_watchdog()
        if ok and self.cfg.hub.preload_default_model:
            threading.Thread(target=self._preload, daemon=True, name="preload").start()
        return ok

    def _bring_up(self) -> bool:
        """Start everything that should run and isn't: core services in order, then
        autostart apps, then the tunnel. Used by turn_on and by the watchdog to finish
        a start-up that an error interrupted."""
        for svc in [s for s in self.services.values() if s.kind == "core"]:
            if svc.alive() and self._healthy(svc):
                svc.state = "running"
                continue
            self._set(HubState.STARTING, f"Starting {svc.title}…")
            if not self._start_service(svc):
                self._set(HubState.ERROR, f"{svc.title}: {svc.error}")
                return False
        for svc in [s for s in self.services.values() if s.kind == "app"]:
            app = self._app(svc.name)
            if (app and app.autostart_with_hub and not svc.manual_stop
                    and svc.restarts == 0 and svc.state == "stopped" and not svc.alive()):
                self._set(HubState.STARTING, f"Starting {svc.title}…")
                self._start_service(svc)
        tsvc = self.services.get("tunnel")
        if tsvc and not (tsvc.alive() and self._healthy(tsvc)):
            self._set(HubState.STARTING, "Connecting Cloudflare Tunnel…")
            if not self._start_service(tsvc):
                self._set(HubState.ERROR, f"Tunnel: {tsvc.error}")
                return False
        if self.cfg.hub.keep_awake_while_on:
            self.keep_awake.enable()
        self._set(HubState.ON, "On")
        return True

    def turn_off(self) -> dict:
        with self.lock:
            self._set(HubState.STOPPING, "Stopping…")
            self._stop_watch.set()
            report: dict = {"stopped": []}
            # 1. apps first: they must save cleanly
            for svc in [s for s in self.services.values() if s.kind == "app"]:
                self._set(HubState.STOPPING, f"Stopping {svc.title} (saving)…")
                self._stop_service(svc)
                report["stopped"].append(svc.name)
            # 2. tunnel
            if "tunnel" in self.services:
                self._stop_service(self.services["tunnel"])
                report["stopped"].append("tunnel")
            # 3. unload the model so VRAM is released even before the server exits
            try:
                r = httpx.post(f"{self.cfg.arbiter.url}/arbiter/unload", timeout=30,
                               headers=self._arbiter_headers())
                report["unloaded"] = r.json().get("unloaded") if r.status_code == 200 else None
            except Exception:
                report["unloaded"] = None
            # 4. remaining services in reverse start order
            for svc in reversed([s for s in self.services.values() if s.kind == "core"]):
                self._set(HubState.STOPPING, f"Stopping {svc.title}…")
                self._stop_service(svc)
                report["stopped"].append(svc.name)
            self._evict_foreign_model_servers()
            self.keep_awake.disable()
            report.update(self._verify_vram_freed())
            self.last_off_report = report
            self._remember("off")
            msg = "Off"
            if report.get("vram_freed") is False:
                msg = (f"Off, but VRAM is still {report['vram_used_mb']} MB "
                       f"(baseline {report['baseline_mb']} MB)")
            self._set(HubState.OFF, msg)
            return report

    def _verify_vram_freed(self) -> dict:
        base = self.baseline_vram_mb
        if base is None:
            return {"vram_freed": None}
        tol = self.cfg.hub.vram_free_tolerance_mb
        used = None
        for _ in range(20):
            info = gpu_info()
            if info is None:
                return {"vram_freed": None}
            used = info.used_mb
            if used <= base + tol:
                return {"vram_freed": True, "vram_used_mb": used, "baseline_mb": base}
            time.sleep(0.5)
        return {"vram_freed": False, "vram_used_mb": used, "baseline_mb": base}

    def _evict_foreign_model_servers(self) -> None:
        """Ollama's own tray app or a stray server would hold the port and VRAM."""
        ours = self.services.get("model_server")
        our_pid = getattr(ours.proc, "pid", None) if ours else None
        for p in proc.find_processes({"ollama app.exe", "ollama.exe", "ollama"}):
            if our_pid and p.pid == our_pid:
                continue
            try:
                parent = p.parent()
                if our_pid and parent and parent.pid == our_pid:
                    continue
            except Exception:
                pass
            log.info("stopping stray %s (pid %s)", p.name(), p.pid)
            proc.kill_tree(p.pid, timeout=5)

    def _arbiter_headers(self) -> dict:
        key = self.cfg.arbiter.api_key
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _preload(self) -> None:
        try:
            httpx.post(f"{self.cfg.arbiter.url}/arbiter/preload", json={}, timeout=600,
                       headers=self._arbiter_headers())
        except Exception as exc:
            log.warning("preload failed: %s", exc)
        if self.on_change:
            self.on_change(self)

    # ------------------------------------------------------------------ apps
    def _app(self, service_name: str) -> AppManifest | None:
        name = service_name.removeprefix("app:")
        return next((a for a in self.apps if a.name == name), None)

    def start_app(self, name: str) -> dict:
        svc = self.services.get(f"app:{name}")
        if svc is None:
            raise KeyError(name)
        if self.state not in (HubState.ON, HubState.ERROR):
            raise RuntimeError("turn the hub on first")
        svc.manual_stop = False
        if svc.alive() and self._healthy(svc):
            return svc.as_dict()
        self._start_service(svc)
        return svc.as_dict()

    def stop_app(self, name: str) -> dict:
        svc = self.services.get(f"app:{name}")
        if svc is None:
            raise KeyError(name)
        svc.manual_stop = True
        self._stop_service(svc)
        return svc.as_dict()

    # -------------------------------------------------------------- watchdog
    def _start_watchdog(self) -> None:
        if self._watchdog and self._watchdog.is_alive():
            return
        self._stop_watch.clear()
        self._watchdog = threading.Thread(target=self._watch, daemon=True, name="watchdog")
        self._watchdog.start()

    def _watch(self) -> None:
        interval = self.cfg.hub.watchdog_interval_s
        last = time.monotonic()
        last_wall = time.time()
        while not self._stop_watch.wait(interval):
            now, wall = time.monotonic(), time.time()
            resumed = (wall - last_wall) > interval * 3 or (now - last) > interval * 3
            last, last_wall = now, wall
            if resumed:
                log.info("resumed from sleep: checking every service")
            if self.state not in (HubState.ON, HubState.ERROR):
                continue
            with self.lock:
                if self._stop_watch.is_set():
                    return
                self._check_services(resumed)

    def _check_services(self, resumed: bool) -> None:
        problems = []
        for svc in self.services.values():
            if svc.state in ("stopped", "stopping"):
                continue
            ok = svc.alive() and self._healthy(svc)
            if ok:
                svc.fails = 0
                if svc.state != "running":
                    svc.state, svc.error = "running", ""
                continue
            svc.fails += 1
            dead = not svc.alive()
            if dead or svc.fails >= 3 or (resumed and svc.kind == "tunnel"):
                log.warning("restarting %s (dead=%s fails=%s)", svc.name, dead, svc.fails)
                self._stop_service(svc)
                svc.restarts += 1
                if not self._start_service(svc) and svc.required:
                    problems.append(f"{svc.title}: {svc.error}")
            else:
                svc.state = "unhealthy"
        if problems:
            self._set(HubState.ERROR, "; ".join(problems))
        elif self.state == HubState.ERROR:
            # finish the start-up the error interrupted (services after the failed one)
            self._bring_up()
        elif self.on_change:
            self.on_change(self)

    # ------------------------------------------------------------- dashboard
    def _start_dashboard(self) -> None:
        import uvicorn

        from .dashboard import create_dashboard

        app = create_dashboard(self)
        config = uvicorn.Config(app, host=self.cfg.dashboard.host, port=self.cfg.dashboard.port,
                                log_level="warning", access_log=False, log_config=None)
        server = uvicorn.Server(config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._dashboard_server = server
        self._dashboard_thread = threading.Thread(target=server.run, daemon=True,
                                                  name="dashboard")
        self._dashboard_thread.start()

    def _stop_dashboard(self) -> None:
        if self._dashboard_server is not None:
            self._dashboard_server.should_exit = True
        if self._dashboard_thread is not None:
            self._dashboard_thread.join(timeout=10)
        self._dashboard_server = None
        self._dashboard_thread = None

    # ---------------------------------------------------------------- status
    def arbiter_status(self) -> dict | None:
        if self.state in (HubState.OFF,):
            return None
        try:
            r = httpx.get(f"{self.cfg.arbiter.url}/arbiter/status", timeout=3,
                          headers=self._arbiter_headers())
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None

    def status(self, with_arbiter: bool = True) -> dict:
        info = gpu_info()
        return {
            "state": self.state.value,
            "message": self.message,
            "services": [s.as_dict() for s in self.services.values()],
            "apps": [
                {"name": a.name, "title": a.title, "local_url": a.local_url,
                 "public_hostname": a.public_hostname, "autostart": a.autostart_with_hub,
                 "description": a.description,
                 "state": (self.services.get(f"app:{a.name}").state
                           if self.services.get(f"app:{a.name}") else "stopped")}
                for a in self.apps
            ],
            "app_errors": self.app_errors,
            "public_urls": tunnel.public_urls(self.cfg, self.apps),
            "gpu": info.as_dict() if info else None,
            "baseline_vram_mb": self.baseline_vram_mb,
            "keep_awake": self.keep_awake.active,
            "arbiter": self.arbiter_status() if with_arbiter else None,
            "last_off_report": self.last_off_report,
        }

    def tail_log(self, service: str, lines: int = 200) -> str:
        path = self.cfg.logs_dir / f"{service.replace(':', '-')}.log"
        if not path.exists():
            return ""
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            data = f.read().decode("utf-8", errors="replace")
        return "\n".join(data.splitlines()[-lines:])
