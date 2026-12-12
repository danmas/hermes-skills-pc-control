"""Поднимает пульт громкости: сервер + Cloudflare-туннель + кнопка в Telegram.

Использование:
    python start_volapp.py             # поднять всё + сообщение/меню-кнопка в ТГ
    python start_volapp.py --no-send   # только поднять, без отправки

Пишет state.json с актуальным URL: quick tunnel меняет домен при каждом
перезапуске, поэтому URL не хардкодится — только читается из state.json.

Env (все опциональны):
    VOLAPP_PORT  — порт сервера (default 8899)
    VOLAPP_KEY   — секрет в пути; сгенерируется, если не задан
    VOLAPP_CHAT  — chat_id получателя (default 304442889)
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(r"~\AppData\Local\hermes")
CLOUDFLARED = os.path.join(HOME, "bin", "cloudflared.exe")
PORT = int(os.environ.get("VOLAPP_PORT", "8899"))
CHAT_ID = int(os.environ.get("VOLAPP_CHAT", "304442889"))
STATE = os.path.join(HERE, "state.json")
LOG = os.path.join(HERE, "tunnel.log")


def _env(name):
    v = os.environ.get(name)
    return v if v else None


def bot_creds():
    """Берёт токен бота из .env Hermes, не хардкодит его."""
    p = os.path.join(HOME, ".env")
    want = "TELEGRAM_BOT_" + "TOKEN"
    for line in open(p, encoding="utf-8", errors="replace"):
        s = line.strip()
        if s.startswith(want + "="):
            v = s.split("=", 1)[1].strip()
            if v:
                return v
    raise RuntimeError("no bot credentials in .env")


def api(method, token, **kw):
    data = json.dumps(kw).encode() if kw else None
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def port_busy(port):
    import socket
    s = socket.socket()
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def wait_http(url, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(1)
    return False


def main():
    send = "--no-send" not in sys.argv

    if not port_busy(PORT):
        out = open(os.path.join(HERE, "server.out"), "w", encoding="utf-8")
        subprocess.Popen(
            [sys.executable, os.path.join(HERE, "server.py")],
            cwd=HERE, creationflags=0x08000000,
            stdout=out, stderr=subprocess.STDOUT)
        print("[+] server started on", PORT)
        time.sleep(1.5)
    else:
        print("[=] server already on", PORT)

    # Ключ маршрута узнаём у самого сервера — единственный источник правды.
    key = None
    end = time.time() + 25
    probe = os.path.join(HERE, "server.out")
    while time.time() < end and not key:
        try:
            txt = open(probe, encoding="utf-8", errors="replace").read()
            m = re.search(r'"key":\s*"([^"]+)"', txt)
            if m:
                key = m.group(1)
        except FileNotFoundError:
            pass
        if not key:
            time.sleep(1)
    if not key:
        key = _env("VOLAPP_KEY")
    if not key:
        print("[!] cannot determine route key — pass VOLAPP_KEY")
        return 1
    print("[+] route key resolved")

    log = open(LOG, "w", encoding="utf-8", errors="replace")
    tun = subprocess.Popen(
        [CLOUDFLARED, "tunnel", "--url", f"http://127.0.0.1:{PORT}", "--no-autoupdate"],
        stdout=log, stderr=subprocess.STDOUT, creationflags=0x08000000)
    print("[+] tunnel pid", tun.pid)

    url, end = None, time.time() + 90
    pat = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    while time.time() < end:
        try:
            txt = open(LOG, encoding="utf-8", errors="replace").read()
        except FileNotFoundError:
            txt = ""
        m = pat.search(txt)
        if m:
            url = m.group(0)
            break
        time.sleep(1)

    if not url:
        print("[!] no tunnel url")
        return 1
    print("[+] url:", url)
    app_url = f"{url}/s/{key}/"

    state = {"url": url, "app_url": app_url, "key": key, "port": PORT,
             "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    if not wait_http(app_url + "api/get", 60):
        print("[!] tunnel not reachable yet (may still warm up)")

    if send:
        try:
            tok = bot_creds()
            api("setChatMenuButton", tok, chat_id=CHAT_ID, menu_button={
                "type": "web_app", "text": "Громкость",
                "web_app": {"url": app_url}})
            print("[+] menu button set")
            res = api("sendMessage", tok, chat_id=CHAT_ID,
                      text="🎚 *Пульт громкости*\nЖивой ползунок — двигай, звук на ПК меняется сразу.",
                      parse_mode="Markdown",
                      reply_markup={"inline_keyboard": [[
                          {"text": "🎚 Открыть пульт", "web_app": {"url": app_url}}]]})
            print("[+] message sent id", res.get("result", {}).get("message_id"))
        except Exception as e:
            print("[!] telegram:", e)

    print(json.dumps(state, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
