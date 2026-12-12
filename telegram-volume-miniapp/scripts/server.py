import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, "volctl.exe")


def _pick(suffix, default):
    """Читает env-переменную вида VOLAPP_<suffix>, иначе default."""
    v = os.environ.get("VOLAPP_" + suffix)
    return v if v else default


PORT = int(_pick("PORT", "8899"))
ROUTE_KEY = _pick("KEY", secrets.token_urlsafe(12))

_lock = threading.Lock()
_cache = {"volume": 50, "muted": False, "ts": 0}


def call_exe(*args):
    try:
        p = subprocess.run([EXE, *args], capture_output=True, text=True, timeout=5,
                           creationflags=0x08000000)
        out = (p.stdout or "").strip()
        if out.startswith("{"):
            return json.loads(out)
        return {"error": out or (p.stderr or "").strip() or f"exit={p.returncode}"}
    except Exception as e:
        return {"error": str(e)}


def get_state(force=False):
    now = time.time()
    with _lock:
        if not force and now - _cache["ts"] < 0.35:
            return dict(_cache)
    st = call_exe("get")
    if "error" not in st:
        with _lock:
            _cache.update(st)
            _cache["ts"] = time.time()
    return st


HTML = """<!DOCTYPE html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>Громкость</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
 background:var(--bg,#17212b);color:var(--fg,#fff);overflow:hidden;user-select:none}
.wrap{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:24px 20px 32px}
.pct{font-size:76px;font-weight:200;letter-spacing:-3px;line-height:1;margin-bottom:4px;font-variant-numeric:tabular-nums}
.pct span{font-size:28px;opacity:.45;font-weight:300;margin-left:2px}
.dev{font-size:12px;opacity:.4;margin-bottom:28px;text-align:center}
.sliderbox{width:100%;max-width:420px;position:relative;padding:0 2px}
input[type=range]{-webkit-appearance:none;width:100%;height:56px;background:transparent;margin:0;display:block}
input[type=range]:focus{outline:none}
input[type=range]::-webkit-slider-runnable-track{height:14px;border-radius:7px;
 background:linear-gradient(90deg,#2ea6ff 0%,#2ea6ff var(--fill,50%),rgba(255,255,255,.14) var(--fill,50%),rgba(255,255,255,.14) 100%)}
input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:34px;height:34px;border-radius:50%;
 background:#fff;margin-top:-10px;box-shadow:0 2px 10px rgba(0,0,0,.45);transition:transform .1s}
input[type=range]:active::-webkit-slider-thumb{transform:scale(1.12)}
.marks{display:flex;justify-content:space-between;font-size:10px;opacity:.3;margin-top:-6px;padding:0 4px}
.row{display:flex;align-items:center;justify-content:center;gap:12px;margin-top:34px;width:100%;max-width:420px}
button{border:0;border-radius:14px;background:rgba(255,255,255,.09);color:#fff;font-size:19px;
 padding:16px 0;flex:1;font-weight:500;transition:background .15s,transform .1s;cursor:pointer}
button:active{background:rgba(255,255,255,.2);transform:scale(.97)}
button.mute{flex:0 0 74px;font-size:22px}
button.mute.on{background:#e0554d}
.hint{font-size:11px;opacity:.3;margin-top:22px;text-align:center;min-height:14px}
.err{color:#ff6b6b}
</style></head><body>
<div class="wrap">
  <div class="pct" id="pct">--<span>%</span></div>
  <div class="dev" id="dev">системная громкость</div>
  <div class="sliderbox">
    <input type="range" id="sl" min="0" max="100" step="1" value="50">
    <div class="marks"><i>0</i><i>25</i><i>50</i><i>75</i><i>100</i></div>
  </div>
  <div class="row">
    <button id="dn">−</button>
    <button class="mute" id="mt">🔊</button>
    <button id="up">+</button>
  </div>
  <div class="hint" id="hint"></div>
</div>
<script>
const tg = window.Telegram?.WebApp;
if (tg) { tg.ready(); tg.expand(); try{tg.setHeaderColor('#17212b');tg.setBackgroundColor('#17212b');}catch(e){} }
const B = location.pathname.replace(/\\/$/,'');
const sl = document.getElementById('sl'), pctEl = document.getElementById('pct');
const mt = document.getElementById('mt'), hint = document.getElementById('hint');
let dragging = false, pending = null, muted = false;

function paint(v){
  sl.value = v; sl.style.setProperty('--fill', v + '%');
  pctEl.innerHTML = v + '<span>%</span>';
}
function setMuteUI(m){
  muted = m; mt.textContent = m ? '🔇' : '🔊'; mt.classList.toggle('on', m);
}
function say(t, err){ hint.textContent = t || ''; hint.classList.toggle('err', !!err); }

async function api(path, opts){
  try {
    const r = await fetch(B + '/api/' + path, opts);
    return await r.json();
  } catch(e){ say('нет связи с ПК', true); return null; }
}

async function send(v, mute){
  const q = '?v=' + v + (mute !== undefined ? '&mute=' + (mute?1:0) : '');
  const st = await api('set' + q, {method:'POST'});
  if (st && !st.error) { setMuteUI(!!st.muted); if (!dragging) paint(Math.round(st.volume)); say(''); }
  else if (st && st.error) say(st.error, true);
}

let timer = null;
function queueSend(v){
  pending = v;
  if (timer) return;
  timer = setTimeout(async () => { timer = null; const val = pending; pending = null; await send(val); }, 60);
}

sl.addEventListener('pointerdown', ()=>{ dragging = true; });
sl.addEventListener('input', e => { const v = +e.target.value; paint(v); queueSend(v); });
sl.addEventListener('change', e => { dragging = false; send(+e.target.value); });
window.addEventListener('pointerup', ()=>{ dragging = false; });
document.getElementById('up').onclick = ()=> send(Math.min(100, +sl.value + 5));
document.getElementById('dn').onclick = ()=> send(Math.max(0, +sl.value - 5));
mt.onclick = ()=> api('set?v=' + sl.value + '&mute=' + (muted?0:1), {method:'POST'}).then(st=>{ if(st&&!st.error) setMuteUI(!!st.muted); });

async function sync(){
  if (dragging || timer) return;
  const st = await api('get');
  if (st && !st.error) { paint(Math.round(st.volume)); setMuteUI(!!st.muted); }
}
sync();
setInterval(sync, 2500);
</script></body></html>
"""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _audit(self, rest, q):
        """Лог запросов: нужен, чтобы понять, кто менял громкость —
        телефон через Mini App или клавиши на ПК."""
        try:
            with open(os.path.join(HERE, "requests.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {self.command} {rest} {dict(q)} src={self.client_address[0]}\n")
        except Exception:
            pass

    def _send(self, code, body, ctype="application/json", extra=None):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(b)
        except Exception:
            pass

    def _route(self):
        p = urlparse(self.path)
        q = parse_qs(p.query)
        prefix = "/s/" + ROUTE_KEY
        if not p.path.startswith(prefix):
            self._send(404, json.dumps({"error": "not found"}))
            return None
        return p.path[len(prefix):], q

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        rest, q = r
        if rest in ("", "/", "/index.html"):
            self._send(200, HTML, "text/html")
        elif rest == "/api/get":
            self._send(200, json.dumps(get_state()))
        elif rest in ("/health", "/api/health"):
            self._send(200, json.dumps({"ok": True}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        rest, q = r
        if rest != "/api/set":
            self._send(404, json.dumps({"error": "not found"}))
            return
        self._audit(rest, q)
        try:
            v = float(q.get("v", ["0"])[0])
        except Exception:
            self._send(400, json.dumps({"error": "bad v"}))
            return
        v = max(0.0, min(100.0, v))
        st = call_exe("set", str(int(round(v))))
        if "mute" in q:
            call_exe("unmute" if q["mute"][0] == "0" else "mute")
            st = call_exe("get")
        if "error" not in st:
            with _lock:
                _cache.update(st)
                _cache["ts"] = time.time()
        self._send(200, json.dumps(st))


class _Server(ThreadingHTTPServer):
    # КРИТИЧНО на Windows: socketserver по умолчанию ставит SO_REUSEADDR, и ДВА
    # процесса могут слушать один порт одновременно. Запросы начинают уходить
    # то в один, то в другой процесс, кэши расходятся — UI врёт о реальном
    # состоянии. allow_reuse_address живёт на СЕРВЕРЕ, не на хендлере.
    allow_reuse_address = False


def main():
    srv = _Server(("127.0.0.1", PORT), H)
    print(json.dumps({"port": PORT, "key": ROUTE_KEY, "path": f"/s/{ROUTE_KEY}/"}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
