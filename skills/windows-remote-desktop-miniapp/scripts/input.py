"""Инъекция мыши через SendInput (атомарно: перемещение + нажатие)."""
import ctypes
import ctypes.wintypes as wt
import time

u = ctypes.windll.user32

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class _INPUTunion(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTunion)]


def _send(flags, dx=0, dy=0):
    inp = INPUT(type=INPUT_MOUSE,
                u=_INPUTunion(mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0,
                                            dwFlags=flags, time=0,
                                            dwExtraInfo=None)))
    n = u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    return n == 1


def move(px, py, settle=0.02):
    """Переместить курсор в физические координаты."""
    ok = u.SetCursorPos(int(px), int(py))
    if settle:
        time.sleep(settle)
    return bool(ok)


def cursor():
    p = wt.POINT()
    u.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def click(px, py, settle=0.03, hold=0.02):
    """Переместить и кликнуть левой кнопкой. Возвращает факт успеха."""
    move(px, py, settle)
    if not _send(MOUSEEVENTF_LEFTDOWN):
        return False
    time.sleep(hold)
    if not _send(MOUSEEVENTF_LEFTUP):
        return False
    return True


def double_click(px, py, settle=0.03):
    move(px, py, settle)
    for _ in range(2):
        _send(MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.01)
        _send(MOUSEEVENTF_LEFTUP)
        time.sleep(0.04)
    return True
