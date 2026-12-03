# Translator API Contracts (v1)

Единый источник правды для frontend и backend. Pydantic-схемы: `backend/app/schemas/`.
Любое изменение контракта согласовывается с главным агентом.

- Base URL backend: `http://localhost:8000` (dev), в Docker — `http://backend:8000` (внутренний).
- Frontend проксирует `/api/*` на backend через Next.js rewrites (`next.config.ts`, env `BACKEND_URL`), поэтому клиент ходит на свой origin.
- Все ответы об ошибках: `{"detail": "<message>"}` с соответствующим HTTP-кодом.
- Время — ISO 8601 UTC.

## SSE-стриминг

Оба стриминга используют `text/event-stream`, формат:
```
event: <event_name>
data: <json>

```
(пустая строка завершает событие; JSON в одну строку)

---

## System

### GET /api/health → `HealthResponse`
```json
{"status":"ok","app":"Translator","version":"0.1.0","research_agent_configured":false,"translation_providers":["openai"],"database":true}
```

---

## Search (прямой поиск без LLM)

### POST /api/search
Body (`SearchRequest`):
```json
{"query":"transformer medical imaging","filters":{"categories":["cs.CV","cs.AI"],"date_from":"2024-01-01T00:00:00Z","date_to":null,"authors":[],"max_results":10,"sort_by":"relevance"},"page":0}
```
→ 200 `SearchResponse`:
```json
{"search_id":"<uuid>","query":"...","filters":{...},"papers":[PaperSchema],"total":42,"page":0,"created_at":"..."}
```
`PaperSchema`: `{arxiv_id, title, authors[], abstract, published, updated, categories[], primary_category, pdf_url, abs_url, comment, version, relevance_score}`. `relevance_score` — 0..1 (эвристика backend), присутствует только в результатах поиска.

### GET /api/search/{search_id} → 200 `SearchResponse` | 404

---

## Papers

### GET /api/papers/{arxiv_id} → 200 `PaperSchema` (+`has_source: bool|null`), 404
`arxiv_id` может содержать версию (`2401.12345v2`) или нет (`2401.12345`) — backend нормализует.

### GET /api/papers/{arxiv_id}/pdf → 200 `application/pdf` (file stream), 404/502
Проксирует оригинальный PDF с arXiv (кэшируется в storage). Frontend открывает в новой вкладке / качает через `<a href download>`.

---

## Research Agent (чат, SSE)

### POST /api/agent/chat  (Accept: text/event-stream)
Body (`AgentChatRequest`): `{"session_id": "<uuid>|null", "message": "Найди статьи про LLM", "fast": false}` — `fast: true` отключает фазу размышлений thinking-моделей (`thinking: {type: disabled}`), где провайдер её поддерживает.

SSE-события (по порядку):
- `event: session` `data: {"session_id":"...","title":"..."}` — первым событием (новая или существующая сессия).
- `event: reasoning` `data: {"content":"фрагмент размышлений"}` — стриминг reasoning-токенов thinking-моделей (GLM и т.п.); эфемерные, в историю сессии не сохраняются (UI: раскрываемый блок «Размышления», автосворачивается при появлении текста).
- `event: delta` `data: {"content":"фрагмент текста"}` — стриминг текста ассистента.
- `event: tool` `data: {"tool":"search_arxiv","status":"running|done","detail":"..."}` — статус инструмента.
- `event: results` `data: {"papers":[PaperSchema],"query":"...","total":N}` — найденные статьи (рендерить карточки).
- `event: done` `data: {"session_id":"...","message_id":"..."}` — конец ответа.
- `event: error` `data: {"code":"research_agent_not_configured|provider_error|timeout","message":"...","hint":"..."}` — затем стрим закрывается. `research_agent_not_configured` = 200 SSE c error-событием (HTTP 200; сообщение подсказывает настроить RESEARCH_LLM_*).

### GET /api/agent/sessions → 200 `{"sessions":[{session_id,title,created_at,updated_at,message_count}]}`
### GET /api/agent/sessions/{session_id} → 200 `{"session_id","title","created_at","updated_at","messages":[{id,role,content,created_at}]}` | 404
Роли: `user | assistant | tool` (tool = служебное сообщение о вызове инструмента).

---

## Translation: providers / models / languages / estimate

### GET /api/translation/providers → `{"providers":[{"id":"openai","name":"OpenAI","available":true,"models_count":12,"message":null}]}`
`available=false` + `message` если ключ не настроен.

### GET /api/translation/models?provider_id=openai → `{"models":[ModelInfo]}` (без параметра — все провайдеры)
`ModelInfo`: `{model_id:"openai/gpt-4o-mini", provider_id:"openai", display_name:"gpt-4o-mini", description:null, context_window:128000, available:true, pricing:{input_per_1m:0.15,output_per_1m:0.6,currency:"USD"}|null, message:null}`
`model_id` — всегда composite `"<provider_id>/<model>"`. `pricing=null` → стоимость неизвестна (показывать «оценка недоступна»).

### GET /api/translation/models/{model_id} → `ModelInfo` | 404 (`model_id` URL-encoded, содержит `/`)
### GET /api/translation/languages → `{"languages":[{"code":"ru","name":"Русский"},...]}`

### POST /api/translation/estimate-cost
Body: `{"model_id":"openai/gpt-4o-mini","arxiv_id":"2401.12345","target_language":"ru"}`
→ 200 `EstimateCostResponse`:
```json
{"model_id":"...","arxiv_id":"...","estimated_input_tokens":18000,"estimated_output_tokens":20000,"estimated_cost":0.033,"currency":"USD","cost_estimation_available":true,"message":null}
```
`cost_estimation_available=false` + `message` («цены не заданы», «модель недоступна» и т.п.). Токены оцениваются по документу (скачивание с кэшем).

---

## Translation: задачи

### POST /api/translations
Body (`TranslationCreateRequest`):
```json
{"arxiv_id":"2401.12345","target_language":"ru","model_id":"openai/gpt-4o-mini","settings":{"mode":"auto","chunk_char_limit":6000,"keep_glossary":true,"max_blocks_per_call":12},"budget_limit_usd":0.5}
```
→ 202 `{"task_id":"<uuid>","status":"queued","detail":null}`
Ошибки: 400 (параметры), 404 (статья), 409 (уже есть активная задача для пары статья+язык — необязательно), 503 (провайдер не настроен/модель недоступна).
`max_blocks_per_call` — сколько замаскированных блоков уходит в один LLM-вызов (ограничен `chunk_char_limit`); чанк из нескольких блоков, потерявший маркеры даже после строгого ретрая, переводится половинами рекурсивно.

### GET /api/translations → `{"translations":[TranslationTaskResponse]}`
### GET /api/translations/{task_id} → `TranslationTaskResponse` | 404
```json
{"task_id":"...","arxiv_id":"...","paper_title":"...","target_language":"ru","model_id":"openai/gpt-4o-mini","status":"translating","status_message":"Блок 12/30","progress_percent":45,"created_at":"...","updated_at":"...","started_at":"...","finished_at":null,"estimated_cost":0.033,"actual_cost":null,"tokens_used":{"prompt_tokens":0,"completion_tokens":0},"result":null,"error":null,"settings":{...}}
```
`status`: `queued → downloading → extracting → processing → translating → generating_pdf → completed | failed | cancelled`.
`result` при completed: `{"download_url":"/api/translations/<task_id>/download","file_size":123456,"pages":24,"mode":"latex|pdf"}`.

### GET /api/translations/{task_id}/events  (SSE)
Событие `status`: `data: {task_id,status,progress_percent,status_message}` при каждом изменении статуса/прогресса.
События `done` (терминальный статус достигнут) и `error` — стрим завершается. Первое событие — текущий снапшот статуса.

### POST /api/translations/{task_id}/cancel → 200 `{"task_id":"...","status":"cancelled","detail":null}`
Отмена немедленная: статус `cancelled` фиксируется в БД в момент запроса (UI переключается сразу), worker прекращает обработку в пределах ~0.2 c (активный LLM-вызов прерывается). 409, если задача уже в терминальном статусе. Задачи, осиротевшие после рестарта/падения worker, помечаются `failed` («Interrupted by worker restart; please retry») при следующем старте worker.

### POST /api/translations/{task_id}/retry → 202 `{"task_id":"<new_task_id>","status":"queued","detail":null}`
Создаёт НОВУЮ задачу с теми же параметрами (старая остаётся в истории).

### GET /api/translations/{task_id}/download → 200 `application/pdf` | 404 (если не completed)

---

## History & Settings

### GET /api/history?limit=50 → `{"items":[{"item_id":"search:<uuid>","type":"search","title":"...","status":null,"created_at":"...","updated_at":null}, {"item_id":"translation:<uuid>","type":"translation","title":"...","status":"completed",...}]}`
Сортировка по дате убыв. `status` для translations — текущий статус задачи.

### DELETE /api/history/{item_id} → 204 | 404 (`item_id` = `search:<uuid>` | `translation:<uuid>`)

### GET /api/settings → `{"settings":{"default_target_language":null,"default_translation_model":null}}`
### PUT /api/settings (body: UserSettingsSchema) → 200 обновлённый объект.
Значение `default_translation_model` проставляется только после явного выбора пользователя в UI.

---

## Ошибки конфигурации AI-контуров (важно)

- Research Agent без RESEARCH_LLM_*: чат отвечает error-событием `research_agent_not_configured` с подсказкой. Прямой поиск /api/search продолжает работать.
- Translation: провайдеры без ключей видны в списке с `available=false`; POST /api/translations для недоступной модели → 503 с понятным сообщением. Никаких фиктивных переводов и автопереключений на другую модель.

## Константы

- Поддерживаемые языки перевода: ru, en, de, fr, es, it, pt, zh, ja, ko (см. `SUPPORTED_LANGUAGES`).
- Лимиты: max_results ≤ 50, message ≤ 4000 симв., budget_limit_usd > 0, chunk_char_limit 500..24000.
