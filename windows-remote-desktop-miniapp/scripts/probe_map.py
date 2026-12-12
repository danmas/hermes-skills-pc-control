import ctypes
import ctypes.wintypes as wt
import time

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)

u = ctypes.windll.user32

class P(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

class RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                ("r", ctypes.c_long), ("b", ctypes.c_long)]

MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wt.HANDLE, wt.HDC,
                                     ctypes.POINTER(RECT), ctypes.c_double)
mons = []
def _cb(hmon, hdc, lprc, data):
    r = lprc.contents
    mons.append((int(r.l), int(r.t), int(r.r), int(r.b)))
    return 1
u.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
print("monitors:", mons)

orig = P(); u.GetCursorPos(ctypes.byref(orig))

def probe(x, y):
    u.SetCursorPos(x, y)
    time.sleep(0.05)
    p = P(); u.GetCursorPos(ctypes.byref(p))
    return p.x, p.y

print("\n=== probe: задали -> получили ===")
targets = [
    (100, 100), (500, 300), (1000, 600), (1500, 800),
    (1920, 0), (2000, 100), (2500, 500), (3000, 900), (3190, 1014),
    (1536, 864), (1919, 500),
]
for tx, ty in targets:
    gx, gy = probe(tx, ty)
    if (gx, gy) == (tx, ty):
        print(f"  ({tx:>5},{ty:>5}) -> ({gx:>5},{gy:>5})  ТОЧНО")
    else:
        sx = gx/tx if tx else 0
        sy = gy/ty if ty else 0
        print(f"  ({tx:>5},{ty:>5}) -> ({gx:>5},{gy:>5})  СДВИГ  ratio x={sx:.4f} y={sy:.4f}")

u.SetCursorPos(orig.x, orig.y)
print(f"\nкурсор восстановлен в ({orig.x},{orig.y})")
