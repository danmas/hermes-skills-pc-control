"""Ядро удалённого управления экраном: захват + маппинг координат + UIA.

КРИТИЧНО: DPI-awareness выставляется при импорте, ДО любых оконных вызовов.
Без этого координаты метрик, скриншота и SetCursorPos разойдутся (125% = промах 25%).

Запуск:  python core.py info          — мониторы, DPI, виртуальные границы
         python core.py shot          — скриншот в shot.jpg
         python core.py probe X Y     — что под точкой (физические пиксели)
"""
import ctypes
import ctypes.wintypes as wt
import io
import json
import sys
import time

HERE = __import__("os").path.dirname(__import__("os").path.abspath(__file__))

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
        out = os.path.join(HERE, "shot.jpg")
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
