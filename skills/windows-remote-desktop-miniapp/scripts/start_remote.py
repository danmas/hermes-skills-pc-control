"""Запуск удалённого просмотра экрана: сервер + туннель + кнопка в Telegram.

    python start_remote.py              # поднять всё, отправить кнопку
    python start_remote.py --no-send    # без отправки
    python start_remote.py --clicks     # РАЗРЕШИТЬ реальные клики (опасно!)

Env:
    REMOTE_PORT       порт (default 8898)
    REMOTE_KEY        секрет в пути (иначе сгенерируется)
    REMOTE_CHAT       chat_id получателя
    REMOTE_ALLOW_CLICK=1  включить реальные клики
    REMOTE_MAX_SIDE   ширина картинки (default 1400)
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser(r"~\AppData\Local\hermes")
CLOUDFLARED = os.path.join(HOME, "bin", "cloudflared.exe")
PORT = int(os.environ.get("REMOTE_PORT", "8898"))
CHAT_ID = int(os.environ.get("REMOTE_CHAT", "304442889"))
KEY = os.environ.get("REMOTE_KEY") or ""
STATE = os.path.join(HERE, "state.json")
LOG = os.path.join(HERE, "tunnel.log")
OUT = os.path.join(HERE, "server.out")


def bot_token():
    want = "TELEGRAM_BOT_" + "TOKEN"
    p = os.path.join(HOME, ".env")
    for line in open(p, encoding="utf-8", errors="replace"):
        s = line.strip()
        if s.startswith(want + "="):
            v = s.split("=", 1)[1].strip()
            if v:
                return v
    raise RuntimeError("no bot token in .env")


def api(method, token, **kw):
    data = json.dumps(kw).encode() if kw else None
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def port_busy(port):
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
    clicks = "--clicks" in sys.argv or os.environ.get("REMOTE_ALLOW_CLICK") == "1"

    key = KEY
    if not port_busy(PORT):
        env = dict(os.environ, REMOTE_PORT=str(PORT))
        if key:
            env["REMOTE_KEY"] = key
        if clicks:
            env["REMOTE_ALLOW_CLICK"] = "1"
        out = open(OUT, "w", encoding="utf-8")
        subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")],
                         cwd=HERE, env=env, creationflags=0x08000000,
                         stdout=out, stderr=subprocess.STDOUT)
        print("[+] server started on", PORT, "clicks=", clicks)
        time.sleep(1.8)
    else:
        print("[=] server already on", PORT)

    # ключ из stdout сервера
    if not key:
        end = time.time() + 20
        while time.time() < end and not key:
            try:
                txt = open(OUT, encoding="utf-8", errors="replace").read()
                m = re.search(r'"key":\s*"([^"]+)"', txt)
                if m:
                    key = m.group(1)
            except FileNotFoundError:
                pass
            if not key:
                time.sleep(0.7)
    if not key:
        print("[!] cannot resolve route key")
        return 1
    print("[+] key resolved")

    if not wait_http(f"http://127.0.0.1:{PORT}/s/{key}/api/info", 25):
        print("[!] server not responding")
        return 1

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
        if "429" in txt and "provisioning failed" in txt:
            print("[!] Cloudflare 429 — лимит quick-туннелей. Подожди ~30 мин")
            return 1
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
             "clicks": clicks, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    if not wait_http(app_url + "api/info", 60):
        print("[!] tunnel warming up")

    if send:
        try:
            tok = bot_token()
            api("setChatMenuButton", tok, chat_id=CHAT_ID, menu_button={
                "type": "web_app", "text": "Экран ПК",
                "web_app": {"url": app_url}})
            print("[+] menu button set")
            body = ("🖥 *Экран компьютера*\n"
                    "Тапни по картинке — покажу, что там за элемент.\n"
                    + ("⚡ Клики ВКЛЮЧЕНЫ." if clicks
                       else "_Этап 1: только просмотр, клики отключены._"))
            res = api("sendMessage", tok, chat_id=CHAT_ID, text=body,
                      parse_mode="Markdown",
                      reply_markup={"inline_keyboard": [[
                          {"text": "🖥 Открыть экран", "web_app": {"url": app_url}}]]})
            print("[+] message id", res.get("result", {}).get("message_id"))
        except Exception as e:
            print("[!] telegram:", e)

    print(json.dumps(state, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
