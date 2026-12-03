<h1 align="center">Translator</h1>

<p align="center">
  <b>AI Research Workspace</b><br>
  Найдите научные публикации разговором с AI-агентом, изучите их и получите<br>
  переведённый PDF с сохранением структуры и формул — не покидая браузера.
</p>

<p align="center">
  <a href="https://nextjs.org"><img src="https://img.shields.io/badge/Next.js-16-000000?style=flat-square&logo=next.js&logoColor=white" alt="Next.js 16"></a>
  <a href="https://react.dev"><img src="https://img.shields.io/badge/React-19-20232A?style=flat-square&logo=react&logoColor=61DAFB" alt="React 19"></a>
  <a href="https://www.typescriptlang.org"><img src="https://img.shields.io/badge/TypeScript-5-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript 5"></a>
  <a href="https://tailwindcss.com"><img src="https://img.shields.io/badge/Tailwind%20CSS-4-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" alt="Tailwind CSS 4"></a>
  <br>
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12"></a>
  <a href="https://fastapi.tiangolo.com"><img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI 0.115+"></a>
  <a href="https://www.postgresql.org"><img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL 16"></a>
  <a href="https://redis.io"><img src="https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis 7"></a>
  <a href="https://docs.docker.com/compose"><img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose"></a>
</p>

<p align="center">
  <img src="docs/screenshots/02-agent-search.png" alt="Research Agent ищет статьи на arXiv и показывает карточки с релевантностью" width="880">
</p>

---

## Обзор интерфейса

Семь экранов — весь путь «от вопроса до готового PDF» и сравнение результата с оригиналом.

### 1 · Workspace — с чего всё начинается

Запрос на естественном языке, готовые подсказки, история поисков слева.

<p align="center">
  <img src="docs/screenshots/01-home.png" alt="Пустой workspace с подсказками" width="820">
</p>

### 2 · Research Agent ищет на arXiv

Агент (LLM с tool calling) сам формулирует запрос к arXiv, ранжирует результаты и возвращает
карточки статей с оценкой релевантности и краткими пояснениями. Ход работы виден прямо в чате.

<p align="center">
  <img src="docs/screenshots/02-agent-search.png" alt="Чат с агентом: tool-call поиск, карточки статей" width="820">
</p>

### 3 · Карточки и детали статьи

Клик «Открыть» — и справа панель с полными метаданными: аннотация, авторы, категории,
комментарий авторов, бейдж наличия LaTeX-исходников. Отсюда — оригинальный PDF,
страница на arXiv и запуск перевода.

<p align="center">
  <img src="docs/screenshots/03-paper-details.png" alt="Панель деталей статьи с бейджем LaTeX-исходников" width="820">
</p>

### 4 · Настройка перевода и оценка стоимости

Язык, провайдер и модель — на выбор пользователя. Модели загружаются с backend
динамически: контекстное окно, цены за токены, доступность. Перед запуском —
честная оценка стоимости (или «недоступна», если цены не заданы — стоимость никогда не выдумывается).

<p align="center">
  <img src="docs/screenshots/04-translation-form.png" alt="Форма перевода с рассчитанной стоимостью" width="820">
</p>

### 5 · Живой прогресс по этапам

Перевод выполняется фоновым worker-процессом, прогресс транслируется через SSE:
Скачивание → Извлечение → Обработка → Перевод → Генерация PDF → Готово.
В любой момент задачу можно отменить и запустить повторно.

<p align="center">
  <img src="docs/screenshots/05-translation-progress.png" alt="Прогресс перевода: этап скачивания, 2%" width="820">
</p>

### 6 · Готовый переведённый PDF

Скачивайте результат одним кликом. LaTeX-исходники пересобираются в PDF с сохранением
формул; если исходников нет — движок собирает читаемый PDF из оригинала.

<p align="center">
  <img src="docs/screenshots/06-translation-completed.png" alt="Завершённый перевод с кнопкой скачивания PDF" width="820">
</p>

### 7 · Оригинал и LaTeX-перевод — рядом

Статья с LaTeX-исходниками переводится с полным сохранением вёрстки: иллюстрации, формулы
и структура документа переносятся в новый PDF (пример — DataForgeVLA, arXiv 2611.34287):

<table>
  <tr>
    <th align="center">Оригинал (arXiv)</th>
    <th align="center">Перевод — LaTeX-режим</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/07-original-paper.png" alt="Первая страница оригинальной статьи" width="420"></td>
    <td align="center"><img src="docs/screenshots/08-translated-latex.png" alt="Первая страница переведённой статьи: текст на русском, формулы и рисунки сохранены" width="420"></td>
  </tr>
</table>

---

## Что умеет

- **Интеллектуальный поиск** — чат с Research Agent (LLM с tool calling): «Найди статьи про LLM за последние два года» превращается в запрос к arXiv и карточки результатов. Есть и прямой поиск через REST API без LLM (`POST /api/search`).
- **Два режима перевода**:
  - **Mode A (LaTeX)** — скачивание e-print исходников, защита формул и команд, перевод текстовых блоков, пересборка и компиляция нового PDF (latexmk/pdflatex);
  - **Mode B (PDF)** — извлечение текста (PyMuPDF), перевод, генерация нового PDF (WeasyPrint). Если LaTeX-компиляция не удалась, движок автоматически повторяет задачу в PDF-режиме.
- **Выбор модели перевода в UI** — провайдеры и модели с backend, цены и контекстное окно, оценка стоимости и лимит бюджета до запуска.
- **Chunk-based перевод** — глоссарий терминологии, кэш переведённых блоков (Redis), проверка полноты; чанк несёт до 12 блоков за вызов, а потеря маркеров откатывается к переводу половинами.
- **История** — поисковые сессии (с карточками найденных статей), переводы, документы.

## Два независимых AI-контура

Ключевое архитектурное требование: Research Agent и Translation Engine настроиваются,
масштабируются и ломаются независимо друг от друга.

| | Research Agent | Translation Engine |
|---|---|---|
| Задача | Поиск статей, общение с пользователем | Перевод выбранного документа |
| Конфигурация | `RESEARCH_LLM_*` | `TRANSLATION_PROVIDER_*` |
| Выбор модели | Файл .env (администратор) | Пользователь в UI (на каждую задачу) |
| Провайдер | любой OpenAI-compatible | несколько, конфигурируются независимо |
| Ошибка конфигурации | понятная ошибка в чате | провайдер помечен недоступным, 503 при запуске |

Замена модели в одном контуре не требует изменений в другом.

## Быстрый старт

```bash
git clone https://github.com/ydlawqq/Translator.git
cd Translator

cp .env.example .env    # заполните ключи обоих контуров (см. ниже)

docker compose up --build
```

После запуска:

| Что | Где |
|---|---|
| WebUI | http://localhost:3000 |
| API + Swagger | http://localhost:8000/docs |
| Health check | http://localhost:8000/api/health |

Compose поднимает 5 сервисов: `postgres`, `redis`, `backend` (FastAPI :8000), `worker` (фоновые переводы) и `frontend` (Next.js :3000, проксирует `/api/*`). Остановка: `docker compose down` (данные сохраняются; полный сброс — `docker compose down -v`).

## Настройка .env

Оба контура настраиваются независимо — можно включить только те, что используете.

**Research Agent** — любой OpenAI-compatible endpoint:

```env
RESEARCH_LLM_MODEL=gpt-4o-mini            # модель с поддержкой tool calling
RESEARCH_LLM_API_KEY=sk-...
RESEARCH_LLM_BASE_URL=https://api.openai.com/v1
```

Подойдёт OpenAI, OpenRouter, DeepSeek, vLLM, LM Studio и т.д. Если контур не настроен — чат вернёт понятную ошибку с подсказкой, а прямой поиск продолжит работать.

**Провайдеры перевода** — перечислите id и настройте каждый:

```env
TRANSLATION_PROVIDERS=openai

TRANSLATION_PROVIDER_OPENAI_NAME=OpenAI
TRANSLATION_PROVIDER_OPENAI_API_KEY=sk-...
TRANSLATION_PROVIDER_OPENAI_BASE_URL=https://api.openai.com/v1
# необязательно — список моделей (иначе подтянется через /models):
# TRANSLATION_PROVIDER_OPENAI_MODELS=gpt-4o-mini,gpt-4o
# необязательно — цены USD за 1M токенов (input:output), для оценки стоимости:
# TRANSLATION_PROVIDER_OPENAI_PRICES=gpt-4o-mini:0.15:0.60
# необязательно — дополнительные поля тела запроса (JSON-объект); для GLM отключает фазу размышлений и сильно ускоряет перевод:
# TRANSLATION_PROVIDER_OPENAI_EXTRA_BODY='{"thinking":{"type":"disabled"}}'
```

Несколько провайдеров: `TRANSLATION_PROVIDERS=openai,deepseek` + блоки `TRANSLATION_PROVIDER_DEEPSEEK_*`. Цены указывайте вручную — если их нет, UI честно покажет «оценка недоступна».

**Прочее**: `DATABASE_URL`, `REDIS_URL` (в Docker значения по умолчанию подходят), `STORAGE_TYPE=local` + `STORAGE_PATH=/data/storage`, `TRANSLATION_CONCURRENCY` (параллельные LLM-вызовы одной задачи перевода, по умолчанию 4). API-ключи живут только на backend и никогда не передаются во frontend.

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

## Технологии

| Слой | Стек |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript, Tailwind CSS 4, shadcn/ui, react-markdown |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), httpx |
| БД / очередь | PostgreSQL 16, Redis 7 (задачи, pub/sub для SSE, кэш переводов) |
| Документы | PyMuPDF, pylatexenc, WeasyPrint, TeX Live / latexmk |
| LLM | любые OpenAI-compatible endpoints |


## Тесты

Backend (unit + API, внешние сервисы мокируются, детерминированно):

```bash
cd backend && python -m pytest -q
```

Frontend (typecheck + lint + production build):

```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
```

## Возможные проблемы

| Проблема | Решение |
|---|---|
| В чате «Research Agent не настроен» | Заполните `RESEARCH_LLM_MODEL/API_KEY/BASE_URL` в `.env`, затем `docker compose up -d backend worker` |
| Список моделей перевода пуст / провайдер недоступен | Проверьте id в `TRANSLATION_PROVIDERS` и блок `TRANSLATION_PROVIDER_<ID>_*`; диагноз: `GET /api/translation/providers` (поле `message`) |
| «Оценка стоимости недоступна» | Цены не заданы в `TRANSLATION_PROVIDER_<ID>_PRICES` — это нормально, стоимость не выдумывается |
| Ошибка компиляции LaTeX | Статья использует редкие пакеты — движок автоматически повторит перевод в PDF-режиме; при необходимости выберите режим «Из PDF» вручную |
| Перевод упал из-за лимитов API (429/402) | Задача получит понятную ошибку провайдера. Пополните баланс и нажмите «Повторить» — уже переведённые блоки возьмутся из кэша |
| Перевод «завис» после перезапуска/падения воркера | При следующем старте worker пометит такие задачи `failed` («Interrupted by worker restart; please retry») — нажмите «Повторить» |
| Кнопка отмены | Отмена применяется мгновенно: статус `cancelled` фиксируется сразу, активный LLM-запрос прерывается в пределах ~0.2 с |
| 502 при скачивании PDF с arXiv | arXiv временно недоступен или лимитирует — повторите позже; backend соблюдает паузы между запросами |
| Health check backend падает при `up` | `docker compose logs backend` — чаще всего недоступен postgres/redis |
| Порт занят | Смените маппинг в `docker-compose.yml` (например, `"3001:3000"`) и `FRONTEND_URL` |
| Забыли `.env` | `cp .env.example .env`, заполните ключи, `docker compose up -d --force-recreate backend worker frontend` |

## Структура проекта

```
Translator/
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
├── docs/
│   ├── API_CONTRACTS.md    # контракт API (источник правды для frontend/backend)
│   └── screenshots/        # скриншоты интерфейса
├── docker-compose.yml
└── .env.example
```
