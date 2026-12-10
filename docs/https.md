# Каталог по HTTPS: план переключения

Дата: 10.12.2026. Состояние: каталог работает на VPS, `http://<IP>:8090`
(`/api/health` → `{"status":"ok","samples":575,"runs":596}`), порт 8090 открыт
наружу для быстрой проверки. Основной интерфейс `https://mass-spectrim-webinterface.ru`
уже за nginx + certbot (хостовый nginx → `127.0.0.1:8080`).

Цель: каталог открывается по HTTPS, наружу смотрит только nginx (80/443),
порт 8090 закрыт.

## Два варианта адреса — выбрать один

| | A. Путь на основном домене | B. Поддомен |
|---|---|---|
| Адрес | `https://mass-spectrim-webinterface.ru/catalog/` | `https://catalog.mass-spectrim-webinterface.ru/` |
| DNS | не нужен | нужна A-запись `catalog` → `80.66.65.119` |
| Сертификат | существующий | новый (certbot выпустит) |
| `ROOT_PATH` в `.env` | `/catalog` | пусто |
| Правка nginx | `location /catalog/` в блоке msweb | новый сайт + certbot |

Рекомендую **A**: не зависит от DNS и панели домена, сертификат уже есть.
B удобнее, если позже каталог станет отдельным сайтом со своим именем.

## Порядок действий (вариант A)

1. Скопировать обновлённый код на сервер — п. 1.
2. В `~/CatalogWeb/.env`: `ROOT_PATH=/catalog`, а `BIND_ADDR` пока оставить
   `0.0.0.0` — старый адрес `http://<IP>:8090` продолжит работать до проверки
   HTTPS — п. 2.1.
3. Вставить `location /catalog/` в nginx, `nginx -t && systemctl reload nginx` — п. 2.2.
4. `docker compose up -d --build` — п. 2.3.
5. Открыть `https://mass-spectrim-webinterface.ru/catalog/` — п. 2.4.
6. Убедившись, что HTTPS работает, поставить `BIND_ADDR=127.0.0.1` и убрать
   правило 8090 — п. 4.
7. Прописать `CATALOG_URL` в msweb — п. 5.

Если что-то пошло не так — откат в п. 7.

## 0. Перед публикацией: пароль и ключ

```bash
cd ~/CatalogWeb
grep -E '^(WEB_USER|WEB_PASSWORD|API_KEY|ROOT_PATH|BIND_ADDR)=' .env
```

`WEB_PASSWORD` должен быть непустым. Если пуст — задать и сгенерировать ключ:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # API_KEY
```

Отдельный ключ для каталога (не тот, что у msweb) — так и было решено:
ключ каталога не должен лежать на рабочих ноутбуках.

После правки `.env` контейнер надо пересоздать (см. ниже), сам файл контейнер
читает только при старте.

## 1. Обновить код на сервере

На ПК, из рабочей папки (PowerShell):

```powershell
cd C:\Users\Kirill\Desktop\Lab

scp CatalogWeb\app\config.py CatalogWeb\app\main.py root@mass-spectrim-webinterface.ru:~/CatalogWeb/app/
scp CatalogWeb\app\templates\*.html root@mass-spectrim-webinterface.ru:~/CatalogWeb/app/templates/
scp CatalogWeb\Dockerfile CatalogWeb\docker-compose.yml CatalogWeb\.env.example root@mass-spectrim-webinterface.ru:~/CatalogWeb/
scp CatalogWeb\scripts\docker-entrypoint.sh root@mass-spectrim-webinterface.ru:~/CatalogWeb/scripts/
scp -r CatalogWeb\deploy root@mass-spectrim-webinterface.ru:~/CatalogWeb/
```

Если SSH не на 22-м порту — `scp -P <порт>`, если по ключу — `-i C:\Users\Kirill\.ssh\id_ed25519`.

Дальше все команды — на сервере, в `~/CatalogWeb`.

## 2. Вариант A: каталог по пути /catalog/

**2.1. Прописать префикс в `.env`:**

```bash
cd ~/CatalogWeb
# открыть .env и добавить строки
ROOT_PATH=/catalog
BIND_ADDR=0.0.0.0
```

Или одной командой (не задублирует строки):

```bash
if grep -q '^ROOT_PATH=' .env; then
  sed -i 's|^ROOT_PATH=.*|ROOT_PATH=/catalog|' .env
else
  echo 'ROOT_PATH=/catalog' >> .env
fi
if grep -q '^BIND_ADDR=' .env; then
  sed -i 's|^BIND_ADDR=.*|BIND_ADDR=0.0.0.0|' .env
else
  echo 'BIND_ADDR=0.0.0.0' >> .env
fi
```

`BIND_ADDR=0.0.0.0` — временно: пока не подтверждён HTTPS, старый адрес
`http://<IP>:8090` остаётся доступен. Закроем в п. 4.

**2.2. Добавить location в nginx.** Сначала бэкап и осмотр:

```bash
cp -a /etc/nginx /root/nginx-backup-$(date +%F_%H%M)
nginx -T | grep -nE 'server_name|listen 443|proxy_pass' | head -40
```

Найти файл сайта msweb в `/etc/nginx/sites-enabled/` (обычно
`mass-spectrim-webinterface.ru` или `default`), внутри `server { listen 443 ssl; }`
рядом с `location / { proxy_pass http://127.0.0.1:8080; }` вставить блок из
`~/CatalogWeb/deploy/nginx-catalog-path.conf`:

```nginx
location = /catalog {
    return 301 /catalog/;
}

location /catalog/ {
    proxy_pass http://127.0.0.1:8090/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 60s;
}
```

Проверить и применить:

```bash
nginx -t && systemctl reload nginx
```

Важно: в `proxy_pass` **обязателен завершающий слэш**
(`http://127.0.0.1:8090/`). Тогда nginx срезает `/catalog/` и передаёт
приложению `/samples`; контейнер запускается с `uvicorn --root-path /catalog`
и сам возвращает префикс в ссылках. Если слэш забыть, получится
`/catalog/catalog/...` и 404.

**2.3. Пересобрать каталог:**

```bash
cd ~/CatalogWeb
docker compose up -d --build
docker compose ps
curl -s http://127.0.0.1:8090/api/health     # {"status":"ok",...}
```

Внутренняя проверка идёт **без** префикса: `uvicorn` сам добавляет `root_path`
к входящему пути. Старый адрес `http://<IP>:8090` после пересборки отдаёт
`/api/health`, но ссылки в нём уже ведут на `/catalog/...` — для навигации
используйте HTTPS-адрес; порт закроем в п. 4.

**2.4. Проверить снаружи** (в браузере): `https://mass-spectrim-webinterface.ru/catalog/`.
Логин — `WEB_USER`/`WEB_PASSWORD` из `~/CatalogWeb/.env` (не путать с паролем msweb).

Дальше — п. 4 (закрыть 8090) и п. 5 (ссылка в msweb).

## 3. Вариант B: поддомен

**3.1. DNS:** в панели домена добавить `A catalog 80.66.65.119`, дождаться
распространения (`nslookup catalog.mass-spectrim-webinterface.ru 8.8.8.8`).

**3.2. nginx:** файл из `~/CatalogWeb/deploy/nginx-catalog-subdomain.conf`
положить в `/etc/nginx/sites-available/catalog.mass-spectrim-webinterface.ru`,
включить ссылкой в `sites-enabled/`, затем:

```bash
nginx -t && systemctl reload nginx
certbot --nginx -d catalog.mass-spectrim-webinterface.ru
```

certbot сам добавит `listen 443 ssl`, сертификат и редирект с http.

**3.3. В `.env`:** `ROOT_PATH=` (пусто), `BIND_ADDR=0.0.0.0` — временно, до
проверки (потом п. 4). Пересобрать:

```bash
cd ~/CatalogWeb
docker compose up -d --build
curl -s http://127.0.0.1:8090/api/health
```

Проверка: `https://catalog.mass-spectrim-webinterface.ru/`.

## 4. Закрыть порт 8090

После того как HTTPS-адрес отвечает:

```bash
cd ~/CatalogWeb
sed -i 's|^BIND_ADDR=.*|BIND_ADDR=127.0.0.1|' .env
docker compose up -d            # пересоздаст контейнер с новым пробросом
docker port CatalogWeb          # ожидаем 127.0.0.1:8090
```

Проверить, что HTTPS по-прежнему работает, а прямой 8090 — нет.

Посмотреть и убрать правило файрвола, если оно есть:

```bash
ufw status
ufw delete allow 8090/tcp        # только если правило есть
```

Если порт открывали в панели провайдера (облачный firewall) — закрыть и там.
Проверка с ПК: `curl -m 5 http://80.66.65.119:8090` должен не соединяться.

Отладочный доступ без публикации порта:

```powershell
ssh -L 8090:127.0.0.1:8090 root@mass-spectrim-webinterface.ru
# затем http://localhost:8090
```

## 5. Ссылка из основного интерфейса

В `~/MassSpectrumWeb/.env` добавить адрес каталога и пересобрать:

```env
CATALOG_URL=https://mass-spectrim-webinterface.ru/catalog
```

```bash
cd ~/MassSpectrumWeb
docker compose up -d --build
curl -s http://127.0.0.1:8080/api/health
```

В верхнем меню msweb появится пункт «Каталог». Патч msweb из прошлого шага
(поле `CATALOG_URL`, колонки `raw_*`) должен быть на сервере; если пункта нет —
проверьте, что файлы `app/main.py` и `app/config.py` msweb обновлены.

## 6. Проверки

С сервера:

```bash
curl -s https://mass-spectrim-webinterface.ru/catalog/api/health
curl -s -o /dev/null -w '%{http_code}\n' https://mass-spectrim-webinterface.ru/catalog/           # 401 без пароля
curl -s -u lab:*** -o /dev/null -w '%{http_code}\n' https://mass-spectrim-webinterface.ru/catalog/
curl -s -u lab:*** -o /dev/null -w '%{http_code}\n' https://mass-spectrim-webinterface.ru/catalog/static/style.css
```

С ПК (Windows `curl.exe` иногда падает на TLS — надёжнее Python):

```powershell
python -c "import requests; print(requests.get('https://mass-spectrim-webinterface.ru/catalog/api/health', timeout=15).text)"
```

Что должно быть:

- `/catalog/` — страница «Сводка», ссылки ведут на `/catalog/samples` и т. д.;
- CSS грузится (`/catalog/static/style.css` → 200);
- `/catalog/api/health` открыт без пароля (healthcheck);
- `X-API-Key` работает на `/catalog/api/...`, но не открывает HTML (теперь ключ
  ограничен путями `/api/`);
- `http://…:8090` снаружи недоступен;
- в msweb в меню есть «Каталог».

## 7. Откат

```bash
# nginx
cp -a /root/nginx-backup-<дата_время>/* /etc/nginx/   # или вернуть только нужный файл
nginx -t && systemctl reload nginx

# каталог без префикса
cd ~/CatalogWeb
sed -i 's/^ROOT_PATH=.*/ROOT_PATH=/' .env
docker compose up -d --build
```

Если нужен публичный 8090 на время отладки: `BIND_ADDR=0.0.0.0` в `.env` и
`docker compose up -d`.

## 8. Каталог и msweb: разделение данных

Договорённость на первое время: каталог показывает **все** `.d`, которые есть
в `Main_db` (включая бланки и случайные папки), а msweb — **обработанные
спектры**, собранные по реальным проектам. Это нормальное разделение: у них
разные единицы учёта (съёмка `.d` с `fid` против загруженного CSV формул) и
разный жизненный цикл.

Что это значит практически:

- цифры не обязаны совпадать: 596 съёмок в каталоге ≠ 80 загрузок в msweb;
- связь между ними — `run_id`/`fid_sha256`/`raw_path`, которые msweb хранит
  после загрузки;
- чистить «случайные папки» в каталоге можно позже: фильтр по проектам уже есть
  на странице «Образцы», а статусы (`active`/`needs_review`/`qc_fail`) пришли
  из `Main_db`;
- если понадобится — каталог можно ограничить только реальными проектами
  (скрыть пустые/служебные), это небольшая правка выборки.

## 9. Частые ошибки

| Симптом | Причина и решение |
|---|---|
| В адресе появилось `/catalog/catalog/...` | в `proxy_pass` нет завершающего слэша — nginx не срезает префикс, а uvicorn добавляет его ещё раз |
| `/catalog/` → 404 | контейнер не пересобран/не увидел `ROOT_PATH`: `docker compose exec CatalogWeb printenv ROOT_PATH` |
| Страница открылась, CSS/ссылки без `/catalog` | приложение не знает про префикс (пустой `ROOT_PATH`) — пересобрать контейнер |
| 502 Bad Gateway | контейнер не запущен или упал: `docker compose ps`, `docker compose logs --tail=50` |
| Бесконечный 401 | пароль каталога отличается от пароля msweb — браузер подставляет не тот; логин `WEB_USER` из `~/CatalogWeb/.env` |
| `https://домен:8090` не работает | так и должно быть: TLS висит на 443/nginx, а 8090 — внутренний HTTP |
| certbot не выдаёт сертификат поддомена | DNS ещё не указывает на сервер или закрыт 80: `dig +short catalog…`, `ufw status` |
| API по `https://домен/api/...` → 404 | у каталога путь с префиксом: `https://домен/catalog/api/...` |
| msweb отдаёт старую страницу после пересборки | `Ctrl+F5` |
