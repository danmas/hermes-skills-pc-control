"""Тест естественной цепочки: КЛИК в поле -> ВВОД текста туда же.
Никакого ручного выбора окна.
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
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD, WS_VISIBLE, WS_BORDER, WS_VSCROLL = 0x40000000, 0x10000000, 0x00800000, 0x00200000
ES_MULTILINE, ES_AUTOVSCROLL = 0x0004, 0x0040

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
_live = []
S = {"ready": threading.Event()}


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def read_edit(h):
    n = u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXTLENGTH), 0, 0)
    if n <= 0:
        return ""
    CAP = max(n + 2, 1024)
    b = ctypes.create_unicode_buffer(CAP)
    ctypes.memset(ctypes.addressof(b), 0, CAP * ctypes.sizeof(ctypes.c_wchar))
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXT), ctypes.c_size_t(CAP),
                   ctypes.c_ssize_t(ctypes.addressof(b)))
    raw = ctypes.wstring_at(ctypes.addressof(b), CAP)
    e = raw.find("\x00")
    return raw if e < 0 else raw[:e]


def set_edit(h, s):
    _b = ctypes.create_unicode_buffer(s)
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_SETTEXT), 0, ctypes.c_ssize_t(ctypes.addressof(_b)))


def worker():
    hinst = k32.GetModuleHandleW(None)
    cls = "ChainTest"

    def wp(h, msg, w, l):
        if msg == WM_CLOSE:
            u.DestroyWindow(wt.HWND(h)); return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0); return 0
        return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), w, l)

    proc = WNDPROC(wp); _live.append(proc)
    wc = WNDCLASS()
    wc.lpfnWndProc = proc; wc.hInstance = hinst; wc.lpszClassName = cls
    wc.hCursor = u.LoadCursorW(None, 32512)
    wc.hbrBackground = gdi.CreateSolidBrush(0x00202020)
    u.RegisterClassW(ctypes.byref(wc))

    WS_EX_TOPMOST = 0x00000008
    # TOPMOST: иначе клик по координате попадёт в окно, которое физически
    # перекрывает наше (в реальной работе пользователь сам видит, куда тапает)
    hwnd = u.CreateWindowExW(WS_EX_TOPMOST, cls, "CHAIN TEST APP",
                             WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                             260, 200, 720, 320, None, None, hinst, None)
    edit = u.CreateWindowExW(0, "Edit", "",
                             WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                             | ES_AUTOVSCROLL | WS_VSCROLL,
                             14, 14, 690, 240, hwnd, 1001, hinst, None)
    f = gdi.CreateFontW(-19, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
    _live.append(f)
    u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(f), ctypes.c_ssize_t(1))

    S["hwnd"], S["edit"] = hwnd, edit
    u.ShowWindow(wt.HWND(hwnd), 5)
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


TEXT = "Печатаю после клика ½ × №9"


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окно не создано"); return
    hwnd, edit = S["hwnd"], S["edit"]
    time.sleep(1.2)

    # сбросить цель и увести фокус на другое окно
    post("/api/target?hwnd=0")
    # фокус уводим на произвольное чужое окно, чтобы доказать:
    # клик сам переключит активность на наше окно
    other = None
    for w in get("/api/windows")["windows"]:
        if w["hwnd"] != hwnd:
            other = w
            break
    if other:
        u.SetForegroundWindow(wt.HWND(other["hwnd"]))
        time.sleep(0.4)
        print(f"фокус уведён на чужое окно: {other['title'][:40]!r}")

    # координаты центра поля ввода
    rc = ctypes.wintypes.RECT()
    u.GetWindowRect(wt.HWND(edit), ctypes.byref(rc))
    cx, cy = (rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2
    print(f"поле ввода: центр {cx},{cy}")

    # 1. КЛИК по полю (без выбора цели)
    r = post(f"/api/click?x={cx}&y={cy}")
    print(f"\nклик: ok={r.get('ok')}")
    tgt = r.get("target") or {}
    print(f"  автоматическая цель: {tgt.get('title','')[:45]!r}")

    # 2. ВВОД текста (без выбора цели — она уже от клика)
    time.sleep(0.3)
    r2 = post("/api/type", {"text": TEXT})
    print(f"\nввод: {r2}")
    time.sleep(0.4)

    got = read_edit(edit).replace("\r\n", "\n")
    print(f"\nв поле: {got!r}")

    ok = (got == TEXT) and (tgt.get("hwnd") == hwnd)
    print("\n" + "=" * 58)
    if ok:
        print("ВЕРДИКТ: клик сам выбрал окно, текст ушёл туда")
    else:
        print("ВЕРДИКТ: ПРОБЛЕМА")
        if tgt.get("hwnd") != hwnd:
            print(f"  цель не то окно: {tgt}")
        if got != TEXT:
            print(f"  ожидалось: {TEXT!r}")
    print("=" * 58)

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
