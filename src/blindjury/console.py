"""The console window blindjury runs in."""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from typing import Any

STD_INPUT_HANDLE = -10
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetConsoleMode.restype = wintypes.BOOL
    return kernel32


@contextlib.contextmanager
def no_quick_edit() -> Iterator[None]:
    """Keep a click in the window from freezing the run (Windows).

    In "QuickEdit" mode a click starts a selection, and while a selection is open Windows blocks
    every program that writes to the console, until Esc: the run would stop following its agents.
    Selecting with the mouse stops working in this window; the window menu (Edit > Mark) still works.
    The previous mode comes back at the end, because the console belongs to the shell too.
    """
    if sys.platform != "win32":
        yield
        return
    import ctypes
    from ctypes import wintypes

    restore = None
    try:
        kernel32 = _kernel32()
        handle = kernel32.GetStdHandle(STD_INPUT_HANDLE & 0xFFFFFFFF)
        mode = wintypes.DWORD()
        # Fails when stdin is not a console (a pipe, a file): then there is nothing to change.
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) and mode.value & ENABLE_QUICK_EDIT_MODE:
            new = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
            if kernel32.SetConsoleMode(handle, new):
                restore = (kernel32, handle, mode.value)
    except (AttributeError, OSError, ValueError):
        restore = None
    try:
        yield
    finally:
        if restore:
            kernel32, handle, old = restore
            # Without EXTENDED_FLAGS Windows ignores the QuickEdit bit.
            kernel32.SetConsoleMode(handle, old | ENABLE_EXTENDED_FLAGS)
