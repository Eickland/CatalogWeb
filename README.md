# CatalogWeb — каталог образцов и съёмок масс-спектров

Сервис для VPS: отдаёт реестр проектов, образцов, бланков и съёмок из `Main_db`,
не храня сырьё. На VPS попадают только метаданные (мегабайты), `.d` остаются
в `Main_db` на рабочем компьютере.

```
Main_db/index/catalog.sqlite ──seed──▶ CatalogWeb/data/catalog.sqlite
                                              │
                    браузер / msweb / скрипты ◀┘  (HTML + JSON API)
```

## Состав

```
CatalogWeb/
  app/
    main.py        FastAPI: страницы и API
    models.py      project / sample / run / file_object / file_location / alias
    db.py          SQLAlchemy, SQLite или PostgreSQL
    config.py      DATA_PATH, DATABASE_URL, API_KEY, WEB_PASSWORD
    templates/     HTML-страницы
    static/        стили
  scripts/seed_from_catalog.py   импорт существующего каталога
  data/            catalog.sqlite (том контейнера)
  Dockerfile, docker-compose.yml, .env.example
```

## Быстрый старт локально

```bash
python -m pip install -r requirements.txt
python scripts/seed_from_catalog.py \
    --source D:/lab/Main_db/index/catalog.sqlite \
    --target data/catalog.sqlite
DATA_PATH=./data uvicorn app.main:app --port 8090
```

Открыть `http://127.0.0.1:8090`. Без `WEB_PASSWORD` интерфейс открыт — только для локальной сети.

## Запуск в Docker

```bash
cp .env.example .env      # задать API_KEY и WEB_PASSWORD
docker compose up -d --build
```

Данные — в `./data` (том). Обновление: `git pull && docker compose up -d --build`.

По умолчанию порт публикуется только на `127.0.0.1` (`BIND_ADDR`) — каталог
предполагается за HTTPS-прокси. Для быстрой отладки без прокси можно поставить
`BIND_ADDR=0.0.0.0`, но пароль и ключ пойдут открытым текстом.

## Развёртывание на VPS

1. Скопировать проект на сервер (git или `scp -r`).
2. `cp .env.example .env`, задать `API_KEY`, `WEB_PASSWORD`.
3. `docker compose up -d --build`.
4. Залить существующий каталог: скопировать `catalog.sqlite` с рабочего компьютера
   в `data/catalog.sqlite` и перезапустить контейнер **или** выполнить внутри:

```bash
docker compose exec catalog python scripts/seed_from_catalog.py \
    --source /data/upload/catalog.sqlite --target /data/catalog.sqlite
```

5. Поставить HTTPS-прокси (nginx/certbot или Caddy) перед контейнером: пароль и
   ключ по HTTP идут открытым текстом. Каталог умеет жить и на отдельном
   домене/поддомене, и по пути вида `/catalog/` на общем домене — см.
   [docs/https.md](docs/https.md) и готовые конфиги в `deploy/`.

При публикации по пути (`https://домен/catalog/`) задайте `ROOT_PATH=/catalog`:
nginx срезает префикс и проксирует на контейнер, а контейнер запускается с
`uvicorn --root-path /catalog`, поэтому ссылки и `/static` генерируются уже с
префиксом. При отдельном домене/поддомене `ROOT_PATH` пуст.

## API

| Метод | Путь | Что отдаёт |
|---|---|---|
| GET | `/api/health` | статус, число образцов и съёмок (без пароля) |
| GET | `/api/stats` | сводка по типам, статусам, проектам |
| GET | `/api/projects` | проекты со счётчиками |
| GET | `/api/samples?q=&project=&kind=&status=&limit=&offset=` | список образцов |
| GET | `/api/samples/{sample_id}` | образец + съёмки + локации |
| GET | `/api/runs/{run_id}` | съёмка, `fid`, файлы, локации |
| GET | `/api/runs/{run_id}/path` | основной путь к `.d` (для резолвера) |
| GET | `/api/search?q=` | образцы и съёмки по шифру, `run_id`, `fid` |

Доступ: HTTP Basic (`WEB_USER`/`WEB_PASSWORD`) или заголовок `X-API-Key`.
Ключ действует только на пути `/api/` и HTML-интерфейс не открывает.
`/api/health` открыт для healthcheck. При публикации по пути (`ROOT_PATH=/catalog`)
адреса API выглядят как `https://домен/catalog/api/...`.

## Переменные окружения

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `DATA_PATH` | `./data` | каталог с `catalog.sqlite` |
| `DATABASE_URL` | SQLite в `DATA_PATH` | можно указать PostgreSQL |
| `WEB_USER` / `WEB_PASSWORD` | `lab` / пусто | HTTP Basic; пустой пароль — интерфейс открыт |
| `API_KEY` | пусто | заголовок `X-API-Key` для `/api/` |
| `PORT` | `8090` | порт на хосте |
| `BIND_ADDR` | `127.0.0.1` | адрес публикации порта (`0.0.0.0` — наружу, для отладки) |
| `ROOT_PATH` | пусто | префикс за прокси, например `/catalog` |

## Тесты

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Связь с MassSpectrumWeb (вариант B + A)

1. CatalogWeb — источник истины по образцам и съёмкам (`run_id`, `fid_sha256`).
2. В msweb добавляются поля связи:

```sql
ALTER TABLE spectra ADD COLUMN raw_run_id TEXT;
ALTER TABLE spectra ADD COLUMN raw_fid_sha256 TEXT;
ALTER TABLE spectra ADD COLUMN raw_sample_id TEXT;
ALTER TABLE spectra ADD COLUMN raw_node TEXT DEFAULT 'home-pc';
CREATE INDEX ix_spectra_raw_run ON spectra(raw_run_id);
```

3. `upload_results.py` передаёт `run_id` и `fid_sha256` вместе с CSV формул.
4. Страница пробы в msweb показывает `run_id` и запрашивает путь у
   `GET /api/runs/{run_id}/path`.

Сырьё при этом не копируется на VPS: CatalogWeb хранит только путь и узел.

## Резервная копия

- SQLite: `sqlite3 data/catalog.sqlite ".backup backup.sqlite"`.
- Каталог восстановим из `Main_db/index/catalog.sqlite` и `manifest.csv`,
  поэтому критичных данных в нём нет — только удобство доступа.

## PostgreSQL

```env
DATABASE_URL=postgresql+psycopg://catalog:пароль@db:5432/catalog
```

Схема создаётся автоматически при старте. Для 2 ГБ RAM достаточно
`shared_buffers=256MB`; сервис и БД укладываются в ~400 МБ.
