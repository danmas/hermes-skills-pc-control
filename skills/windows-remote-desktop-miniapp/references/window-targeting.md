# Маршрутизация ввода: цель, фокус, поднятие окна

Код, добавленный в `core.py` / `server.py` после того, как пользователь поймал
регрессию «клик перестал работать» и баг «текст уходит в Telegram».

## Правило №1: клик НЕ требует цели

`SetCursorPos` + `SendInput` бьют в координату экрана. Windows сам активирует
окно под курсором. Любая проверка `ensure_target()` перед кликом — регрессия.

```python
# ПРАВИЛЬНО: клик без предусловий
import input as inp
ok = inp.click(px, py, settle=0.05, hold=0.04)

# и попутно запоминаем, куда попали — это цель для последующего ввода
w = core.root_window_at(px, py)
if w:
    _target["hwnd"] = w["hwnd"]
    _target["title"] = w["title"]
```

## core.py: новые функции

### safe_title — защита JSON от суррогатов

Без неё `/api/windows` падает с HTTP 500 `'utf-8' codec can't encode
characters: surrogates not allowed`, потому что заголовки Telegram
содержат `\u200e` и обрезанные эмодзи.

```python
def safe_title(s):
    """Заголовок окна -> строка, безопасная для JSON/UTF-8."""
    if not s:
        return ""
    out = []
    for ch in s:
        cp = ord(ch)
        if 0xD800 <= cp <= 0xDFFF:      # непарный суррогат
            continue
        if cp < 0x20 or cp == 0x7F:     # управляющие
            continue
        if cp in (0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E):
            continue                     # bidi-маркеры
        out.append(ch)
    return "".join(out).strip()
```

### windows — список окон для ручного выбора

```python
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, ctypes.c_ssize_t)

SKIP_CLASSES = {
    "Progman", "Shell_TrayWnd", "WorkerW", "Windows.UI.Core.CoreWindow",
    "ApplicationFrameWindow", "IME", "MSCTFIME UI", "TaskListThumbnailWnd",
}

def windows(min_size=160):
    out = []
    my_pid = ctypes.windll.kernel32.GetCurrentProcessId()

    def _cb(hwnd, lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        tl = u.GetWindowTextLengthW(hwnd)
        if tl <= 0:
            return True                      # окна без заголовка не нужны
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(hwnd, cls, 128)
        if cls.value in SKIP_CLASSES:
            return True
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == my_pid:
            return True
        r = RECT()
        if not u.GetWindowRect(hwnd, ctypes.byref(r)):
            return True
        w, h = r.r - r.l, r.b - r.t
        if w < min_size or h < min_size:
            return True
        title = ctypes.create_unicode_buffer(tl + 2)
        u.GetWindowTextW(hwnd, title, tl + 2)
        out.append({"hwnd": int(hwnd), "title": safe_title(title.value),
                    "cls": cls.value, "pid": int(pid.value),
                    "rect": [int(r.l), int(r.t), int(r.r), int(r.b)],
                    "w": int(w), "h": int(h)})
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)
    out.sort(key=lambda x: -(x["w"] * x["h"]))
    return out
```

### root_window_at — окно под точкой

```python
def root_window_at(px, py):
    """Окно верхнего уровня под точкой экрана — «куда попал клик»."""
    try:
        h = u.WindowFromPoint(POINT(int(px), int(py)))
        if not h:
            return None
        for _ in range(24):
            parent = u.GetAncestor(h, 2)          # GA_ROOT
            if not parent or parent == h:
                break
            h = parent
        if not u.IsWindow(h):
            return None
        n = u.GetWindowTextLengthW(h)
        b = ctypes.create_unicode_buffer(n + 2)
        u.GetWindowTextW(h, b, n + 2)
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, cls, 128)
        return {"hwnd": int(h), "title": safe_title(b.value),
                "cls": cls.value, "pid": int(pid.value),
                "rect": window_rect(h)}
    except Exception:
        return None
```

### raise_window — обход foreground lock

```python
def raise_window(hwnd, tries=4):
    hwnd = wt.HWND(int(hwnd))
    if not u.IsWindow(hwnd):
        return False
    if u.GetForegroundWindow() == hwnd:
        return True
    u.ShowWindow(hwnd, 9 if u.IsIconic(hwnd) else 5)

    VK_MENU = 0x12
    for attempt in range(tries):
        fg = u.GetForegroundWindow()
        cur = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        try:
            if fg_tid and fg_tid != cur:
                attached = bool(u.AttachThreadInput(
                    wt.DWORD(fg_tid), wt.DWORD(cur), True))
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            u.SetFocus(hwnd)
            if u.GetForegroundWindow() == hwnd:
                return True
            # ALT-финт снимает foreground-lock на мгновение
            u.keybd_event(VK_MENU, 0, 0, 0)
            u.keybd_event(VK_MENU, 0, 2, 0)
            u.SetForegroundWindow(hwnd)
            time.sleep(0.08)
            if u.GetForegroundWindow() == hwnd:
                return True
        finally:
            if attached:
                u.AttachThreadInput(wt.DWORD(fg_tid), wt.DWORD(cur), False)
        time.sleep(0.10 * (attempt + 1))
    return u.GetForegroundWindow() == hwnd
```

## server.py: ensure_target — не трогать фокус зря

Главная тонкость. `SetForegroundWindow` на УЖЕ активном окне сбрасывает
фокус с поля ввода на само окно — текст проваливается.

```python
def ensure_target():
    hwnd = _target["hwnd"]
    if not hwnd:
        fg = u_foreground()
        return True, {"hwnd": 0, "note": "по текущему фокусу",
                      "foreground": (fg or {}).get("title", "")}

    fg = u_foreground() or {}
    if fg.get("hwnd") == hwnd:
        return True, {"hwnd": hwnd, "note": "уже активно"}   # ← НЕ поднимать

    if not core.raise_window(hwnd):
        return True, {"hwnd": hwnd, "note": "не поднялось, ввод в текущий фокус"}
    return True, {"hwnd": hwnd, "title": _target["title"]}
```

## Симптом → причина (диагностическая таблица)

| Симптом | Причина |
|---|---|
| Текст уходит в Telegram/бот вместо приложения | ввод идёт в окно с фокусом; цель не задана |
| `type: ok=True, chars=26`, а поле пустое | `raise_window` на уже активном окне сбросил фокус поля |
| `/api/windows` → 500 без тела | суррогаты в заголовке окна, нужен `safe_title` |
| `/api/windows` → 404 | эндпоинт вставлен в `do_POST` вместо `do_GET` |
| Клик «перестал работать» после добавления фичи | на клик навесили `ensure_target()` — регрессия |
| Тест: цель определилась как чужое окно | тестовое окно перекрыто, нужен `WS_EX_TOPMOST` |

## Замеры

- `raise_window` (успех с 1-й попытки): ~60 мс; с ALT-финтом: ~150 мс
- `windows()` — 10–12 окон: 15–40 мс
- ввод 26 символов с поднятием окна: 190–490 мс
