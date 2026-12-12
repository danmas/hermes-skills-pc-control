"""Тест: ввод уходит в ВЫБРАННОЕ окно, даже если фокус в другом.

Создаём два Win32 Edit-окна: A (цель) и B (отвлекающее).
Фокус ставим в B, выбираем целью A через API, вводим текст.
Проверяем, что текст попал в A, а не в B.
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
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_SETTEXT), ctypes.c_size_t(0),
                   ctypes.c_ssize_t(ctypes.addressof(_b)))


S = {"ready": threading.Event(), "a": None, "b": None}


def worker():
    hinst = k32.GetModuleHandleW(None)
    cls = "TgtTest"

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

    def make(title, x, y):
        hwnd = u.CreateWindowExW(0, cls, title, WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                 x, y, 700, 240, None, None, hinst, None)
        edit = u.CreateWindowExW(0, "Edit", "",
                                 WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                                 | ES_AUTOVSCROLL | WS_VSCROLL,
                                 10, 10, 670, 170, hwnd, 1001, hinst, None)
        f = gdi.CreateFontW(-18, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
        _live.append(f)
        u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(f),
                       ctypes.c_ssize_t(1))
        return hwnd, edit

    a_hwnd, a_edit = make("TARGET WINDOW", 260, 220)
    b_hwnd, b_edit = make("DISTRACTOR WINDOW", 260, 520)

    S.update({"a": (a_hwnd, a_edit), "b": (b_hwnd, b_edit)})
    u.ShowWindow(wt.HWND(a_hwnd), 5)
    u.ShowWindow(wt.HWND(b_hwnd), 5)
    S["ready"].set()

    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def focus(hwnd, edit):
    fg = u.GetForegroundWindow()
    cur = k32.GetCurrentThreadId()
    ftid = u.GetWindowThreadProcessId(wt.HWND(fg), None)
    if ftid and ftid != cur:
        u.AttachThreadInput(wt.DWORD(ftid), wt.DWORD(cur), True)
    u.BringWindowToTop(wt.HWND(hwnd))
    u.SetForegroundWindow(wt.HWND(hwnd))
    u.SetFocus(wt.HWND(edit))
    if ftid and ftid != cur:
        u.AttachThreadInput(wt.DWORD(ftid), wt.DWORD(cur), False)


def post(path, body=None, t=90):
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(B_API + path, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.loads(r.read())


def get(path, t=60):
    with urllib.request.urlopen(B_API + path, timeout=t) as r:
        return json.loads(r.read())


TEXT = "Привет из API ½ × №7"


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окна не созданы"); return
    time.sleep(1.0)

    a_hwnd, a_edit = S["a"]
    b_hwnd, b_edit = S["b"]
    print(f"цель A: hwnd={a_hwnd} edit={a_edit}")
    print(f"отвлекающее B: hwnd={b_hwnd} edit={b_edit}\n")

    # 1. фокус ставим в B (как будто пользователь смотрит в другое окно)
    focus(b_hwnd, b_edit)
    time.sleep(0.5)
    print("фокус переведён в B (отвлекающее)")

    # 2. выбираем целью A через API
    r = post(f"/api/target?hwnd={a_hwnd}")
    print("выбор цели A:", r.get("ok"), "raised:", r.get("raised"))

    # 3. вводим текст
    r = post("/api/type", {"text": TEXT})
    print("ввод:", r)
    time.sleep(0.5)

    got_a = read_edit(a_edit).replace("\r\n", "\n")
    got_b = read_edit(b_edit).replace("\r\n", "\n")
    print(f"\nв A (цель)      : {got_a!r}")
    print(f"в B (отвлекающее): {got_b!r}")

    ok = (got_a == TEXT) and (got_b == "")
    print("\n" + "=" * 56)
    if ok:
        print("ВЕРДИКТ: ввод ушёл в выбранное окно, мимо чужого")
    else:
        print("ВЕРДИКТ: ПРОБЛЕМА")
        if got_a != TEXT:
            print(f"  A ожидалось {TEXT!r}")
        if got_b:
            print(f"  B получило {got_b!r} — ввод утёк не туда!")
    print("=" * 56)

    # 4. проверка: без выбора цели ввод должен отказать (409)
    post("/api/target?hwnd=0")
    try:
        r = post("/api/type", {"text": "не должно пройти"})
        print("\nбез цели: ответ", r)
        bad = read_edit(a_edit)
        print("  содержимое не изменилось:", bad == got_a)
    except urllib.error.HTTPError as e:
        print(f"\nбез цели: HTTP {e.code} — ожидаемо (409)")

    set_edit(a_edit, ""); set_edit(b_edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(a_hwnd), wt.UINT(WM_CLOSE), 0, 0)
    u.PostMessageW(wt.HWND(b_hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
