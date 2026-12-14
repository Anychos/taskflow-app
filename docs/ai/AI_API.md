# REST API TaskFlow AI

Префикс маршрутов `/api/v1/ai`. Схемы и коды ответа доступны в [Swagger UI](http://127.0.0.1:8000/docs). Для входа нужен разрешённый Origin. Для записи сохраните cookie сессии и передайте `X-CSRF-Token`.

| Возможность | Маршруты под префиксом |
| --- | --- |
| Доступность и провайдеры | `GET /availability`, `GET /health`, `GET /providers/models` |
| База знаний | `GET/POST /documents`, `GET/PATCH/DELETE /documents/{id}`, `POST /documents/upload`, `GET/POST /documents/{id}/versions` |
| Индексация | `POST /documents/{id}/index`, `POST /indexes/rebuild`, `GET /indexes`, `GET /indexes/{id}`, `GET /indexing-jobs/{id}` |
| Чат и поиск | `POST /chat`, `POST /retrieve`, `GET/POST /conversations`, `GET/DELETE /conversations/{id}` |
| Настройки и запуски | `GET/POST /configurations`, `GET/PATCH /configurations/{id}`, `GET /runs`, `GET /runs/{id}`, `GET /runs/{id}/debug` |
| AI Lab | `GET /lab/profiles`, `POST /lab/profiles/{id}/activate`, `POST /lab/reset` |

```powershell
$api = 'http://127.0.0.1:8000/api/v1'
$account = Get-Content .\ai-artifacts\lab-accounts.json -Raw | ConvertFrom-Json
$login = @{ email = 'ai.admin@example.com'; password = $account.'ai.admin@example.com' } | ConvertTo-Json
Invoke-RestMethod "$api/auth/login" -Method Post -Headers @{ Origin = 'http://127.0.0.1:8000' } -Body $login -ContentType 'application/json' -SessionVariable tfSession
$csrf = (Invoke-RestMethod "$api/auth/csrf" -WebSession $tfSession).csrf_token
$inputBody = @{ question = 'Каков SLA первичной реакции на критический инцидент?'; mode = 'rag'; include_debug = $true }
$answer = Invoke-RestMethod "$api/ai/chat" -Method Post -WebSession $tfSession -Headers @{ 'X-CSRF-Token' = $csrf } -ContentType 'application/json; charset=utf-8' -Body ($inputBody | ConvertTo-Json)
$answer | ConvertTo-Json -Depth 20
```

Пример основных полей успешного запроса после технической валидации.

```json
{
  "run_id": "aa190fbf-b446-4cc7-9e57-906eb536d650",
  "status": "answered",
  "mode": "rag",
  "answer": "Первичная реакция требуется в течение одного часа.",
  "model_id": "gemma-4-e4b-it",
  "embedding_model_id": "text-embedding-bge-m3",
  "validation_errors": []
}
```

- Передайте `configuration_id`, чтобы повторить запрос с той же версией параметров. Передайте `conversation_id`, чтобы сохранить сообщения. Вызов без него сохраняет техническую запись запуска и не добавляет сообщения в диалог.
- Для `/retrieve` используйте `question`, `configuration_id` и при необходимости `filters` с полями `category`, `document_code`, `version` или `metadata`. Поле `score_type` определяет шкалу. Права QA или администратора позволяют явно искать архивные версии через `filters.status=ARCHIVED`.
- Форма загрузки использует `multipart/form-data`, поле `file` и строку `document` с JSON метаданных. Запрос индексации возвращает HTTP 202 и ID для опроса состояния.
- Ошибки до запуска возвращаются как `{"error":{"code":"…","message":"…","details":[]}}`. Ошибка исполнения чата с сохранённым запуском возвращает HTTP 200 и `status: "provider_error"` вместе с `run_id` и `error_code`.
