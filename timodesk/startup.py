"""Windows login startup for the packaged application."""
from __future__ import annotations

from contextlib import contextmanager
import sys


class StartupEntry:
    KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    NAME = "HanLin-Notes"

    @classmethod
    def for_app(cls):
        if sys.platform == "win32" and getattr(sys, "frozen", False):
            return cls(f'"{sys.executable}"')
        return None

    def __init__(self, command: str):
        self.command = command

    @contextmanager
    def change(self, enabled: bool, silent: bool = True):
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.KEY, 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            try:
                previous = winreg.QueryValueEx(key, self.NAME)
            except FileNotFoundError:
                previous = None
            tray_command = self.command + " --silent"
            desired = (tray_command if silent else self.command, winreg.REG_SZ) if enabled else None
            owned = previous in ((self.command, winreg.REG_SZ), (tray_command, winreg.REG_SZ))
            if previous == desired or (not enabled and not owned):
                yield
                return
            if desired is None:
                winreg.DeleteValue(key, self.NAME)
            else:
                winreg.SetValueEx(key, self.NAME, 0, desired[1], desired[0])
            try:
                yield
            except Exception:
                if previous is None:
                    winreg.DeleteValue(key, self.NAME)
                else:
                    winreg.SetValueEx(key, self.NAME, 0, previous[1], previous[0])
                raise
