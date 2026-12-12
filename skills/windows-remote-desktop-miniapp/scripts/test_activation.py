"""Тест активации: клик по перекрытому окну должен его АКТИВИРОВАТЬ.

Сценарий как у пользователя: большое окно перекрыто маленьким.
Клик по большому (в приложении) должен сделать его активным,
чтобы оно могло развернуться.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import urllib.request

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32

_cp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
CFG = json.load(open(_cp, encoding="utf-8")) if os.path.exists(_cp) else {}
BASE = "http://127.0.0.1:%s/s/%s" % (CFG.get("port", 8898), CFG.get("route", "CHANGE_ME"))

u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW.restype = ctypes.c_ssize_t
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t

WM_DESTROY, WM_CLOSE = 0x0002, 0x0010
WM_LBUTTONDOWN = 0x0201
WS_OVERLAPPEDWINDOW = 0x00CF0000

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
_live = []
S = {"ready": threading.Event(), "clicks_big": 0, "clicks_small": 0}


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def worker():
    hinst = k32.GetModuleHandleW(None)

    def make_cls(name, key):
        def wp(h, msg, w, l):
            if msg == WM_LBUTTONDOWN:
                S[key] += 1
                return 0
            if msg == WM_CLOSE:
                u.DestroyWindow(wt.HWND(h)); return 0
            if msg == WM_DESTROY:
                u.PostQuitMessage(0); return 0
            return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), w, l)

        proc = WNDPROC(wp); _live.append(proc)
        wc = WNDCLASS()
        wc.lpfnWndProc = proc; wc.hInstance = hinst; wc.lpszClassName = name
        wc.hCursor = u.LoadCursorW(None, 32512)
        wc.hbrBackground = gdi.CreateSolidBrush(0x00202020)
        u.RegisterClassW(ctypes.byref(wc))
        return name

    cls_big = make_cls("BigWindow", "clicks_big")
    cls_small = make_cls("SmallWindow", "clicks_small")

    # БОЛЬШОЕ окно — как «разворачиваемое»
    big = u.CreateWindowExW(0, cls_big, "BIG WINDOW (target)",
                            WS_OVERLAPPEDWINDOW | 0x10000000,
                            200, 150, 1000, 700, None, None, hinst, None)
    # МАЛЕНЬКОЕ — перекрывает левую часть большого
    small = u.CreateWindowExW(0x00000008, cls_small, "small overlay",
                              WS_OVERLAPPEDWINDOW | 0x10000000,
                              320, 260, 420, 260, None, None, hinst, None)

    S.update({"big": big, "small": small})
    u.ShowWindow(wt.HWND(big), 5)
    u.ShowWindow(wt.HWND(small), 5)
    S["ready"].set()

    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def get(path, t=60):
    with urllib.request.urlopen(BASE + path, timeout=t) as r:
        return json.loads(r.read())


def post(path, body=None, t=90):
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.loads(r.read())


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окна не созданы"); return
    time.sleep(1.2)
    big, small = S["big"], S["small"]

    # точка внутри БОЛЬШОГО, но перекрытая МАЛЕНЬКИМ
    rc = wt.RECT(); u.GetWindowRect(wt.HWND(big), ctypes.byref(rc))
    big_cx = (rc.left + rc.right) // 2
    big_cy = (rc.top + rc.bottom) // 2
    # точка в ВИДИМОЙ части большого окна — правее маленького
    rcs = wt.RECT(); u.GetWindowRect(wt.HWND(small), ctypes.byref(rcs))
    px = rcs.right + 100          # правее маленького
    py = rc.top + 300
    print(f"большое окно: {rc.left},{rc.top} {rc.right-rc.left}x{rc.bottom-rc.top}")
    print(f"маленькое окно: {rcs.left},{rcs.top} {rcs.right-rcs.left}x{rcs.bottom-rcs.top}")
    print(f"точка клика: {px},{py} (видимая часть большого)")

    # маленькое сверху
    u.SetForegroundWindow(wt.HWND(small))
    u.BringWindowToTop(wt.HWND(small))
    time.sleep(0.6)

    fg = u.GetForegroundWindow()
    tb = ctypes.create_unicode_buffer(200)
    if fg: u.GetWindowTextW(fg, tb, 200)
    print(f"\nактивно ДО клика: {tb.value!r}")
    print(f"это большое окно? {fg == big}")

    # снимаем скриншот (запоминаем Z-порядок)
    get("/api/shot?mon=0")
    time.sleep(0.2)

    # клик по точке
    before_big = S["clicks_big"]
    r = post(f"/api/click?x={px}&y={py}")
    print(f"\nклик: ok={r.get('ok')}")
    print(f"  окно-цель: {(r.get('target') or {}).get('title','')!r}")
    time.sleep(0.5)

    fg2 = u.GetForegroundWindow()
    tb2 = ctypes.create_unicode_buffer(200)
    if fg2: u.GetWindowTextW(fg2, tb2, 200)
    print(f"\nактивно ПОСЛЕ клика: {tb2.value!r}")
    print(f"  стало большое окно? {fg2 == big}")
    print(f"  сработало нажатие в большом? {S['clicks_big'] > before_big}")

    ok = (fg2 == big) and (S["clicks_big"] > before_big)
    print("\n" + "="*58)
    print("ВЕРДИКТ:", "клик активировал нужное окно (как на ПК)" if ok else "ОКНО НЕ АКТИВИРОВАЛОСЬ")
    print("="*58)

    u.PostMessageW(wt.HWND(small), wt.UINT(WM_CLOSE), 0, 0)
    u.PostMessageW(wt.HWND(big), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
