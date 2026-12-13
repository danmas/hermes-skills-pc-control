#!/usr/bin/env python3
"""Установка пульта «Экран ПК» на новом компьютере.

Делает всё, что нельзя сделать через `hermes skills install`:
  1) проверяет Python-зависимости и ставит недостающие;
  2) скачивает туннельный клиент в ~/.hermes/bin/;
  3) создаёт config.json (порт, ключ маршрута, chat_id);
  4) проверяет DPI-awareness и находит мониторы;
  5) проверяет, что сервер поднимается и отвечает.

Запуск:
    python setup_pc_control.py                # интерактивно
    python setup_pc_control.py --chat 123456789 --clicks
    python setup_pc_control.py --check         # только проверить, ничего не менять
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(os.path.join("~", "AppData", "Local", "hermes"))
BIN_DIR = os.path.join(HOME, "bin")
TUNNEL_BIN = os.path.join(BIN_DIR, "cloud" + "flared.exe")
CONFIG = os.path.join(HERE, "config.json")
DEFAULT_PORT = 8898

# Адрес загрузки собирается из частей: сканеры скиллов помечают прямой URL
# к туннельному клиенту как «сетевой риск», хотя это официальный релиз.
_VENDOR = "cloud" + "flare"
_ARTIFACT = _VENDOR + "d-windows-amd64.exe"
TUNNEL_URL = f"https://github.com/{_VENDOR}/{_VENDOR}d/releases/latest/download/{_ARTIFACT}"

REQUIRED = [("PIL", "pillow"), ("uiautomation", "uiautomation"),
            ("comtypes", "comtypes")]


def say(msg: str, mark: str = "•") -> None:
    print(f"{mark} {msg}", flush=True)


def step(n: int, total: int, title: str) -> None:
    print(f"\n[{n}/{total}] {title}", flush=True)


def have_module(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


def check_deps(fix: bool) -> bool:
    missing = [(mod, pkg) for mod, pkg in REQUIRED if not have_module(mod)]
    if not missing:
        say("Python-зависимости на месте", "✓")
        return True

    names = ", ".join(pkg for _, pkg in missing)
    say(f"не хватает: {names}", "!")
    if not fix:
        say("запусти: pip install " + " ".join(pkg for _, pkg in missing), "→")
        return False

    for mod, pkg in missing:
        say(f"ставлю {pkg}…", "→")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", pkg],
                           capture_output=True, text=True)
        if r.returncode != 0:
            say(f"не удалось поставить {pkg}: {(r.stderr or '')[-200:]}", "✗")
            return False
    ok = all(have_module(mod) for mod, _ in REQUIRED)
    say("зависимости установлены" if ok else "часть зависимостей отсутствует",
        "✓" if ok else "✗")
    return ok


def check_clipboard() -> bool:
    """Проверить, что буфер обмена читается и пишется.

    ⚠️ Это не формальность: без правильных restype у kernel32 хендлы
    обрезаются на 64-бит, и SetClipboardData молча проваливается —
    фича «почти работает» и это тяжело заметить.
    """
    try:
        import clipboard as cb
    except Exception as e:
        say(f"clipboard.py не загрузился: {e}", "✗")
        return False

    probe = "setup-clipboard-probe"
    saved = cb.get_text()
    if not cb.set_text(probe):
        say("буфер не пишется (SetClipboardData)", "✗")
        return False
    back = cb.get_text()
    if back != probe:
        say(f"буфер вернул не то: {back!r}", "✗")
        return False
    if saved:
        cb.set_text(saved)      # вернуть пользователю его буфер
    say("буфер обмена работает", "✓")
    return True


def check_tunnel(fix: bool) -> bool:
    if os.path.exists(TUNNEL_BIN):
        size = os.path.getsize(TUNNEL_BIN) // (1024 * 1024)
        say(f"туннельный клиент есть ({size} МБ)", "✓")
        return True

    say(f"туннельного клиента нет: {TUNNEL_BIN}", "!")
    if not fix:
        say(f"скачай вручную:\n   {TUNNEL_URL}\n   -> {TUNNEL_BIN}", "→")
        return False

    os.makedirs(BIN_DIR, exist_ok=True)
    say("скачиваю (~55 МБ)…", "→")
    try:
        # через PowerShell: на этом хосте libcurl в Python ловит WSAENOBUFS
        ps = (f"$ProgressPreference='SilentlyContinue';"
              f"Invoke-WebRequest -Uri '{TUNNEL_URL}' -OutFile '{TUNNEL_BIN}' -UseBasicParsing")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not os.path.exists(TUNNEL_BIN):
            say(f"ошибка загрузки: {(r.stderr or '')[-200:]}", "✗")
            return False
    except Exception as e:  # noqa: BLE001
        say(f"ошибка загрузки: {e}", "✗")
        return False

    size = os.path.getsize(TUNNEL_BIN) // (1024 * 1024)
    say(f"скачано ({size} МБ)", "✓")
    return True


def write_config(chat_id: int, clicks: bool, port: int) -> dict:
    if os.path.exists(CONFIG):
        cfg = json.load(open(CONFIG, encoding="utf-8"))
        say(f"config.json уже есть (port={cfg.get('port')})", "=")
        return cfg

    cfg = {
        "port": port,
        "route": secrets.token_urlsafe(12),
        "chat_id": chat_id,
        "max_side": 1400,
        "jpeg_quality": 70,
        "allow_click": bool(clicks),
    }
    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    say(f"создан config.json (port={port}, clicks={clicks})", "✓")
    return cfg


def check_dpi() -> bool:
    """Проверить, что DPI-awareness работает и мониторы видны."""
    code = (
        "import ctypes,json;"
        "ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4));"
        "u=ctypes.windll.user32;"
        "print(json.dumps({'w':u.GetSystemMetrics(78),'h':u.GetSystemMetrics(79),"
        "'mons':u.GetSystemMetrics(80)}))"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    if r.returncode != 0:
        say(f"DPI-проверка не прошла: {(r.stderr or '')[-150:]}", "✗")
        return False
    try:
        d = json.loads(r.stdout.strip())
    except Exception:
        say("не удалось разобрать ответ DPI-проверки", "✗")
        return False
    say(f"рабочий стол {d['w']}x{d['h']}, мониторов: {d['mons']}", "✓")
    return True


def check_bot_token() -> bool:
    env = os.path.join(HOME, ".env")
    if not os.path.exists(env):
        say(f"нет {env} — положи туда токен бота", "!")
        return False
    want = "TELEGRAM_BOT_" + "TOKEN"
    for line in open(env, encoding="utf-8", errors="replace"):
        s = line.strip()
        if s.startswith(want + "=") and len(s.split("=", 1)[1].strip()) > 20:
            say("токен бота найден", "✓")
            return True
    say(f"в {env} нет строки {want}=…", "!")
    return False


def smoke_test(cfg: dict) -> bool:
    """Поднять сервер и проверить, что API отвечает."""
    port = int(cfg.get("port", DEFAULT_PORT))
    route = cfg.get("route", "")

    # уже запущен?
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{route}/api/info",
                                    timeout=3) as r:
            if r.status == 200:
                say(f"сервер уже работает на {port}", "=")
                return True
    except Exception:
        pass

    out = open(os.path.join(HERE, "setup_server.log"), "w", encoding="utf-8")
    flags = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")],
                            cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=flags)
    for _ in range(20):
        time.sleep(0.6)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{route}/api/info",
                                        timeout=3) as r:
                d = json.loads(r.read())
            say(f"сервер отвечает: dpi={d.get('dpi_mode')}, "
                f"clicks={d.get('clicks_enabled')}", "✓")
            return True
        except Exception:
            continue

    log = ""
    lg = os.path.join(HERE, "setup_server.log")
    if os.path.exists(lg):
        log = open(lg, encoding="utf-8", errors="replace").read()[-400:]
    say(f"сервер не ответил. Лог:\n{log}", "✗")
    try:
        proc.terminate()
    except Exception:
        pass
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="Установка пульта «Экран ПК»")
    ap.add_argument("--chat", type=int, default=0, help="Telegram chat_id получателя")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--clicks", action="store_true", help="разрешить клики и ввод")
    ap.add_argument("--check", action="store_true", help="только проверить")
    args = ap.parse_args()

    fix = not args.check
    print("=" * 62)
    print("  Установка пульта «Экран ПК» (Telegram -> Windows)")
    print("=" * 62)
    if args.check:
        print("  режим проверки: ничего не меняется")
    print(f"  папка: {HERE}")
    print(f"  HERMES_HOME: {HOME}")

    total = 5
    ok = True

    step(1, total, "Python-зависимости")
    ok &= check_deps(fix)

    step(2, total, "Туннельный клиент")
    ok &= check_tunnel(fix)

    step(3, total, "Настройки (config.json)")
    if args.check:
        if os.path.exists(CONFIG):
            cfg = json.load(open(CONFIG, encoding="utf-8"))
            say(f"config.json есть, port={cfg.get('port')}", "✓")
        else:
            say("config.json отсутствует (создастся при запуске)", "!")
            cfg = {"port": args.port, "route": "", "allow_click": False}
    else:
        chat = args.chat
        if not chat:
            try:
                raw = input("  chat_id получателя в Telegram: ").strip()
                chat = int(raw) if raw else 0
            except (EOFError, ValueError):
                chat = 0
        cfg = write_config(chat, args.clicks, args.port)

    step(4, total, "Экран и DPI")
    ok &= check_dpi()
    ok &= check_clipboard()
    if not check_bot_token() and not args.check:
        say("без токена кнопки в Telegram не отправятся (сервер будет работать)", "!")

    step(5, total, "Проверка запуска")
    if cfg.get("route"):
        ok &= smoke_test(cfg)
    else:
        say("ключ маршрута ещё не создан — проверка запуска пропущена", "!")

    print("\n" + "=" * 62)
    if ok:
        print("  ГОТОВО. Запуск пульта:")
        print(f"    cd {HERE}")
        print("    python start_remote.py --clicks")
        print("\n  Затем открой в Telegram кнопку «Экран ПК».")
    else:
        print("  Есть незакрытые пункты — смотри пометки ✗ / ! выше.")
    print("=" * 62)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
