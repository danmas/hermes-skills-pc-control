"""Сквозной тест: текст через HTTP API -> реальный Win32 Edit control."""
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

# адрес тестового сервера — из config.json рядом со скриптами
_CFG = {}
_cp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "scripts", "config.json")
if not os.path.exists(_cp):
    _cp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
if os.path.exists(_cp):
    try:
        _CFG = json.load(open(_cp, encoding="utf-8")) or {}
    except Exception:
        _CFG = {}
B = "http://127.0.0.1:%s/s/%s" % (_CFG.get("port", 8898),
                                  _CFG.get("route", "CHANGE_ME"))

TEXTS = [
    ("латиница",     "Hello World 123"),
    ("кириллица",    "Привет, мир! Ёж и ёлка"),
    ("спецсимволы",  "!@#$%^&*()_+-=[]{}|;:',.<>/?`~"),
    ("дроби/знаки",  "½ ¼ ¾ × ÷ ° § ± №"),
    ("смесь",        "Заказ №42: 3×5 = 15, 50% скидка"),
    ("эмодзи",       "тест 🎯✅🔥"),
]

WM_DESTROY, WM_CLOSE, WM_SETFONT = 0x0002, 0x0010, 0x0030
WM_GETTEXT, WM_GETTEXTLENGTH, WM_SETTEXT = 0x000D, 0x000E, 0x000C
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD, WS_VISIBLE, WS_BORDER, WS_VSCROLL = 0x40000000, 0x10000000, 0x00800000, 0x00200000
ES_MULTILINE, ES_AUTOVSCROLL = 0x0004, 0x0040

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW.restype = ctypes.c_ssize_t
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t

S = {"ready": threading.Event()}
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
    """WM_SETTEXT: LPARAM = указатель на wide-строку.

    КРИТИЧНО: нельзя брать адрес у временного c_wchar_p(s) —
    объект уничтожается сразу после .value, и в контрол уезжает мусор
    из освобождённой памяти (симптом: после очистки появлялись 3 битых
    символа, из-за чего len() врал на +3). Нужен ЖИВОЙ буфер.
    """
    _buf = ctypes.create_unicode_buffer(s)          # держим до SendMessage
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_SETTEXT),
                   ctypes.c_size_t(0),
                   ctypes.c_ssize_t(ctypes.addressof(_buf)))


def worker():
    hinst = k32.GetModuleHandleW(None)
    cls = "TypeApiTest"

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

    hwnd = u.CreateWindowExW(0, cls, "TYPE API TEST", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                             300, 250, 720, 330, None, None, hinst, None)
    edit = u.CreateWindowExW(0, "Edit", "",
                             WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                             | ES_AUTOVSCROLL | WS_VSCROLL,
                             12, 12, 690, 260, hwnd, 1001, hinst, None)
    f = gdi.CreateFontW(-20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
    _live.append(f)
    u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(f),
                   ctypes.c_ssize_t(1))

    S["hwnd"], S["edit"] = hwnd, edit
    u.ShowWindow(wt.HWND(hwnd), 5); u.UpdateWindow(wt.HWND(hwnd))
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


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окно не создано"); return
    hwnd, edit = S["hwnd"], S["edit"]
    print(f"окно={hwnd} edit={edit}\n")
    time.sleep(0.7)

    ok_count = 0
    for name, text in TEXTS:
        set_edit(edit, "")
        time.sleep(0.10)
        focus(hwnd, edit)
        time.sleep(0.15)

        req = urllib.request.Request(
            B + "/api/type",
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read())
        dt = round((time.time() - t0) * 1000)
        time.sleep(0.35)

        got = read_edit(edit).replace("\r\n", "\n")
        match = got.startswith(text)
        ok_count += match
        print(f"{'OK ' if match else '!! '} {name:13} API={res.get('chars')} симв, "
              f"сервер={res.get('ms')}мс, круг={dt}мс")
        if not match:
            print(f"      ожидалось: {text!r}")
            print(f"      получено : {got[:len(text)+20]!r}")
            for i, (a, b) in enumerate(zip(text, got)):
                if a != b:
                    print(f"      расхождение #{i}: {a!r} -> {b!r}")
                    break

    print("\n" + "=" * 60)
    print(f"ИТОГ: {ok_count} из {len(TEXTS)} введены ТОЧНО через HTTP API")
    print("=" * 60)

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
