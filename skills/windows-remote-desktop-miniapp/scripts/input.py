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


# --------------------------------------------------------------- drag
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010


def mouse_down(button="left"):
    return _send(MOUSEEVENTF_LEFTDOWN if button == "left"
                 else MOUSEEVENTF_RIGHTDOWN)


def mouse_up(button="left"):
    return _send(MOUSEEVENTF_LEFTUP if button == "left"
                 else MOUSEEVENTF_RIGHTUP)


def drag(x0, y0, x1, y1, steps=14, step_delay=0.012, settle=0.05,
         button="left"):
    """Выделение мышью: нажать, провести, отпустить.

    Промежуточные перемещения ОБЯЗАТЕЛЬНЫ. Если сделать down -> SetCursorPos
    -> up, приложение получит «щелчок в конце», а не выделение: оно
    отслеживает движение между down и up. Windows шлёт WM_MOUSEMOVE именно
    на SetCursorPos, поэтому достаточно серии перемещений.

    button: 'left' — обычное выделение текста, 'right' — перетаскивание
    правой кнопкой (меню появляется при отпускании).

    Возвращает (ok, точек_перемещения).
    """
    move(x0, y0, settle)
    if not mouse_down(button):
        return False, 0
    moved = 0
    try:
        for i in range(1, steps + 1):
            x = int(x0 + (x1 - x0) * i / steps)
            y = int(y0 + (y1 - y0) * i / steps)
            # settle=0: пауза между шагами задаётся отдельно, иначе drag
            # растягивается на секунды и приложение не успевает за курсором
            if move(x, y, settle=0):
                moved += 1
            if step_delay:
                time.sleep(step_delay)
        time.sleep(settle)
    finally:
        mouse_up(button)
    return True, moved


def drag_select_box(x0, y0, x1, y1, **kw):
    """Выделение рамкой в любую сторону (правый-нижний угол может быть
    левее/выше стартовой точки)."""
    return drag(x0, y0, x1, y1, **kw)
