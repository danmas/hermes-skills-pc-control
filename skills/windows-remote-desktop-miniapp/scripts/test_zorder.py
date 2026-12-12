"""Тест: клик попадает в окно, которое было на скриншоте, даже если
сверху потом всплыло другое (имитация Telegram, который активируется).

Сценарий:
1. Наше окно A с полем — внизу.
2. Делаем скриншот (в этот момент A видно).
3. Сверху поднимаем окно-«помеху» B (как Telegram).
4. Кликаем по координате в A — должен сработать подъём A из снимка.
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
S = {"ready": threading.Event(), "hits": []}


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
    cls = "ZCovTest"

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

    # окно-цель
    a = u.CreateWindowExW(0, cls, "ZCov TARGET", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                          300, 250, 640, 300, None, None, hinst, None)
    edit = u.CreateWindowExW(0, "Edit", "",
                             WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                             | ES_AUTOVSCROLL | WS_VSCROLL,
                             12, 12, 610, 220, a, 1001, hinst, None)
    f = gdi.CreateFontW(-19, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
    _live.append(f)
    u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(f), ctypes.c_ssize_t(1))

    # окно-помеха (как Telegram), чуть смещённое, перекрывает часть A
    b = u.CreateWindowExW(0, cls, "ZCov OBSTRUCTION", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                          400, 330, 500, 220, None, None, hinst, None)

    S.update({"a": a, "edit": edit, "b": b})
    u.ShowWindow(wt.HWND(a), 5)
    u.ShowWindow(wt.HWND(b), 5)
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


TEXT = "клик сквозь помеху ½"


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окна не созданы"); return
    a, edit, b = S["a"], S["edit"], S["b"]
    time.sleep(1.2)

    # точка внутри поля A, но она же будет перекрыта окном B
    rc = ctypes.wintypes.RECT()
    u.GetWindowRect(wt.HWND(edit), ctypes.byref(rc))
    cx, cy = (rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2
    print(f"точка клика: {cx},{cy}")

    # 1. A наверху, делаем скриншот -> сервер запомнит Z-порядок
    u.SetForegroundWindow(wt.HWND(a))
    time.sleep(0.5)
    d = get("/api/shot?mon=0")
    print(f"скриншот снят, k={d['k']:.2f}")

    # 2. Поднимаем помеху B поверх A (как Telegram после сообщения)
    u.SetForegroundWindow(wt.HWND(b))
    u.BringWindowToTop(wt.HWND(b))
    time.sleep(0.6)

    h_at = u.WindowFromPoint(ctypes.wintypes.POINT(cx, cy))
    tb = ctypes.create_unicode_buffer(200)
    if h_at:
        u.GetWindowTextW(h_at, tb, 200)
    print(f"сверху сейчас: {tb.value[:40]!r}  <- помеха перекрыла точку")

    # 3. Клик по точке — сервер должен поднять A из снимка
    r = post("/api/click?x=%d&y=%d" % (cx, cy))
    print(f"клик: ok={r.get('ok')} target={(r.get('target') or {}).get('title','')[:40]!r}")
    time.sleep(0.3)

    # 4. ввод текста
    r2 = post("/api/type", {"text": TEXT})
    print(f"ввод: {r2}")
    time.sleep(0.4)

    got = read_edit(edit).replace("\r\n", "\n")
    print(f"\nв поле A: {got!r}")

    ok = (got == TEXT)
    print("\n" + "=" * 56)
    print("ВЕРДИКТ:", "клик прошёл в нужное окно сквозь помеху" if ok else "ПРОБЛЕМА")
    if not ok:
        print(f"  ожидалось {TEXT!r}")
    print("=" * 56)

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(a), wt.UINT(WM_CLOSE), 0, 0)
    u.PostMessageW(wt.HWND(b), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
