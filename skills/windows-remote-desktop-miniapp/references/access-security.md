# Доступ к Mini App: аудит и усиление

Пульт отдаёт управление живым компьютером: скриншот, клики, ввод текста, буфер
обмена. Поэтому вопрос «а кто ещё может этим воспользоваться» задают всегда —
и отвечать надо проверками, а не заверениями.

## Модель угроз по факту

Два независимых барьера: секрет `route` в пути и подпись `initData` от
Telegram. Первый — «секретный адрес», второй — «только владелец».
`chat_id` в конфиге используется только для публикации кнопки.

Если проверка подписи отключена (`require_telegram_auth: false`), остаётся
только `route` — тогда **«знает URL» и «имеет доступ» снова одно и то же**.
Это допустимо для отладки с ПК, но не как постоянный режим.

## Чек-лист аудита

Прогонять снаружи (не с localhost) — именно так это увидит посторонний.

```bash
B=https://<ваш-домен>
R=<route>

# 1. всё, кроме своего пути, закрыто
for p in / /api/info /api/shot "" .env config.json state.json robots.txt; do
  printf '  %-16s -> ' "/$p"
  curl -s -m 10 -o /dev/null -w '%{http_code}\n' "$B/$p"
done
# ожидание: везде 404, кроме /s/$R/

# 2. чужой ключ не пускает
curl -s -m 10 -o /dev/null -w '  wrongKey -> %{http_code}\n' "$B/s/wrongKEY/api/shot"

# 3. перебор не тормозится (ожидаемо все 404, БЕЗ блокировки)
for i in $(seq 1 20); do
  curl -s -m 5 -o /dev/null -w '%{http_code} ' "$B/s/guess$i/"
done; echo

# 4. порт сервера не торчит наружу
curl -s -m 8 -o /dev/null -w '  port -> %{http_code}\n' "http://<публичный-IP>:<port>/"
# 000/таймаут = закрыт, что и нужно
```

Отдельно — энтропия ключа, а не «длинный, значит норм»:

```python
import string, math
r = "<route>"
print(len(r), "символов =", round(len(r)*math.log2(64), 1), "бит")  # token_urlsafe → 64 симв. алфавит
```

16 символов дают 96 бит. Меньше 12 символов (72 бита) — уже повод перегенерировать.

## Проверка утечки ключа

```bash
# в рабочем дереве и во ВСЕЙ истории всех ветвей
grep -rn "$R" . --exclude-dir=.git
git log --all -S "$R" --oneline
```

Пусто в обоих — чисто. Совпадение в `git log --all` означает, что ключ уже
в истории: удаление файла не помогает, коммит остаётся. Тогда ротация:

1. новый `route` (`secrets.token_urlsafe(12)`), перезапуск сервера;
2. `setChatMenuButton` заново с новым URL (иначе старая кнопка ведёт в 404);
3. проверить, что старый путь даёт 404.

Гигиена, чтобы не повторялось:

```gitignore
config.json          # рабочий, с реальным route и chat_id
state.json
requests.log
*.log
```

и рядом `config.example.json` с `"route": "CHANGE_ME"` — установщик копирует
его в рабочий файл и генерирует ключ сам.

## nginx: ограничение перебора

Ключ перебрать нереально, но защита от перебора стоит двух строк и убирает
шум в логах:

```nginx
limit_req_zone $binary_remote_addr zone=pcctl:10m rate=30r/m;

server {
    location / {
        limit_req zone=pcctl burst=20 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8899;
        # ... остальное как обычно
    }
}
```

`zone` объявляется **вне** `server` (в `http`-контексте), иначе nginx не
стартует. Осторожно с `rate`: лестница скриншотов шлёт несколько запросов
подряд, слишком жёсткий лимит сломает нормальную работу — начинать с 30r/m.

## Ограничение попыток (`limit_req`)

Зона объявляется в **http-контексте**. Практичнее отдельным файлом
`/etc/nginx/conf.d/<имя>.conf` — `conf.d` читается до `sites-enabled`:

```nginx
limit_req_zone $binary_remote_addr zone=pcctl:10m rate=120r/m;
```

Внутрь `location /` соответствующего vhost:

```nginx
limit_req zone=pcctl burst=60 nodelay;
limit_req_status 429;
```

**Ставку брать по замеру.** Считать реальную нагрузку из access.log, а не
ставить на глаз:

```bash
sudo awk '$0 ~ /<домен>/ {print substr($4,2,17)}' /var/log/nginx/access.log \
  | sort | uniq -c | sort -rn | head -5
```

Пик 26 запросов/минуту → лимит 120r/m с `burst=60` (запас ×5). Проверять
обе стороны: нормальная серия запросов проходит целиком, перебор упирается
в 429.

⚠️ `limit_req_zone` внутри `server {}` — nginx не стартует. `nginx -t`
ловит это, но только если его запустить; правку vhost делать копией файла
и проверкой до reload, чтобы не уронить чужие сайты на той же машине.

## Проверка подписи Telegram (единственная настоящая авторизация)

Telegram передаёт в Mini App `initData` — строку вида
`user=<json>&auth_date=<ts>&hash=<hmac>`. Подпись считается HMAC-SHA256
от строки параметров (без `hash`) с ключом
`HMAC_SHA256("WebAppData", <bot_token>)`. Сервер проверяет и пускает только
свой `user_id`.

```python
import hmac, hashlib, json, urllib.parse
from urllib.parse import parse_qsl

def check_init_data(init_data: str, bot_token: str, allow_ids: set[int]) -> dict | None:
    """Вернёт dict пользователя, если подпись верна и id разрешён, иначе None."""
    try:
        pairs = dict(parse_qsl(init_data, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", "")
    if not received:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    user = json.loads(pairs.get("user", "{}"))
    if user.get("id") not in allow_ids:
        return None
    return user
```

Важные детали, на которых легко ошибиться:

- `hash` убирать из строки **до** сортировки и склейки, иначе подпись не сойдётся
  никогда. Ключ — `b"WebAppData"`, а не сам токен.
- **Значения приходят URL-кодированными, а подпись считается по раскодированным.**
  `parse_qsl` это делает сам, а вот ручной разбор `split("&")` — нет. Симптом:
  валидная подпись всегда `FAIL`, и непонятно почему. Раскодировать
  `unquote_plus`, поле `hash` не трогать.
- Сравнивать через `hmac.compare_digest`, не `==`.
- Фронт присылает `initData` заголовком (`X-Init-Data`) — в query только для
  отладки: там лимит длины и он попадает в логи nginx.
- **Проверять `auth_date`** (не старше суток), иначе перехваченная строка
  работает вечно.
- Приложение открывается и вне Telegram (обычный браузер) — `initData` тогда
  пустой. Решить заранее: закрывать доступ совсем либо оставить `route`
  единственным барьером для этого случая.

Две ловушки интеграции, каждая ломает приложение целиком:

1. **Не закрывать проверкой саму страницу (`/`).** Браузер не ставит
   заголовки при навигации, а `initData` появляется только после загрузки
   страницы и подключения `telegram-web-app.js`. Если защитить `/`, Mini App
   покажет пустой экран и в логах будет 401 на первый же запрос. Защищать
   `/api/*`, каркас отдавать всем.
2. **Health-check в стартовом скрипте должен принимать 401.** Типовой
   `wait_http` ждёт только 200 — после включения проверки он решает
   «server not responding» и роняет запуск, хотя сервер жив.

Фронт удобно не править в двух десятках мест, а перехватить `fetch` один раз:

```javascript
const TG_INIT = (tg && tg.initData) || '';
(function(){
  if (!TG_INIT) return;
  const _f = window.fetch;
  window.fetch = function(u, o){
    o = o || {};
    const h = new Headers(o.headers || {});
    if (!h.has('X-Tg-Init-Data')) h.set('X-Tg-Init-Data', TG_INIT);
    o.headers = h;
    return _f.call(this, u, o);
  };
})();
```

**Режим-переключатель** (`require_telegram_auth: true|false`) удобно держать в
конфиге: при `false` прямой заход по ссылке работает — это нужно для отладки
с ПК и для случая, когда Telegram-клиент не отдал `initData`. Флаг режима
передавать странице (`window.ERV_AUTH`), иначе она при выключенной проверке
всё равно покажет заглушку «открой через Telegram».

Включение `initData` **не отменяет** секрет в пути: две независимые преграды
дешевле одной, а `route` уже работает и ничего не стоит.

## Что говорить пользователю

Короткая формула, которая не пугает и не замалчивает:

> Ключ в адресе — 96 бит, перебрать нереально, всё остальное снаружи отдаёт 404,
> порт закрыт. Но второго барьера нет: кто узнал ссылку — получил доступ.
> Утечь может через пересылку сообщения с кнопкой, скриншот адресной строки
> или публикацию репозитория с конфигом. Лечится проверкой подписи Telegram —
> тогда без вашего аккаунта ссылка бесполезна.

Не начинать с «у нас HTTPS» — это про шифрование канала, а не про то, кто
имеет доступ.
