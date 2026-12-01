"""Entry point for the installed Windows application and its uninstaller."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import os
import sys
import time
import webbrowser
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from ctypes import wintypes
from pathlib import Path

from app.console import configure_utf8

ALREADY_EXISTS = 183
WAIT_OBJECT = 0
WAIT_ABANDONED = 0x80
SYNCHRONIZE = 0x00100000


def _winapi(dll, name, args, result):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


class Control:
    def __init__(self, home: Path):
        name = "Local\\MontageBoard-" + hashlib.sha256(os.fsencode(str(home.resolve()).casefold())).hexdigest()[:24]
        self.mutex_name = name + "-instance"
        self.event_name = name + "-stop"
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, text, integer, boolean = wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL
        api = self.kernel
        self.new_mutex = _winapi(api, "CreateMutexW", [ctypes.c_void_p, boolean, text], handle)
        self.new_event = _winapi(api, "CreateEventW", [ctypes.c_void_p, boolean, boolean, text], handle)
        self.open_mutex = _winapi(api, "OpenMutexW", [integer, boolean, text], handle)
        self.open_event = _winapi(api, "OpenEventW", [integer, boolean, text], handle)
        self.wait = _winapi(api, "WaitForSingleObject", [handle, integer], integer)
        self.set = _winapi(api, "SetEvent", [handle], boolean)
        self.release = _winapi(api, "ReleaseMutex", [handle], boolean)
        self.close = _winapi(api, "CloseHandle", [handle], boolean)
        self.event = None

    @contextmanager
    def owner(self):
        handle = self.new_mutex(None, True, self.mutex_name)
        error = ctypes.get_last_error()
        if not handle:
            raise ctypes.WinError(error)
        owned = error != ALREADY_EXISTS
        try:
            if owned:
                self.event = self.new_event(None, True, False, self.event_name)
                if not self.event:
                    raise ctypes.WinError(ctypes.get_last_error())
            yield owned
        finally:
            if self.event:
                self.close(self.event)
            if owned:
                self.release(handle)
            self.close(handle)

    def stopping(self) -> bool:
        return bool(self.event and self.wait(self.event, 0) == WAIT_OBJECT)

    def stop(self) -> int:
        mutex = self.open_mutex(SYNCHRONIZE | 1, False, self.mutex_name)
        if not mutex:
            return 0 if ctypes.get_last_error() == 2 else 1
        try:
            # The mutex is created just before the event on a concurrent startup.
            deadline = time.monotonic() + 2
            while not (event := self.open_event(2, False, self.event_name)) and time.monotonic() < deadline:
                if self.wait(mutex, 50) in (WAIT_OBJECT, WAIT_ABANDONED):
                    self.release(mutex)
                    return 0
            if event:
                try:
                    if not self.set(event):
                        return 1
                finally:
                    self.close(event)
            if self.wait(mutex, 20000) not in (WAIT_OBJECT, WAIT_ABANDONED):
                return 1
            self.release(mutex)
            return 0
        finally:
            self.close(mutex)


def _error(text: str, *, background: bool) -> int:
    print(text, file=sys.stderr)
    if not background:
        message = _winapi(ctypes.WinDLL("user32"), "MessageBoxW",
                          [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT], ctypes.c_int)
        message(None, text, "Montage Board", 0x10)
    return 1


def main() -> int:
    configure_utf8()
    parser = argparse.ArgumentParser(description="Montage Board for Windows")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--open", action="store_true", help="open the browser (default)")
    modes.add_argument("--background", action="store_true", help="start without opening the browser")
    modes.add_argument("--stop", action="store_true", help="stop the installed application")
    args = parser.parse_args()
    if sys.platform != "win32":
        return 1
    os.environ["MB_DESKTOP"] = "1"
    home = Path(os.environ["APPDATA"]) / "Montage Board"
    control = Control(home)
    if args.stop:
        return control.stop()

    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    file = logs / "montage.log"
    if file.exists() and file.stat().st_size >= 2 * 1024**2:
        try:
            file.replace(logs / "montage.previous.log")
        except OSError:
            pass
    with file.open("a", encoding="utf-8", buffering=1) as log, redirect_stdout(log), redirect_stderr(log):
        print(f"Python UTF-8 mode: {sys.flags.utf8_mode}")
        try:
            from run import _is_montage_board, _port_in_use, main as serve, settings

            with control.owner() as owned:
                port = settings.local_port
                if not owned:
                    if args.background:
                        return 0
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        if _is_montage_board(port):
                            webbrowser.open(f"http://localhost:{port}/")
                            return 0
                        time.sleep(0.2)
                    return _error("Montage Board не ответила. Проверьте журнал запуска.", background=False)
                if _port_in_use(port):
                    return _error(f"Порт {port} занят. Закройте приложение, которое его использует.",
                                  background=args.background)
                return serve([] if args.background else ["--open"], stop_requested=control.stopping)
        except Exception as exc:
            print(f"Startup failed: {type(exc).__name__}", file=sys.stderr)
            return _error(f"Не удалось запустить Montage Board. Журнал: {file}", background=args.background)


if __name__ == "__main__":
    sys.exit(main())
