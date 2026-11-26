# Transtalor — AI Research Paper Search & Translation Platform

Платформа для поиска, просмотра, перевода и скачивания научных публикаций с [arXiv.org](https://arxiv.org). Приложение представляет собой **AI Research Workspace**: пользователь общается с интеллектуальным Research Agent'ом на естественном языке, находит статьи, скачивает оригинальные PDF и запускает перевод статьей на выбранный язык с **самостоятельным выбором модели перевода**.

## Возможности

- **Интеллектуальный поиск**: чат с Research Agent (LLM с tool calling), понимание естественно-языковых запросов («Найди статьи про LLM за последние два года»), формирование запросов к arXiv API, ранжирование и краткие объяснения.
- **Прямой поиск** через REST API без LLM (POST /api/search).
- **Просмотр публикаций**: карточки статей с метаданными (название, авторы, дата, категория, abstract, arXiv ID, оценка релевантности), панель с полной информацией.
- **Скачивание оригинальных PDF** с arXiv (через backend с кэшированием).
- **Перевод научных статей** с сохранением структуры, формул и терминологии:
  - **Mode A (LaTeX)**: если у статьи есть исходники e-print — скачивание, распаковка, защита формул/команд, перевод текстовых блоков, пересборка и компиляция нового PDF (pdflatex/latexmk).
  - **Mode B (PDF)**: если исходников нет — извлечение текста из PDF (PyMuPDF), перевод, генерация нового читаемого PDF (WeasyPrint).
- **Два независимых AI-контура**: Research Agent и Translation Engine имеют раздельные конфигурации, раздельные модели, раздельные механизмы вызова LLM и раздельную обработку ошибок (см. раздел «Архитектура»).
- **Выбор модели перевода в UI**: провайдеры и модели загружаются динамически с backend; отображаются название, описание, контекстное окно, доступность и цена (если известна). Оценка стоимости перевода до запуска. Ограничение бюджета на задачу.
- **Chunk-based translation** с глоссарием, кэшированием переведённых блоков и проверкой полноты.
- **Фоновые задачи**: перевод выполняется отдельным worker-процессом; прогресс транслируется в UI через SSE (Downloading → Extracting → Processing → Translating → Generating PDF → Completed) с отменой и повторным запуском.
- **История** поисковых сессий, переводов и документов.

## Архитектура

```
┌─────────────────────┐        ┌──────────────────────────────────────────────┐
│  Frontend (Next.js) │ /api/* │                Backend (FastAPI)              │
│  React + TS +       ├────────┤  ┌────────────┐   ┌─────────────────────────┐  │
│  Tailwind + shadcn  │  proxy │  │ Research   │   │ Translation Engine      │  │
│                     │        │  │ Agent      │   │ (providers, chunking,   │  │
│  • Chat workspace   │        │  │ (LLM loop  │   │  LaTeX/PDF pipeline,    │  │
│  • Sidebar          │        │  │  + tools)  │   │  PDF generation)        │  │
│  • Details panel    │        │  └─────┬──────┘   └───────────┬────────────┘  │
│  • Translation UI   │        │        │ конфиг RESEARCH_LLM_* │ конфиг       │
└─────────────────────┘        │  ┌─────┴──────────────────────┴────────────┐  │
                               │  │        arXiv API client                 │  │
                               │  └────────────────────────────────────────┘  │
                               │        PostgreSQL      Redis (очередь задач, │
                               │        (метаданные,   pub/sub прогресс,      │
                               │         история)      кэш переводов)         │
                               │                    Storage (PDF/исходники)   │
                               └──────────────────────────────────────────────┘
                                          Worker (фоновые переводы)
```

**Два независимых AI-контура** (ключевое архитектурное требование):

| | Research Agent | Translation Engine |
|---|---|---|
| Задача | Поиск статей, общение с пользователем | Перевод выбранного документа |
| Конфигурация | `RESEARCH_LLM_*` | `TRANSLATION_PROVIDER_*` |
| Выбор модели | Файл .env (администратор) | Пользователь в UI (на каждую задачу) |
| Провайдер | любой OpenAI-compatible | несколько, конфигурируются независимо |
| Ошибка конфигурации | понятная ошибка в чате | провайдер/модель видна недоступной, 503 при запуске |

Замена модели в одном контуре не требует изменений в другом.

## Технологии

- **Frontend**: Next.js 16, React 19, TypeScript, Tailwind CSS 4, shadcn/ui, react-markdown
- **Backend**: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), httpx
- **БД**: PostgreSQL 16 (метаданные, история; документы — в файловом хранилище)
- **Очередь/события**: Redis 7 (очередь задач, pub/sub для SSE-прогресса, кэш переведённых блоков)
- **Обработка документов**: PyMuPDF (извлечение текста из PDF), pylatexenc (сегментация LaTeX), WeasyPrint (генерация PDF), TeX Live/latexmk (компиляция LaTeX)
- **LLM**: любые OpenAI-compatible endpoints (OpenAI, OpenRouter, DeepSeek, vLLM, LM Studio, ...)

## Требования к системе

- Docker и Docker Compose (проверено на Docker Compose v2+ / podman-compose)
- ~6 ГБ свободного места (образ backend содержит TeX Live)
- Опционально для запуска без Docker: Node.js 22+, Python 3.12+ с зависимостями, PostgreSQL, Redis, TeX Live (для LaTeX-режима перевода)

## Установка

```bash
git clone <repository-url>
cd <project-directory>

cp .env.example .env

docker compose up --build
```

После запуска:
- **WebUI**: http://localhost:3000
- **API и документация (Swagger)**: http://localhost:8000/docs
- Проверка работоспособности: http://localhost:8000/api/health

## Настройка .env

Минимально нужно заполнить **оба AI-контура** — они настраиваются независимо (можно настроить только те интеграции, которые используете):

### Research Agent (контур поиска)

```env
RESEARCH_LLM_MODEL=gpt-4o-mini            # модель с поддержкой tool calling
RESEARCH_LLM_API_KEY=sk-...
RESEARCH_LLM_BASE_URL=https://api.openai.com/v1
```

Подойдёт любой OpenAI-compatible endpoint: OpenAI (`https://api.openai.com/v1`), OpenRouter (`https://openrouter.ai/api/v1`), DeepSeek (`https://api.deepseek.com/v1`) и т.д. Если контур не настроен — поиск через чат вернёт понятную ошибку с подсказкой (прямой поиск /api/search продолжит работать).

### Провайдеры перевода (контур перевода)

Перечислите id провайдеров и настройте каждый (id может содержать латиницу, цифры, `-`, `_`):

```env
TRANSLATION_PROVIDERS=openai

TRANSLATION_PROVIDER_OPENAI_NAME=OpenAI
TRANSLATION_PROVIDER_OPENAI_API_KEY=sk-...
TRANSLATION_PROVIDER_OPENAI_BASE_URL=https://api.openai.com/v1
# необязательно — список моделей (если не указан, подтягивается автоматически через /models):
# TRANSLATION_PROVIDER_OPENAI_MODELS=gpt-4o-mini,gpt-4o
# необязательно — цены в USD за 1M токенов (input:output), для оценки стоимости:
# TRANSLATION_PROVIDER_OPENAI_PRICES=gpt-4o-mini:0.15:0.60
```

Можно добавить несколько провайдеров: `TRANSLATION_PROVIDERS=openai,deepseek` + блоки `TRANSLATION_PROVIDER_DEEPSEEK_*`. **Цены указывайте вручную** — если цены не заданы, UI покажет «оценка недоступна» (стоимость никогда не выдумывается).

### Прочее

- `DATABASE_URL`, `REDIS_URL` — в docker compose значения по умолчанию подходят; при локальном запуске вне Docker замените хосты `postgres`/`redis` на `localhost`.
- `STORAGE_TYPE=local` + `STORAGE_PATH=/data/storage` — файловое хранилище (S3 зарезервирован для production, в MVP недоступен).
- API-ключи хранятся только на backend и никогда не передаются во frontend.

## Запуск через Docker Compose

```bash
docker compose up --build      # поднимает postgres, redis, backend, worker, frontend
```

Компоненты и health checks:
- `postgres` — БД (volume `postgres_data`)
- `redis` — очередь/кэш
- `backend` — FastAPI API, порт 8000 (volume `storage_data` для документов)
- `worker` — фоновые переводы (тот же образ, команда `python -m app.worker.run`)
- `frontend` — Next.js, порт 3000, проксирует `/api/*` на backend

Остановить: `docker compose down` (данные сохранятся; полностью сбросить: `docker compose down -v`).

## Запуск frontend и backend отдельно (разработка)

Backend (нужны PostgreSQL и Redis, см. `.env`):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Worker (второй терминал, то же окружение):

```bash
cd backend
python -m app.worker.run
```

Frontend (проксирует /api на http://localhost:8000):

```bash
cd frontend
npm install
npm run dev
```

## Пример поиска статьи

1. Откройте http://localhost:3000.
2. Введите в чат: **«Найди статьи про применение Transformers в медицине»**.
3. Agent сформулирует запрос к arXiv, выполнит поиск и вернёт карточки статей с релевантностью и пояснениями.
4. Нажмите **«Открыть»** на карточке — справа откроется панель с полной информацией.
5. Кнопки: **«Оригинал на arXiv»** (страница статьи), **«Скачать PDF»** (оригинальный PDF), **«Перевести»**.

## Пример запуска перевода

1. В панели статьи нажмите **«Перевести»**.
2. Выберите язык (например, «Русский»), провайдера и модель (список — с backend; покажутся цена за токены и контекстное окно, если известны).
3. Нажмите **«Оценить стоимость»** — backend скачает документ и посчитает ориентировочную стоимость (или сообщит, что оценка недоступна).
4. При желании задайте лимит бюджета (USD) и режим: «Авто» (предпочитает LaTeX-исходники, при их отсутствии — PDF), «Из исходников LaTeX», «Из PDF».
5. Нажмите **«Перевести»**. Прогресс отображается по этапам: Скачивание документа → Извлечение содержимого → Обработка → Перевод → Генерация PDF → Готово. Доступны отмена и повторный запуск.
6. По завершении нажмите **«Скачать PDF»** — готовый переведённый документ.

## Скачивание результата

- Через UI: кнопка «Скачать PDF» в панели прогресса/истории переводов.
- Через API: `GET /api/translations/{task_id}/download` (файл доступен после статуса `completed`).

## Запуск тестов

Backend (unit + API тесты, без внешних сервисов — всё мокируется):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # или используйте имеющееся окружение
pip install -r requirements.txt
python -m pytest -q
```

Frontend (typecheck + lint + production build):

```bash
cd frontend
npm install
npx tsc --noEmit
npm run lint
npm run build
```

## Решение распространённых проблем

| Проблема | Решение |
|---|---|
| В чате ошибка «Research Agent не настроен» | Заполните `RESEARCH_LLM_MODEL`, `RESEARCH_LLM_API_KEY`, `RESEARCH_LLM_BASE_URL` в `.env` и перезапустите `docker compose up -d backend worker` |
| В списке моделей перевода пусто / провайдер недоступен | Проверьте `TRANSLATION_PROVIDERS` содержит id, и для id заданы `TRANSLATION_PROVIDER_<ID>_API_KEY` и `..._BASE_URL`; см. http://localhost:8000/api/translation/providers (поле `message`) |
| «Оценка стоимости недоступна» | Цены не заданы в `TRANSLATION_PROVIDER_<ID>_PRICES` — это нормально, стоимость не выдумывается |
| Перевод завершился ошибкой компиляции LaTeX | Статья использует редкие пакеты. Движок автоматически повторит перевод в PDF-режиме; если и это не удалось — выберите режим «Из PDF» |
| 502 при скачивании PDF с arXiv | arXiv временно недоступен или лимитирует запросы — подождите и повторите; backend соблюдает паузы между запросами |
| `docker compose up` падает на health check backend | Смотрите логи: `docker compose logs backend`; чаще всего — недоступен postgres/redis |
| Порт занят | Измените маппинг в `docker-compose.yml` (например, `"3001:3000"`) и `FRONTEND_URL` |
| Забыли .env | `cp .env.example .env`, заполните ключи, `docker compose up -d --force-recreate backend worker frontend` |

## Структура проекта

```
Transtalor/
├── backend/            # FastAPI: API, Research Agent, Translation Engine, worker
│   ├── app/
│   │   ├── api/        # маршруты (search, papers, agent, translation, history, settings)
│   │   ├── arxiv/      # клиент arXiv API
│   │   ├── research_agent/  # контур №1: LLM-агент с инструментами
│   │   ├── translation/     # контур №2: провайдеры + движок перевода
│   │   ├── processing/ # LaTeX-сегментация/сборка, PDF-извлечение/генерация
│   │   ├── llm/        # универсальный OpenAI-compatible клиент (низкоуровневый)
│   │   ├── db/         # SQLAlchemy-модели (PostgreSQL)
│   │   └── worker/     # фоновый worker: очередь Redis, обработчики задач
│   └── tests/          # pytest
├── frontend/           # Next.js: WebUI
├── docs/API_CONTRACTS.md  # контракт API (источник правды для frontend/backend)
├── docker-compose.yml
└── .env.example
```
