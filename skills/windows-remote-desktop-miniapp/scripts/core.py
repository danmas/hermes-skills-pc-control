"""Ядро удалённого управления экраном: захват + маппинг координат + UIA.

КРИТИЧНО: DPI-awareness выставляется при импорте, ДО любых оконных вызовов.
Запуск:  python core.py probe X Y      — что находится в точке (x,y) физ.пикселей
         python core.py shot           — сделать скриншот
         python core.py info           — конфигурация мониторов
"""
import ctypes
import ctypes.wintypes as wt
import io
import json
import sys
import time

# --- DPI awareness ДО любых вызовов ---
DPI_MODE = "unknown"
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    DPI_MODE = "per-monitor-v2"
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        DPI_MODE = "per-monitor"
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()
        DPI_MODE = "system"

u = ctypes.windll.user32
shcore = ctypes.windll.shcore

# --- структуры ---
class RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                ("r", ctypes.c_long), ("b", ctypes.c_long)]

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wt.HANDLE, wt.HDC,
                                     ctypes.POINTER(RECT), ctypes.c_double)

# EnumWindows: BOOL CALLBACK(HWND, LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, ctypes.c_ssize_t)


def monitors():
    """Список мониторов в физических пикселях с их DPI."""
    out = []

    def _cb(hmon, hdc, lprc, data):
        r = lprc.contents
        dx, dy = wt.UINT(), wt.UINT()
        try:
            shcore.GetDpiForMonitor(wt.HANDLE(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
            dpi = int(dx.value) or 96
        except Exception:
            dpi = 96
        out.append({
            "x": int(r.l), "y": int(r.t),
            "w": int(r.r - r.l), "h": int(r.b - r.t),
            "dpi": dpi, "scale": round(dpi / 96.0, 3),
        })
        return 1

    u.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    return sorted(out, key=lambda m: m["x"])


def virtual_bounds():
    return {
        "x": u.GetSystemMetrics(76), "y": u.GetSystemMetrics(77),
        "w": u.GetSystemMetrics(78), "h": u.GetSystemMetrics(79),
    }


def grab(fmt="JPEG", quality=72, max_side=None, mon=None):
    """Скриншот всего десктопа ИЛИ одного монитора.

    mon: None/"all" — весь виртуальный десктоп; int — индекс монитора.

    Возвращает (bytes, meta). meta всегда содержит АБСОЛЮТНЫЕ физические
    координаты захваченной области — поэтому img_to_phys работает одинаково
    и для полного экрана, и для обрезанного монитора.
    """
    from PIL import Image, ImageGrab
    mons = monitors()
    im = ImageGrab.grab(all_screens=True)

    if mon is None or mon == "all" or mon == "":
        vb = virtual_bounds()
        region = {"x": vb["x"], "y": vb["y"], "w": im.size[0], "h": im.size[1]}
        crop = im
        target_desc = "all"
    else:
        idx = int(mon)
        if idx < 0 or idx >= len(mons):
            raise ValueError(f"нет монитора {idx} (всего {len(mons)})")
        m = mons[idx]
        # ImageGrab отдаёт картинку с началом в (virtual.x, virtual.y)
        vb = virtual_bounds()
        left = m["x"] - vb["x"]
        top = m["y"] - vb["y"]
        right = left + m["w"]
        bottom = top + m["h"]
        crop = im.crop((left, top, right, bottom))
        region = {"x": m["x"], "y": m["y"], "w": m["w"], "h": m["h"]}
        target_desc = idx

    # max_side применяем к ШИРИНЕ области; для одного монитора по умолчанию
    # отдаём полное разрешение (1:1), чтобы точность попадания была максимальной
    limit = max_side if max_side else max(region["w"], region["h"])
    im2 = crop
    if region["w"] > limit:
        im2 = crop.copy()
        ratio = limit / region["w"]
        im2 = im2.resize((int(region["w"] * ratio), int(region["h"] * ratio)),
                         Image.LANCZOS)

    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        im2.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
    else:
        im2.save(buf, "PNG", optimize=True)

    meta = {
        "phys": region,
        "img": {"w": im2.size[0], "h": im2.size[1]},
        "k": im2.size[0] / region["w"],
        "monitors": mons,
        "mon": target_desc,
        "dpi_mode": DPI_MODE,
        "bytes": len(buf.getvalue()),
    }
    return buf.getvalue(), meta


def img_to_phys(ix, iy, meta):
    """Пиксель картинки -> физический пиксель экрана."""
    k = meta["k"]
    return (round(meta["phys"]["x"] + ix / k),
            round(meta["phys"]["y"] + iy / k))


def phys_to_img(px, py, meta):
    """Физический пиксель -> пиксель картинки."""
    k = meta["k"]
    return (round((px - meta["phys"]["x"]) * k),
            round((py - meta["phys"]["y"]) * k))


def monitor_at(px, py):
    """Какой монитор содержит физическую точку."""
    for m in monitors():
        if m["x"] <= px < m["x"] + m["w"] and m["y"] <= py < m["y"] + m["h"]:
            return m
    return None


# ---------------------------------------------------------------- UIA
_uia = None


def _uia_mod():
    global _uia
    if _uia is None:
        import uiautomation as auto
        auto.SetGlobalSearchTimeout(1.0)
        _uia = auto
    return _uia


def node_without_name(root_el, chain):
    """Элемент без имени, но с осмысленным типом — стоит попробовать паттерны."""
    if not chain:
        return False
    t = chain[0]["type"]
    if chain[0]["name"]:
        return False
    return t in ("Button", "MenuItem", "Hyperlink", "TabItem", "CheckBox",
                 "RadioButton", "ListItem", "TreeItem", "SplitButton", "Text")


def legacy_value_text(el):
    """Текст элемента через ValuePattern / LegacyIAccessible."""
    try:
        vp = el.GetValuePattern()
        if vp:
            v = vp.Value
            if v:
                return v.strip()
    except Exception:
        pass
    try:
        legacy = el.GetLegacyIAccessiblePattern()
        if legacy:
            v = legacy.Value or legacy.Name or legacy.Description
            if v:
                return v.strip()
    except Exception:
        pass
    try:
        tp = el.GetTextPattern()
        if tp:
            rng = tp.DocumentRange
            v = rng.GetText(-1)
            if v:
                return v.strip()[:60]
    except Exception:
        pass
    return None


def element_at(px, py):
    """Кликабельный элемент под физической точкой.

    Возвращает словарь или None. Ищет снизу вверх по дереву, выбирая
    САМЫЙ ГЛУБОКИЙ кликабельный элемент (кнопка, а не контейнер вокруг).
    """
    auto = _uia_mod()
    try:
        el = auto.ControlFromPoint(px, py)
    except Exception as e:
        return {"error": str(e)}
    if el is None:
        return None

    chain = []
    node = el
    for _ in range(8):
        if node is None:
            break
        try:
            ct = node.ControlTypeName
            name = (node.Name or "").strip()
            rect = node.BoundingRectangle
            chain.append({
                "type": ct.replace("Control", ""),
                "name": name[:80],
                "rect": [rect.left, rect.top, rect.right, rect.bottom],
            })
        except Exception:
            break
        try:
            node = node.GetParentControl()
        except Exception:
            break

    # если имя пустое, попробовать вытащить текст из паттернов элемента
    if node_without_name(el, chain):
        try:
            txt = legacy_value_text(el)
            if txt and chain:
                chain[0]["name"] = txt
        except Exception:
            pass

    best = None
    for item in chain:
        if item["type"] in ("Button", "MenuItem", "Hyperlink", "TabItem",
                            "CheckBox", "RadioButton", "ListItem", "TreeItem",
                            "SplitButton", "Edit", "ComboBox"):
            best = item
            break
    if best is None and chain:
        best = chain[0]

    result = {
        "hit": best,
        "deep": chain[0] if chain else None,
        "chain": chain[:5],
        "center": None,
        "click_at": None,
        "precision": None,
    }
    if best and best["rect"] and best["rect"][2] > best["rect"][0]:
        l, t, r, b = best["rect"]
        w, h = r - l, b - t
        cx, cy = (l + r) // 2, (t + b) // 2
        result["center"] = [cx, cy]

        # ВАЖНО: центр элемента — правильная цель только для КОМПАКТНЫХ
        # элементов. У большого контейнера (Pane на весь экран) центр может
        # оказаться совсем в другом месте, чем тап. Тогда кликаем в точку тапа,
        # зажатую внутрь прямоугольника.
        SMALL = 160
        if w <= SMALL and h <= SMALL:
            result["click_at"] = [cx, cy]
            result["precision"] = "элемент"      # попали точно в кнопку
        else:
            tx = min(max(px, l + 2), r - 2)
            ty = min(max(py, t + 2), b - 2)
            result["click_at"] = [tx, ty]
            result["precision"] = "точка тапа"   # крупный контейнер — по тапу
        result["size"] = [w, h]
    return result


# ---------------------------------------------------------------- windows
SKIP_CLASSES = {
    "Progman", "Shell_TrayWnd", "WorkerW", "Windows.UI.Core.CoreWindow",
    "ApplicationFrameWindow", "IME", "MSCTFIME UI", "TaskListThumbnailWnd",
}


def safe_title(s):
    """Заголовок окна -> строка, безопасная для JSON/UTF-8.

    В заголовках встречаются непарные суррогаты (обрезка эмодзи) и
    управляющие символы вроде \u200e (LRM). json.dumps такие строки
    пропускает, но .encode('utf-8') падает с «surrogates not allowed».
    Поэтому чистим на входе: суррогаты выкидываем, управляющие — тоже.
    """
    if not s:
        return ""
    out = []
    for ch in s:
        cp = ord(ch)
        if 0xD800 <= cp <= 0xDFFF:      # суррогат — выкинуть
            continue
        if cp < 0x20 or cp == 0x7F:      # управляющие
            continue
        if cp in (0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E):
            continue                     # bidi-маркеры
        out.append(ch)
    return "".join(out).strip()


def windows(min_size=160):
    """Видимые окна верхнего уровня с заголовком — для выбора цели ввода.

    Возвращает список {hwnd, title, cls, pid, rect} в физических пикселях.
    Отфильтровано: без заголовка, слишком мелкие, служебные окна оболочки.
    """
    out = []
    my_pid = ctypes.windll.kernel32.GetCurrentProcessId()

    def _cb(hwnd, lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        tl = u.GetWindowTextLengthW(hwnd)
        if tl <= 0:
            return True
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
        out.append({
            "hwnd": int(hwnd), "title": safe_title(title.value),
            "cls": cls.value, "pid": int(pid.value),
            "rect": [int(r.l), int(r.t), int(r.r), int(r.b)],
            "w": int(w), "h": int(h),
        })
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)
    # крупные окна — первыми
    out.sort(key=lambda x: -(x["w"] * x["h"]))
    return out


def window_rect(hwnd):
    r = RECT()
    if not u.GetWindowRect(wt.HWND(int(hwnd)), ctypes.byref(r)):
        return None
    return {"x": int(r.l), "y": int(r.t),
            "w": int(r.r - r.l), "h": int(r.b - r.t)}


def z_snapshot():
    """Список видимых окон в Z-порядке (сверху вниз) с их прямоугольниками.

    Снимается ОДНОВРЕМЕННО со скриншотом. По нему потом можно понять,
    какое окно пользователь ВИДЕЛ в этой точке, и поднять именно его
    перед кликом — иначе клик попадёт в то, что случайно всплыло сверху
    (например, в Telegram, который активируется на каждое сообщение).
    """
    out = []
    my_pid = ctypes.windll.kernel32.GetCurrentProcessId()

    def _cb(hwnd, lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return True
        if u.GetWindowTextLengthW(hwnd) <= 0:
            return True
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
        if r.r - r.l < 80 or r.b - r.t < 80:
            return True
        n = u.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 2)
        u.GetWindowTextW(hwnd, b, n + 2)
        out.append({
            "hwnd": int(hwnd), "title": safe_title(b.value), "cls": cls.value,
            "pid": int(pid.value),
            "rect": [int(r.l), int(r.t), int(r.r), int(r.b)],
        })
        return True

    u.EnumWindows(WNDENUMPROC(_cb), 0)   # порядок = Z-порядок, сверху вниз
    return out


def window_at_in_snapshot(px, py, snap):
    """Верхнее окно из снимка Z-порядка, покрывающее точку."""
    for w in snap or []:
        l, t, r, b = w["rect"]
        if l <= px < r and t <= py < b:
            return w
    return None


def child_at_screen(hwnd, px, py):
    """Самый глубокий дочерний элемент окна под экранной точкой.

    Работает только внутри указанного hwnd — Z-порядок других окон
    не влияет. Именно это нужно: кликнуть в ТО окно, что было на
    скриншоте, даже если оно сейчас перекрыто.
    """
    h = int(hwnd)
    for _ in range(32):
        # точка в клиентских координатах текущего окна
        pt = POINT(int(px), int(py))
        if not u.ScreenToClient(wt.HWND(h), ctypes.byref(pt)):
            break
        child = u.RealChildWindowFromPoint(wt.HWND(h), pt)
        if not child or int(child) == h:
            break
        h = int(child)
    return h


def click_direct(px, py, top_hwnd=None):
    """Клик ПОСЫЛКОЙ СООБЩЕНИЯ в конкретное окно — без курсора и фокуса.

    Преимущества:
      • попадает в нужное окно, даже если сверху Telegram/другое окно;
      • не двигает курсор и не ворует фокус у пользователя;
      • мгновенно (нет гонки за передний план).

    Минус: редкие приложения (некоторые игры/DirectInput) такие клики
    игнорируют — для них есть fallback на SendInput.
    """
    top = int(top_hwnd) if top_hwnd else 0
    if not top:
        w = root_window_at(px, py)
        if not w:
            return False, "нет окна под точкой"
        top = w["hwnd"]

    target = child_at_screen(top, px, py)

    pt = POINT(int(px), int(py))
    if not u.ScreenToClient(wt.HWND(target), ctypes.byref(pt)):
        return False, "ScreenToClient failed"

    lparam = (pt.y << 16) | (pt.x & 0xFFFF)
    WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
    MK_LBUTTON = 0x0001

    # дочерним окнам сообщение должно прийти как «клиентское»
    u.PostMessageW(wt.HWND(target), WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    time.sleep(0.012)
    u.PostMessageW(wt.HWND(target), WM_LBUTTONUP, 0, lparam)
    time.sleep(0.02)
    return True, {"top": top, "target": target,
                  "client": [int(pt.x), int(pt.y)]}


def root_window_at(px, py):
    """Окно верхнего уровня под точкой экрана — «куда попал клик».

    Нужно, чтобы ввод текста шёл в то же окно, куда пользователь тапнул.
    """
    try:
        h = u.WindowFromPoint(POINT(int(px), int(py)))
        if not h:
            return None
        # подняться до корневого окна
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


def raise_window(hwnd, tries=4):
    """Поднять окно на передний план и забрать фокус.

    SetForegroundWindow блокируется Windows (foreground lock), если наш
    процесс сам не в фокусе — а сервер живёт в фоне. Рабочая последовательность:
    показать -> AttachThreadInput к потоку активного окна -> BringWindowToTop
    -> SetForegroundWindow -> при неудаче ALT-финт через keybd_event.
    Возвращает True, если окно РЕАЛЬНО стало активным.
    """
    hwnd = wt.HWND(int(hwnd))
    if not u.IsWindow(hwnd):
        return False
    if u.GetForegroundWindow() == hwnd:
        return True

    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)                # SW_RESTORE
    else:
        u.ShowWindow(hwnd, 5)                # SW_SHOW

    VK_MENU, VK_F6 = 0x12, 0x75

    for attempt in range(tries):
        fg = u.GetForegroundWindow()
        cur = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_tid = u.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        try:
            if fg_tid and fg_tid != cur:
                attached = bool(u.AttachThreadInput(wt.DWORD(fg_tid),
                                                    wt.DWORD(cur), True))
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            u.SetFocus(hwnd)
            if u.GetForegroundWindow() == hwnd:
                return True
            # Финт: нажатие Alt снимает foreground-lock на короткое время.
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


def clamp_to_monitor(px, py):
    """Точка внутри какого-то монитора? Если нет — вернуть None."""
    return monitor_at(px, py)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "info"
    if cmd == "info":
        print(json.dumps({"dpi_mode": DPI_MODE, "monitors": monitors(),
                          "virtual": virtual_bounds()}, indent=2, ensure_ascii=False))
    elif cmd == "shot":
        data, meta = grab(max_side=1080)
        out = r"C:\Users\Admin\AppData\Local\hermes\remoteapp\shot.jpg"
        open(out, "wb").write(data)
        print(json.dumps({"file": out, "size": len(data), **meta}, indent=2, ensure_ascii=False))
    elif cmd == "probe":
        px, py = int(sys.argv[2]), int(sys.argv[3])
        mon = monitor_at(px, py)
        el = element_at(px, py) if mon else {"error": "вне мониторов"}
        print(json.dumps({"point": [px, py], "monitor": mon, "element": el},
                         indent=2, ensure_ascii=False))
    else:
        print("usage: core.py [info|shot|probe X Y]")


if __name__ == "__main__":
    main()
