"""Global push-to-talk hotkey for Windows (RegisterHotKey + key-up polling). No third-party hooks.

Pressing the combination calls `on_press`; releasing the main key calls `on_release`.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable

logger = logging.getLogger("jarvis.hotkey")

MODIFIERS = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "pause": 0x13, "insert": 0x2D, "home": 0x24, "end": 0x23,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+shift+space' → (modifier flags, virtual-key code)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    *mods, key = parts
    flags = 0
    for mod in mods:
        if mod not in MODIFIERS:
            raise ValueError(f"unknown modifier: {mod}")
        flags |= MODIFIERS[mod]
    if key in NAMED_KEYS:
        vk = NAMED_KEYS[key]
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    else:
        raise ValueError(f"unknown key: {key}")
    return flags, vk


class GlobalHotkey:
    def __init__(self, spec: str, on_press: Callable[[], None], on_release: Callable[[], None]) -> None:
        self.spec = spec
        self.mods, self.vk = parse_hotkey(spec)
        self.on_press = on_press
        self.on_release = on_release
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.registered = threading.Event()
        self.error: str | None = None

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "global hotkey is only implemented on Windows"
            return False
        self._thread = threading.Thread(target=self._run, name="jarvis-hotkey", daemon=True)
        self._thread.start()
        self.registered.wait(2)
        return self.error is None

    def _run(self) -> None:
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, self.mods | MOD_NOREPEAT, self.vk):
            self.error = f"hotkey {self.spec} is already in use by another application"
            logger.warning(self.error)
            self.registered.set()
            return
        self.registered.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self._safe(self.on_press)
                    # Hold-to-talk: wait until the main key is released.
                    while user32.GetAsyncKeyState(self.vk) & 0x8000:
                        time.sleep(0.03)
                    self._safe(self.on_release)
        finally:
            user32.UnregisterHotKey(None, 1)

    @staticmethod
    def _safe(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:
            logger.exception("hotkey callback failed")

    def stop(self) -> None:
        if sys.platform == "win32" and self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
