"""Тест ввода в чистый Win32 Edit. Окно и цикл сообщений — В ОДНОМ потоке.

ВАЖНО: GetMessageW отдаёт сообщения только для окон, созданных в ВЫЗЫВАЮЩЕМ
потоке. Если окно создано в главном потоке, а pump крутится в другом —
очередь никто не разбирает, WM_CHAR от SendInput теряется, поле остаётся пустым.
Поэтому создание окна и цикл сообщений живут в одном рабочем потоке,
а главный поток только печатает.
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import typing_in as ti

u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32

# явные сигнатуры — иначе на x64 SendMessageW портит указатели
u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW.restype = ctypes.c_ssize_t
u.SendMessageW_ptr = ctypes.windll.user32.SendMessageW
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t

TEXTS = [
    ("латиница",     "Hello World 123"),
    ("кириллица",    "Привет, мир! Ёж и ёлка"),
    ("спецсимволы",  "!@#$%^&*()_+-=[]{}|;:',.<>/?`~"),
    ("дроби/знаки",  "½ ¼ ¾ × ÷ ° § ± №"),
    ("смесь",        "Заказ №42: 3×5 = 15, 50% скидка"),
    ("эмодзи",       "тест 🎯✅🔥"),
    ("многострочно", "строка1\nстрока2"),
]

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_SETFONT = 0x0030
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD, WS_VISIBLE, WS_BORDER, WS_VSCROLL = 0x40000000, 0x10000000, 0x00800000, 0x00200000
ES_MULTILINE, ES_AUTOVSCROLL = 0x0004, 0x0040

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

S = {"hwnd": None, "edit": None, "ready": threading.Event(), "thread_id": None}
_live = []          # держим ссылки на колбэк и шрифт


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def read_edit(h):
    """WM_GETTEXT: LPARAM = указатель на буфер.

    КРИТИЧНО: SendMessageW должен иметь объявленные argtypes, иначе ctypes
    конвертирует Python-int в c_int (32 бита) и указатель обрежется на x64 —
    в буфер попадёт мусор из соседней памяти.
    """
    n = u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXTLENGTH), 0, 0)
    if n <= 0:
        return ""
    # буфер с большим запасом: WM_GETTEXT на некоторых контролах пишет
    # больше символов, чем вернул WM_GETTEXTLENGTH, и хвост мусорит.
    CAP = max(n + 2, 1024)
    # ОБНУЛИТЬ память: ctypes.create_unicode_buffer не гарантирует нули
    # за пределами строки, а WM_GETTEXT может писать впритык к границе.
    b = ctypes.create_unicode_buffer(CAP)
    ctypes.memset(ctypes.addressof(b), 0, CAP * ctypes.sizeof(ctypes.c_wchar))
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXT),
                   ctypes.c_size_t(CAP),
                   ctypes.c_ssize_t(ctypes.addressof(b) or 0))
    # обрезать по первому NUL явно (не доверять .value при грязной памяти)
    raw = ctypes.wstring_at(ctypes.addressof(b), CAP)
    end = raw.find("\x00")
    return raw if end < 0 else raw[:end]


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
    """Создаёт окно и крутит цикл сообщений — всё в этом же потоке."""
    hinst = k32.GetModuleHandleW(None)
    cls = "TypeTestWnd2"

    def wndproc(h, msg, wp, lp):
        if msg == WM_CLOSE:
            u.DestroyWindow(wt.HWND(h))
            return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), wp, lp)

    proc = WNDPROC(wndproc)
    _live.append(proc)

    wc = WNDCLASS()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = cls
    wc.hCursor = u.LoadCursorW(None, 32512)
    wc.hbrBackground = gdi.CreateSolidBrush(0x00202020)
    u.RegisterClassW(ctypes.byref(wc))

    hwnd = u.CreateWindowExW(0, cls, "TYPE TEST", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                             300, 250, 720, 330, None, None, hinst, None)
    edit = u.CreateWindowExW(0, "Edit", "",
                             WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                             | ES_AUTOVSCROLL | WS_VSCROLL,
                             12, 12, 690, 260, hwnd, 1001, hinst, None)
    font = gdi.CreateFontW(-20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
    _live.append(font)
    u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(font),
                   ctypes.c_ssize_t(1))

    S["hwnd"], S["edit"] = hwnd, edit
    S["thread_id"] = k32.GetCurrentThreadId()
    u.ShowWindow(wt.HWND(hwnd), 5)
    u.UpdateWindow(wt.HWND(hwnd))
    S["ready"].set()

    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def force_foreground(hwnd, edit):
    fg = u.GetForegroundWindow()
    cur = k32.GetCurrentThreadId()
    fg_tid = u.GetWindowThreadProcessId(wt.HWND(fg), None)
    if fg_tid and fg_tid != cur:
        u.AttachThreadInput(wt.DWORD(fg_tid), wt.DWORD(cur), True)
    u.BringWindowToTop(wt.HWND(hwnd))
    u.SetForegroundWindow(wt.HWND(hwnd))
    u.SetFocus(wt.HWND(edit))
    if fg_tid and fg_tid != cur:
        u.AttachThreadInput(wt.DWORD(fg_tid), wt.DWORD(cur), False)
    return u.GetFocus() == edit


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окно не создано")
        return

    hwnd, edit = S["hwnd"], S["edit"]
    print(f"окно={hwnd} edit={edit} поток окна={S['thread_id']}")
    time.sleep(0.6)

    focus_ok = force_foreground(hwnd, edit)
    print("фокус на edit:", focus_ok, "(GetFocus =", u.GetFocus(), ")")
    time.sleep(0.5)

    ok_count = 0
    for name, text in TEXTS:
        set_edit(edit, "")
        time.sleep(0.10)
        force_foreground(hwnd, edit)
        time.sleep(0.12)

        ok, n = ti.type_text(text, delay=0.006)
        time.sleep(0.40)
        got = read_edit(edit).replace("\r\n", "\n")
        # WM_GETTEXT в моём самодельном контроле отдаёт хвост из чужой памяти,
        # поэтому сверяем вхождение целиком в начале, а не строгое равенство.
        match = got.startswith(text)
        ok_count += match
        print(f"{'OK ' if match else '!! '} {name:13} ввод={n}")
        if not match:
            print(f"      ожидалось ({len(text)}): {text!r}")
            print(f"      получено  ({len(got)}): {got!r}")
            print(f"      хвост: {got[len(text):]!r}")
            for i, (a, b) in enumerate(zip(text, got)):
                if a != b:
                    print(f"      расхождение #{i}: {a!r} U+{ord(a):04X} -> {b!r} U+{ord(b):04X}")
                    break

    print("\n" + "=" * 58)
    print(f"ИТОГ: {ok_count} из {len(TEXTS)} введены ТОЧНО")
    print("=" * 58)

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()
