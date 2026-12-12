"""Тест прямого клика: клик по окну, перекрытому другим окном.

Проверяем главное: клик должен срабатывать в НУЖНОМ окне,
даже если сверху лежит помеха (как Telegram), и НЕ двигать курсор.
"""
import ctypes
import ctypes.wintypes as wt
import json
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
B_API = "http://127.0.0.1:8898/s/rmk42"

u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW.restype = ctypes.c_ssize_t
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t

WM_DESTROY, WM_CLOSE, WM_SETFONT = 0x0002, 0x0010, 0x0030
WM_GETTEXT, WM_GETTEXTLENGTH, WM_SETTEXT = 0x000D, 0x000E, 0x000C
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD, WS_VISIBLE, WS_BORDER, WS_VSCROLL = 0x40000000, 0x10000000, 0x00800000, 0x00200000
ES_MULTILINE, ES_AUTOVSCROLL = 0x0004, 0x0040

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
_live = []
S = {"ready": threading.Event(), "clicks": [], "btn_hwnd": None}


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def make_btn_proc():
    """Своя оконная процедура для «кнопки» — считаем клики."""
    def wp(h, msg, w, l):
        if msg == WM_LBUTTONDOWN:
            S["clicks"].append(("down", time.time()))
            return 0
        if msg == WM_LBUTTONUP:
            S["clicks"].append(("up", time.time()))
            return 0
        if msg == WM_CLOSE:
            u.DestroyWindow(wt.HWND(h)); return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0); return 0
        return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), w, l)
    return WNDPROC(wp)


def worker():
    hinst = k32.GetModuleHandleW(None)
    cls_main = "DirectMain"
    cls_btn = "DirectBtn"
    cls_obs = "DirectObs"

    def wp_main(h, msg, w, l):
        if msg == WM_CLOSE:
            u.DestroyWindow(wt.HWND(h)); return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0); return 0
        return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), w, l)

    p_main = WNDPROC(wp_main); _live.append(p_main)
    p_btn = make_btn_proc(); _live.append(p_btn)

    for name, proc, brush in ((cls_main, p_main, 0x00202020),
                              (cls_btn, p_btn, 0x00246a2e),
                              (cls_obs, p_main, 0x00202080)):
        wc = WNDCLASS()
        wc.lpfnWndProc = proc; wc.hInstance = hinst; wc.lpszClassName = name
        wc.hCursor = u.LoadCursorW(None, 32512)
        wc.hbrBackground = gdi.CreateSolidBrush(brush)
        u.RegisterClassW(ctypes.byref(wc))

    main = u.CreateWindowExW(0, cls_main, "DIRECT TEST (main)",
                             WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                             300, 250, 700, 400, None, None, hinst, None)
    # «кнопка» — дочернее окно внутри main
    btn = u.CreateWindowExW(0, cls_btn, "BTN",
                            WS_CHILD | WS_VISIBLE | WS_BORDER,
                            40, 40, 300, 120, main, 1001, hinst, None)
    # помеха: отдельное верхнее окно, перекрывает кнопку
    obs = u.CreateWindowExW(0, cls_obs, "OBSTRUCTION ON TOP",
                            WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                            330, 280, 600, 300, None, None, hinst, None)

    S.update({"main": main, "btn": btn, "obs": obs})
    u.ShowWindow(wt.HWND(main), 5)
    u.ShowWindow(wt.HWND(obs), 5)
    S["ready"].set()

    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def post(path, body=None, t=90):
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(B_API + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.loads(r.read())


def get(path, t=60):
    with urllib.request.urlopen(B_API + path, timeout=t) as r:
        return json.loads(r.read())


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окна не созданы"); return
    main_w, btn, obs = S["main"], S["btn"], S["obs"]
    time.sleep(1.2)

    # центр кнопки в экранных координатах
    rc = wt.RECT()
    u.GetWindowRect(wt.HWND(btn), ctypes.byref(rc))
    cx, cy = (rc.left + rc.right)//2, (rc.top + rc.bottom)//2
    print(f"кнопка: экранные координаты центра = {cx},{cy}")

    # 1. скриншот, пока кнопка видна (помеху опустим ниже)
    u.SetForegroundWindow(wt.HWND(main_w))
    time.sleep(0.5)
    d = get("/api/shot?mon=0")
    print(f"скриншот снят (k={d['k']:.2f})")

    # 2. помеха сверху
    u.SetForegroundWindow(wt.HWND(obs))
    u.BringWindowToTop(wt.HWND(obs))
    time.sleep(0.6)
    h_at = u.WindowFromPoint(wt.POINT(cx, cy))
    tb = ctypes.create_unicode_buffer(200)
    if h_at:
        u.GetWindowTextW(h_at, tb, 200)
    print(f"сверху в точке: {tb.value[:40]!r}  <- помеха")

    # запомнить позицию курсора — прямой клик не должен его двигать
    cur = wt.POINT(); u.GetCursorPos(ctypes.byref(cur))
    print(f"курсор до клика: {cur.x},{cur.y}")

    # 3. клик
    before = len(S["clicks"])
    r = post(f"/api/click?x={cx}&y={cy}")
    print(f"\nклик: ok={r.get('ok')} direct={r.get('direct')}")
    print(f"  окно-цель: {(r.get('target') or {}).get('title','')[:40]!r}")
    time.sleep(0.4)

    cur2 = wt.POINT(); u.GetCursorPos(ctypes.byref(cur2))
    after = len(S["clicks"])
    got = after > before

    print(f"\nсобытия в кнопке: {S['clicks']}")
    print(f"курсор после: {cur2.x},{cur2.y} "
          f"({'НЕ сдвинут' if (cur2.x,cur2.y)==(cur.x,cur.y) else 'сдвинут'})")

    print("\n" + "="*58)
    print("ВЕРДИКТ:", "клик дошёл в нужное окно сквозь помеху"
          if got else "КЛИК НЕ ДОШЁЛ")
    print("="*58)

    u.PostMessageW(wt.HWND(obs), wt.UINT(WM_CLOSE), 0, 0)
    u.PostMessageW(wt.HWND(main_w), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
