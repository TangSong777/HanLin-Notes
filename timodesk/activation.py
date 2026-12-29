"""Forward a plain Windows launch before loading the Qt interface."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def preferred_data_dir() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    desktop_data = base / "Data"
    env = os.environ.get("HANLIN_DATA_DIR") or os.environ.get("TIMO_DATA_DIR")
    return desktop_data if (desktop_data / ".hanlin-portable").is_file() or not env else Path(env)


def instance_name(root: Path) -> str:
    identity = os.path.normcase(str(root.resolve()))
    return "HanLinNotes-" + hashlib.sha256(os.fsencode(identity)).hexdigest()


def forward_plain_launch() -> bool:
    if sys.platform != "win32" or len(sys.argv) != 1:
        return False

    try:
        root = preferred_data_dir()
        name = instance_name(root)
        with (root.parent / f".{name}.lock").open("rb") as lock:
            owner = int(lock.readline(24))
        if owner <= 0:
            return False
    except (OSError, ValueError):
        return False

    import ctypes
    from ctypes import wintypes as win

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID, win.DWORD, win.DWORD, win.HANDLE]
    create.restype = win.HANDLE
    server_pid = kernel.GetNamedPipeServerProcessId
    server_pid.argtypes = [win.HANDLE, ctypes.POINTER(win.ULONG)]
    server_pid.restype = win.BOOL
    write = kernel.WriteFile
    write.argtypes = [win.HANDLE, win.LPCVOID, win.DWORD, ctypes.POINTER(win.DWORD), win.LPVOID]
    write.restype = win.BOOL
    close = kernel.CloseHandle
    close.argtypes = [win.HANDLE]
    close.restype = win.BOOL

    generic_write, open_existing = 0x40000000, 3
    security_sqos_present, security_identification = 0x00100000, 0x00010000
    pipe = create(
        r"\\.\pipe" + "\\" + name, generic_write, 0, None, open_existing,
        security_sqos_present | security_identification, None,
    )
    if pipe == ctypes.c_void_p(-1).value:
        return False
    try:
        pid = win.ULONG()
        if not server_pid(pipe, ctypes.byref(pid)) or pid.value != owner:
            return False
        ctypes.windll.user32.AllowSetForegroundWindow(owner)
        packet = b'""\n'  # Same request as the Qt client, with no import path.
        sent = win.DWORD()
        return bool(write(pipe, packet, len(packet), ctypes.byref(sent), None)
                    and sent.value == len(packet) and wait_for_window(owner, timeout=0.4))
    finally:
        close(pipe)


def wait_for_window(pid: int, timeout: float = 2.0) -> bool:
    """Observe a real, visible Qt window before declaring the launch forwarded."""
    import ctypes
    from ctypes import wintypes as win
    import time

    user = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(win.BOOL, win.HWND, win.LPARAM)
    found = False
    title = ctypes.create_unicode_buffer(32)
    monitor = user.MonitorFromRect
    monitor.argtypes = [ctypes.POINTER(win.RECT), win.DWORD]
    monitor.restype = win.HANDLE

    @enum_proc
    def inspect(hwnd, _):
        nonlocal found
        owner = win.DWORD()
        user.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(ctypes.c_void_p(hwnd)) and not user.IsIconic(ctypes.c_void_p(hwnd)):
            user.GetWindowTextW(ctypes.c_void_p(hwnd), title, len(title))
            # The owner can still be waiting at a startup dialog.
            if title.value in {"寒淋笔记", "欢迎使用寒淋笔记", "寒淋笔记 · 解锁数据"}:
                rect = win.RECT()
                if (user.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect))
                        and rect.right > rect.left and rect.bottom > rect.top
                        and monitor(ctypes.byref(rect), 0)):
                    found = True
                    return False
        return True

    deadline = time.monotonic() + timeout
    while True:
        user.EnumWindows(inspect, 0)
        if found or time.monotonic() >= deadline:
            return found
        time.sleep(0.025)
