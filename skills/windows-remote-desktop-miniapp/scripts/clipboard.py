"""Буфер обмена Windows: текст, файлы, картинки — через ctypes.

Почему не PowerShell: `Set-Clipboard` — это внешний процесс, ~300 мс на вызов.
Здесь всё в процессе: чтение и запись текста ~0.5-1 мс, картинки ~7 мс.

⚠️ ГЛАВНАЯ ЛОВУШКА (потерял на ней время): kernel32.GlobalAlloc/GlobalLock
возвращают ХЕНДЛЫ и указатели. Без restype/argtypes ctypes считает их
32-битными int и обрезает старшие разряды. Тогда SetClipboardData молча
проваливается, при этом EmptyClipboard отрабатывает и sequence number
инкрементится — выглядит как «почти работает». Всегда задавать restype!

Форматы:
  CF_UNICODETEXT — текст (основной сценарий)
  CF_HDROP       — список файлов (только ПУТИ, содержимое не копируется)
  CF_DIB/CF_DIBV5 — картинка (сырой DIB, 1920x1080 ≈ 6 МБ)
"""
import ctypes
import ctypes.wintypes as wt
import io
import os
import struct

u = ctypes.windll.user32
k = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

CF_TEXT = 1
CF_BITMAP = 2
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
CF_DIBV5 = 17

GMEM_MOVEABLE = 0x0002

# --- сигнатуры: без них обрезаются хендлы на 64-бит ---
k.GlobalAlloc.restype = wt.HGLOBAL
k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
k.GlobalLock.restype = ctypes.c_void_p
k.GlobalLock.argtypes = [wt.HGLOBAL]
k.GlobalUnlock.restype = wt.BOOL
k.GlobalUnlock.argtypes = [wt.HGLOBAL]
k.GlobalFree.restype = wt.HGLOBAL
k.GlobalFree.argtypes = [wt.HGLOBAL]
k.GlobalSize.restype = ctypes.c_size_t
k.GlobalSize.argtypes = [wt.HGLOBAL]

u.OpenClipboard.restype = wt.BOOL
u.OpenClipboard.argtypes = [wt.HWND]
u.CloseClipboard.restype = wt.BOOL
u.EmptyClipboard.restype = wt.BOOL
u.GetClipboardData.restype = wt.HANDLE
u.GetClipboardData.argtypes = [wt.UINT]
u.SetClipboardData.restype = wt.HANDLE
u.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
u.IsClipboardFormatAvailable.restype = wt.BOOL
u.IsClipboardFormatAvailable.argtypes = [wt.UINT]
u.EnumClipboardFormats.restype = wt.UINT
u.EnumClipboardFormats.argtypes = [wt.UINT]
u.GetClipboardFormatNameW.restype = ctypes.c_int
u.GetClipboardFormatNameW.argtypes = [wt.UINT, wt.LPWSTR, ctypes.c_int]
u.GetClipboardSequenceNumber.restype = wt.DWORD
u.GetClipboardSequenceNumber.argtypes = []

shell32.DragQueryFileW.restype = wt.UINT
shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]


# --------------------------------------------------------------- открытие
def _open(retries=12, delay=0.01):
    """Открыть буфер с повторами.

    ⚠️ Буфер обмена — глобальный ресурс, его на миг захватывают другие
    программы (проводник, буферная утилита, антивирус). Одиночный
    OpenClipboard в такой момент возвращает 0, и операция тихо «падает».
    Всегда повторяем — иначе фича работает через раз.
    """
    import time as _t
    for _ in range(retries):
        if u.OpenClipboard(None):
            return True
        _t.sleep(delay)
    return False


# --------------------------------------------------------------- текст
def get_text():
    """Текст из буфера. None — если буфер пуст или там не текст."""
    if not _open():
        return None
    try:
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = k.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.c_wchar_p(p).value
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def _alloc_bytes(data):
    """Скопировать bytes в GMEM-блок. Возвращает хендл или None."""
    h = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        return None
    p = k.GlobalLock(h)
    if not p:
        k.GlobalFree(h)
        return None
    try:
        ctypes.memmove(p, data, len(data))
    finally:
        k.GlobalUnlock(h)
    return h


def set_text(text):
    """Положить текст. Заменяет всё содержимое буфера."""
    if not _open():
        return False
    try:
        u.EmptyClipboard()
        h = _alloc_bytes((text + "\0").encode("utf-16-le"))
        if not h:
            return False
        if not u.SetClipboardData(CF_UNICODETEXT, h):
            k.GlobalFree(h)
            return False
        return True   # хендл теперь принадлежит системе — Free НЕ вызывать
    finally:
        u.CloseClipboard()


# --------------------------------------------------------------- файлы
def get_files():
    """Список путей из CF_HDROP. Пустой список — если там не файлы.

    Содержимое файлов НЕ читается: копирование файла в Windows — это
    передача пути, сам файл остаётся на диске.
    """
    if not _open():
        return []
    try:
        h = u.GetClipboardData(CF_HDROP)
        if not h:
            return []
        n = shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
        out = []
        for i in range(n):
            ln = shell32.DragQueryFileW(h, i, None, 0)
            buf = ctypes.create_unicode_buffer(ln + 1)
            shell32.DragQueryFileW(h, i, buf, ln + 1)
            out.append(buf.value)
        return out
    finally:
        u.CloseClipboard()


def set_files(paths):
    """Положить список файлов как CF_HDROP (то же, что Ctrl+C в Проводнике)."""
    if not paths:
        return False
    blob = "\0".join(os.path.abspath(p) for p in paths) + "\0\0"
    data = blob.encode("utf-16-le")

    # DROPFILES: pFiles(4) pt(8) fNC(4) fWide(4) = 20 байт, затем пути
    head = struct.pack("<IiiII", 20, 0, 0, 0, 1)   # fWide=1 -> UTF-16

    if not _open():
        return False
    try:
        u.EmptyClipboard()
        h = _alloc_bytes(head + data)
        if not h:
            return False
        if not u.SetClipboardData(CF_HDROP, h):
            k.GlobalFree(h)
            return False
        return True
    finally:
        u.CloseClipboard()


# --------------------------------------------------------------- картинка
def get_dib():
    """Сырые байты DIB из буфера + метаданные. (None, None) — если не картинка."""
    if not _open():
        return None, None
    try:
        for cf in (CF_DIBV5, CF_DIB):
            h = u.GetClipboardData(cf)
            if not h:
                continue
            p = k.GlobalLock(h)
            if not p:
                continue
            try:
                sz = k.GlobalSize(h)
                raw = ctypes.string_at(p, sz)
            finally:
                k.GlobalUnlock(h)
            return raw, _dib_meta(raw, cf)
        return None, None
    finally:
        u.CloseClipboard()


def _dib_meta(raw, cf):
    """Разобрать BITMAPINFOHEADER: размеры и битность."""
    try:
        w = struct.unpack_from("<i", raw, 4)[0]
        h = struct.unpack_from("<i", raw, 8)[0]
        bpp = struct.unpack_from("<H", raw, 14)[0]
        comp = struct.unpack_from("<I", raw, 16)[0]
        return {"format": "CF_DIBV5" if cf == CF_DIBV5 else "CF_DIB",
                "bytes": len(raw), "w": abs(w), "h": abs(h),
                "bpp": bpp, "compression": comp}
    except Exception:
        return {"format": "CF_DIB", "bytes": len(raw)}


def dib_to_image(raw):
    """DIB -> PIL.Image. Оборачиваем в BMP: приклеиваем BITMAPFILEHEADER."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        bi_size = struct.unpack_from("<I", raw, 0)[0]
        bitcount = struct.unpack_from("<H", raw, 14)[0]
        compression = struct.unpack_from("<I", raw, 16)[0]
        clr_used = struct.unpack_from("<I", raw, 32)[0]

        if compression not in (0, 3):      # BI_RGB / BI_BITFIELDS
            return None

        palette = clr_used * 4 if bitcount <= 8 else 0
        offset = 14 + bi_size + palette
        header = struct.pack("<2sIHHI", b"BM", 14 + len(raw), 0, 0, offset)
        try:
            return Image.open(io.BytesIO(header + raw)).copy()
        except Exception:
            return None
    except Exception:
        return None


def set_image(image, quality=90):
    """PIL.Image или путь к файлу -> CF_DIB.

    В буфер кладём BMP-данные без файлового заголовка (это и есть DIB).
    """
    try:
        from PIL import Image
    except ImportError:
        return False

    if isinstance(image, str):
        image = Image.open(image)
    im = image.convert("RGB")

    buf = io.BytesIO()
    im.save(buf, format="BMP")
    dib = buf.getvalue()[14:]        # отрезать BITMAPFILEHEADER

    if not _open():
        return False
    try:
        u.EmptyClipboard()
        h = _alloc_bytes(dib)
        if not h:
            return False
        if not u.SetClipboardData(CF_DIB, h):
            k.GlobalFree(h)
            return False
        return True
    finally:
        u.CloseClipboard()


# --------------------------------------------------------------- сводка
def snapshot(preview_side=400, preview_q=45):
    """Что лежит в буфере — для показа в приложении.

    Возвращает dict:
      kind: 'text' | 'files' | 'image' | 'empty'
      text / files / image{...}
      preview: data-URL JPEG (только для image, ужатый под канал)

    Картинка передаётся ПРЕВЬЮ, а не оригиналом: оригинал 6 МБ, превью ~6 КБ.
    Вставлять всё равно будем из буфера ПК, так что превью — только для глаз.
    """
    seq = u.GetClipboardSequenceNumber()
    out = {"kind": "empty", "seq": seq}

    files = get_files()
    if files:
        out["kind"] = "files"
        out["files"] = [{"path": p, "name": os.path.basename(p),
                         "dir": os.path.dirname(p),
                         "exists": os.path.exists(p),
                         "size": os.path.getsize(p) if os.path.exists(p) else None}
                        for p in files]
        return out

    raw, meta = get_dib()
    if raw:
        out["kind"] = "image"
        out["image"] = meta
        im = dib_to_image(raw)
        if im is not None:
            try:
                t = im.copy()
                t.thumbnail((preview_side, preview_side))
                b = io.BytesIO()
                t.convert("RGB").save(b, "JPEG", quality=preview_q, optimize=True)
                import base64
                out["preview"] = ("data:image/jpeg;base64,"
                                  + base64.b64encode(b.getvalue()).decode())
                out["preview_bytes"] = len(b.getvalue())
            except Exception:
                pass
        return out

    txt = get_text()
    if txt:
        out["kind"] = "text"
        out["text"] = txt
        out["chars"] = len(txt)
        return out

    return out


if __name__ == "__main__":
    import time
    import json

    print("=== текущий буфер ===")
    t0 = time.time()
    s = snapshot()
    dt = (time.time() - t0) * 1000
    s.pop("preview", None)
    print(f"  {dt:.1f} мс  {json.dumps(s, ensure_ascii=False)[:300]}")

    saved = s
    print("\n=== текст ===")
    t0 = time.time()
    ok = set_text("тест")
    print(f"  set {ok} {(time.time()-t0)*1000:.1f} мс -> {get_text()!r}")

    print("\n=== файлы ===")
    probe = os.path.join(os.environ.get("TEMP", "."), "_cb_probe.txt")
    open(probe, "w").write("x")
    print(f"  set {set_files([probe])} -> {get_files()}")
    os.unlink(probe)

    print("\n=== картинка ===")
    try:
        from PIL import Image
        im = Image.new("RGB", (800, 600), (30, 90, 160))
        t0 = time.time()
        ok = set_image(im)
        dt = (time.time() - t0) * 1000
        raw, meta = get_dib()
        print(f"  set {ok} {dt:.1f} мс -> {meta}")
        s2 = snapshot()
        print(f"  snapshot kind={s2['kind']} preview={s2.get('preview_bytes')} Б")
    except ImportError:
        print("  Pillow нет — пропуск")
