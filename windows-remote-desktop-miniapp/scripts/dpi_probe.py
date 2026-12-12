"""Калибровка: проверяем, что DPI-aware процесс даёт согласованные
физические координаты во ВСЕХ источниках (метрики, ImageGrab, SetCursorPos)."""
import ctypes
import ctypes.wintypes as wt
import json
import sys

# --- КРИТИЧНО: объявить DPI-awareness ДО любых вызовов GDI/юзер ---
try:
    # PER_MONITOR_AWARE_V2 = -4
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    mode = "PMv2"
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR
        mode = "per-monitor"
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()
        mode = "system"

u = ctypes.windll.user32
shcore = ctypes.windll.shcore

print("dpi mode:", mode)

class RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                ("r", ctypes.c_long), ("b", ctypes.c_long)]

MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wt.HANDLE, wt.HDC,
                                     ctypes.POINTER(RECT), ctypes.c_double)
mons = []

def _cb(hmon, hdc, lprc, data):
    r = lprc.contents
    dx, dy = wt.UINT(), wt.UINT()
    shcore.GetDpiForMonitor(wt.HANDLE(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
    mons.append({"x": int(r.l), "y": int(r.t),
                 "w": int(r.r - r.l), "h": int(r.b - r.t),
                 "dpi": int(dx.value)})
    return 1

u.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
print("monitors:", json.dumps(mons))

# виртуальный десктоп
vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
print(f"virtual: x={vx} y={vy} {vw}x{vh}")

# скриншот
from PIL import ImageGrab
im = ImageGrab.grab(all_screens=True)
print(f"ImageGrab: {im.size}")

# курсор
class P(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

p = P(); u.GetCursorPos(ctypes.byref(p))
print(f"cursor: ({p.x},{p.y})")

# тест: поставить курсор в правый нижний угол области второго монитора
m2 = mons[-1] if len(mons) > 1 else mons[0]
tx, ty = m2["x"] + m2["w"] - 10, m2["y"] + m2["h"] - 10
u.SetCursorPos(tx, ty)
import time; time.sleep(0.1)
q = P(); u.GetCursorPos(ctypes.byref(q))
print(f"SetCursorPos({tx},{ty}) -> ({q.x},{q.y})  {'OK' if (q.x,q.y)==(tx,ty) else 'MISMATCH'}")
u.SetCursorPos(p.x, p.y)

# вердикт
ok_metrics = (vw, vh) == im.size
print()
print("=== ВЕРДИКТ ===")
print(f"metrics == screenshot : {ok_metrics}  ({vw}x{vh} vs {im.size[0]}x{im.size[1]})")
print(f"cursor в физ.пикселях: {(q.x,q.y)==(tx,ty)}")
print("=> маппинг ЛИНЕЙНЫЙ" if ok_metrics else "=> нужен per-monitor маппинг")
