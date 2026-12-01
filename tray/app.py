"""System-tray On/Off switch for the hub.

Left-click toggles. Right-click: Turn On, Turn Off, Open Chat, Open Dashboard,
each registered app, Settings, Quit. Remembers the last state (default Off).
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from hub.config import HubConfig, load
from hub.supervisor import Hub, HubState
from hub.tunnel import public_urls as tunnel_urls

from . import autostart

log = logging.getLogger("tray")

COLORS = {
    HubState.ON: (34, 170, 85),
    HubState.OFF: (150, 155, 165),
    HubState.STARTING: (230, 170, 20),
    HubState.STOPPING: (230, 170, 20),
    HubState.ERROR: (220, 60, 60),
}
LABELS = {
    HubState.ON: "On", HubState.OFF: "Off", HubState.STARTING: "Starting…",
    HubState.STOPPING: "Stopping…", HubState.ERROR: "Error",
}


def make_icon(color: tuple[int, int, int], ring: bool = False) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if ring:  # hollow ring while off, so it reads as "not running"
        d.ellipse((6, 6, 58, 58), outline=color + (255,), width=9)
    else:
        d.ellipse((6, 6, 58, 58), fill=color + (255,))
        d.ellipse((24, 24, 40, 40), fill=(255, 255, 255, 230))
    return img


def single_instance(name: str = "Local\\LocalAIHubTray") -> bool:
    if sys.platform != "win32":
        return True
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW(None, False, name)
    return k32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


class TrayApp:
    def __init__(self, cfg: HubConfig) -> None:
        self.cfg = cfg
        self.settings_path = cfg.data_dir / "tray-settings.json"
        self.settings = self._load_settings()
        cfg.hub.keep_awake_while_on = self.settings.get("keep_awake", cfg.hub.keep_awake_while_on)
        self._refresh_lock = threading.Lock()
        self._icons = {s: make_icon(c, ring=s == HubState.OFF) for s, c in COLORS.items()}
        self._shown_state = HubState.OFF
        self.hub = Hub(cfg, on_change=lambda _h: self.refresh())
        self.icon = pystray.Icon("local-ai-hub", self._icons[HubState.OFF],
                                 "Local AI Hub: Off", menu=self._menu())
        self._busy = threading.Lock()
        self._tooltip_extra = ""

    # -------------------------------------------------------------- settings
    def _load_settings(self) -> dict:
        try:
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_settings(self) -> None:
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(self.settings, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------ menu
    def _menu(self) -> pystray.Menu:
        def opener(url: str):
            return lambda: webbrowser.open(url)  # pystray actions take 0-2 arguments

        def app_items():
            urls = tunnel_urls(self.cfg, self.hub.apps)
            return [pystray.MenuItem(f"Open {app.title}",
                                     opener(urls.get(app.name) or app.local_url))
                    for app in self.hub.apps]

        return pystray.Menu(
            pystray.MenuItem(lambda _i: f"Local AI Hub: {LABELS[self.hub.state]}", None,
                             enabled=False),
            pystray.MenuItem("Toggle", self.toggle, default=True, visible=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Turn On", lambda: self._run(self.hub.turn_on),
                             enabled=lambda _i: self.hub.state in (HubState.OFF, HubState.ERROR)),
            pystray.MenuItem("Turn Off", lambda: self._run(self.hub.turn_off),
                             enabled=lambda _i: self.hub.state in (HubState.ON, HubState.ERROR)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Chat", self.open_chat,
                             enabled=lambda _i: self.cfg.chat.enabled),
            pystray.MenuItem("Open Dashboard", self.open_dashboard),
            pystray.MenuItem("Apps", pystray.Menu(lambda: app_items() or [
                pystray.MenuItem("No registered apps", None, enabled=False)])),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Settings", pystray.Menu(
                pystray.MenuItem("Keep PC awake while On", self.toggle_keep_awake,
                                 checked=lambda _i: self.cfg.hub.keep_awake_while_on),
                pystray.MenuItem("Start with Windows", self.toggle_autostart,
                                 checked=lambda _i: autostart.is_enabled()),
                pystray.MenuItem("Edit config.yaml", self.open_config),
                pystray.MenuItem("Open logs folder", lambda: os.startfile(self.cfg.logs_dir)),
            )),
            pystray.MenuItem("Quit", self.quit),
        )

    def _run(self, fn) -> None:
        def work():
            if not self._busy.acquire(blocking=False):
                return
            try:
                fn()
            except Exception:
                log.exception("action failed")
            finally:
                self._busy.release()
                self.refresh()

        threading.Thread(target=work, daemon=True).start()

    def toggle(self, *_):
        if self.hub.state in (HubState.ON, HubState.ERROR):
            self._run(self.hub.turn_off)
        elif self.hub.state == HubState.OFF:
            self._run(self.hub.turn_on)

    def open_chat(self, *_):
        urls = tunnel_urls(self.cfg, self.hub.apps)
        webbrowser.open(urls.get("chat") or self.cfg.chat.url)

    def open_dashboard(self, *_):
        webbrowser.open(self.cfg.dashboard.url)

    def open_config(self, *_):
        path = self.cfg.path
        if path and path.exists():
            os.startfile(path)

    def toggle_keep_awake(self, *_):
        on = not self.cfg.hub.keep_awake_while_on
        self.cfg.hub.keep_awake_while_on = on
        self.settings["keep_awake"] = on
        self._save_settings()
        if self.hub.state == HubState.ON:
            (self.hub.keep_awake.enable if on else self.hub.keep_awake.disable)()

    def toggle_autostart(self, *_):
        if autostart.is_enabled():
            autostart.disable()
        else:
            autostart.enable(self.cfg.path)

    def quit(self, *_):
        def work():
            with self._busy:
                if self.hub.state != HubState.OFF:
                    # Quitting is not the same as choosing Off: keep the remembered state.
                    remembered = self.hub.remembered_state()
                    self.hub.turn_off()
                    self.hub._remember(remembered)
            self.icon.stop()

        threading.Thread(target=work, daemon=True).start()

    # --------------------------------------------------------------- display
    def refresh(self) -> None:
        # pystray's Win32 icon handle is not thread-safe: serialize updates and only
        # swap the image when the state actually changed.
        with self._refresh_lock:
            state = self.hub.state
            try:
                if state != self._shown_state:
                    self.icon.icon = self._icons[state]
                    self._shown_state = state
                tip = f"Local AI Hub: {LABELS[state]}"
                if state in (HubState.ERROR, HubState.STARTING, HubState.STOPPING):
                    tip += f"\n{self.hub.message}"
                tip += self._tooltip_extra if state == HubState.ON else ""
                self.icon.title = tip[:127]
                self.icon.update_menu()
            except Exception:
                log.debug("tray refresh failed", exc_info=True)

    def _tooltip_loop(self) -> None:
        while True:
            time.sleep(10)
            if self.hub.state != HubState.ON:
                self._tooltip_extra = ""
                continue
            try:
                st = self.hub.status()
                arb = st.get("arbiter") or {}
                gpu = st.get("gpu") or {}
                parts = [f"\nModel: {arb.get('loaded_model') or 'none loaded'}"]
                if gpu:
                    parts.append(f"\nVRAM {gpu['used_mb'] / 1024:.1f}/{gpu['total_mb'] / 1024:.1f} GB")
                url = st["public_urls"].get("chat")
                if url:
                    parts.append(f"\n{url.removeprefix('https://')}")
                self._tooltip_extra = "".join(parts)
                self.refresh()
            except Exception:
                log.debug("tooltip refresh failed", exc_info=True)

    def run(self) -> None:
        def setup(icon):
            icon.visible = True
            threading.Thread(target=self._tooltip_loop, daemon=True).start()
            if self.hub.remembered_state() == "on":
                self._run(self.hub.turn_on)
            self.refresh()

        self.icon.run(setup=setup)


def setup_logging(cfg: HubConfig) -> None:
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(cfg.logs_dir / "hub.log", maxBytes=2_000_000, backupCount=2,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    # pythonw has no console: make sure crashes end up in the log
    def excepthook(exc_type, exc, tb):
        log.critical("uncaught exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook
    threading.excepthook = lambda args: log.critical(
        "uncaught exception in thread %s", args.thread.name if args.thread else "?",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def main(argv: list[str] | None = None) -> None:
    import argparse

    p = argparse.ArgumentParser(prog="tray")
    p.add_argument("--config", default=None)
    args = p.parse_args(argv)
    cfg = load(Path(args.config) if args.config else None)
    setup_logging(cfg)
    if not single_instance():
        log.info("tray already running; exiting")
        return
    TrayApp(cfg).run()
