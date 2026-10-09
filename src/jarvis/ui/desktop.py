"""Desktop shell: local server + Edge app window + system tray + global hotkey + background services.

`jarvis app` runs this. A second launch just reopens the window of the running instance.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path
from typing import Any

from jarvis.config import Config, load_config
from jarvis.ui.controller import JarvisApp
from jarvis.ui.server import JarvisServer

logger = logging.getLogger("jarvis.desktop")

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_browser() -> str | None:
    for path in EDGE_PATHS:
        if Path(path).is_file():
            return path
    return shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")


def open_window(url: str, profile_dir: Path) -> bool:
    """Open the UI as a standalone app window (no tabs/address bar). Falls back to the default browser."""
    browser = find_browser()
    if browser:
        profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(  # noqa: S603 - fixed local executable, URL is our loopback server
            [browser, f"--app={url}", f"--user-data-dir={profile_dir}", "--window-size=1600,940",
             "--no-first-run", "--no-default-browser-check"],
            close_fds=True,
        )
        return True
    import webbrowser

    return webbrowser.open(url)


def _instance_file(config: Config) -> Path:
    return config.data_dir / "app.json"


def existing_instance(config: Config) -> dict[str, Any] | None:
    path = _instance_file(config)
    if not path.is_file():
        return None
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        with urllib.request.urlopen(f"http://127.0.0.1:{int(info['port'])}/api/ping", timeout=1):
            return dict(info)
    except Exception:
        return None


def _tray_image() -> Any:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), outline=(34, 184, 232, 255), width=4)
    d.ellipse((14, 14, 50, 50), fill=(22, 63, 85, 255), outline=(127, 216, 245, 255), width=2)
    for i, h in enumerate((8, 14, 18, 14, 8)):
        x = 21 + i * 5
        d.rectangle((x, 32 - h // 2, x + 2, 32 + h // 2), fill=(34, 184, 232, 255))
    return img


class Desktop:
    def __init__(self, config: Config | None = None, open_ui: bool = True) -> None:
        self.config = config or load_config()
        self.open_ui = open_ui
        self.app = JarvisApp(self.config)
        port = int(self.config.get("desktop.port", 0) or 0)
        self.server = JarvisServer(self.app, port=port)
        self.icon: Any = None
        self.hotkey: Any = None
        self.wake: Any = None
        self.services: list[Any] = []
        self._stopped = threading.Event()

    def show(self) -> None:
        open_window(self.server.url, self.config.data_dir / "browser-profile")

    def _toast(self, title: str, body: str) -> None:
        if self.icon is not None and self.config.get("desktop.notifications", True):
            try:
                self.icon.notify(body[:250], title[:60])
            except Exception:
                logger.debug("toast failed", exc_info=True)

    def start_background(self) -> None:
        from jarvis.ui.hotkey import GlobalHotkey
        from jarvis.ui.wakeword import WakeWordListener

        self.server.start()
        info = {"port": self.server.port, "token": self.server.token, "pid": os.getpid()}
        path = _instance_file(self.config)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(info), encoding="utf-8")
        self.app.notifier = self._toast

        # Load the LLM (into VRAM until keep_alive expires) and Whisper ahead of the first question.
        threading.Thread(target=self.app.warmup_llm, name="jarvis-warmup-llm", daemon=True).start()
        threading.Thread(target=self.app.warmup_voice, name="jarvis-warmup", daemon=True).start()

        spec = str(self.config.get("desktop.hotkey", "") or "")
        if spec:
            def press() -> None:
                if self.wake is not None:
                    self.wake.pause()
                self.app.voice_start()

            self.hotkey = GlobalHotkey(spec, press, self.app.voice_stop)
            if not self.hotkey.start():
                self.app.hub.publish("error", message=f"Atajo {spec} no disponible: {self.hotkey.error}")

        self.wake = WakeWordListener(self.app)
        self.wake.start()

        from jarvis.proactive.service import start_services

        self.services = start_services(self.app)

    def quit(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        for svc in self.services:
            try:
                svc.stop()
            except Exception:
                logger.debug("service stop failed", exc_info=True)
        if self.wake is not None:
            self.wake.stop()
        if self.hotkey is not None:
            self.hotkey.stop()
        self.server.stop()
        self.app.close()
        _instance_file(self.config).unlink(missing_ok=True)
        if self.icon is not None:
            self.icon.stop()

    def run(self) -> int:
        import pystray

        self.start_background()
        if self.open_ui:
            self.show()

        def toggle_mute(icon: Any, item: Any) -> None:
            self.app.settings["muted"] = not self.app.settings.get("muted")
            self.app.hub.publish("settings", **self.app.settings)

        menu = pystray.Menu(
            pystray.MenuItem("Abrir JARVIS", lambda: self.show(), default=True),
            pystray.MenuItem("Silenciar voz y avisos", toggle_mute,
                             checked=lambda item: bool(self.app.settings.get("muted"))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir", lambda: self.quit()),
        )
        self.icon = pystray.Icon("jarvis", _tray_image(), "JARVIS", menu)
        try:
            self.icon.run()  # blocks until quit()
        finally:
            self.quit()
        return 0


def run_desktop(config: Config | None = None, open_ui: bool = True) -> int:
    config = config or load_config()
    running = existing_instance(config)
    if running:
        if open_ui:
            url = f"http://127.0.0.1:{running['port']}/?t={running['token']}"
            open_window(url, config.data_dir / "browser-profile")
        return 0
    return Desktop(config, open_ui).run()
