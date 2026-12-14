# Трассировка в Langfuse

Отдельный локальный Compose-проект использует Langfuse web и worker версии 4.93.0, PostgreSQL, Redis, ClickHouse и S3-совместимый RustFS. Одноразовый контейнер создаёт учебный bucket. Веб-порт публикуется на loopback. Langfuse AI Gateway для экспорта трейсов не требуется.

```powershell
.\scripts\init-langfuse.ps1
docker compose --env-file .env.langfuse -f compose.langfuse.yaml up -d --wait
```

Установите `LANGFUSE_ENABLED=true` в `.env`. В Docker значение `LANGFUSE_HOST` по умолчанию равно `http://host.docker.internal:3002`. Подключите ключи из отдельного env-файла при пересоздании backend. Если у стека включены уведомления, сохраните его дополнительный Compose-файл.

```powershell
docker compose --env-file .env --env-file .env.langfuse up -d --wait backend
```

Войдите на [Langfuse](http://127.0.0.1:3002/) с учётной записью из `.env.langfuse`. Выполните запрос RAG, скопируйте Trace ID из инспектора и найдите его в разделе Observations или Traces проекта TaskFlow AI. Сравните стадии `query_embedding`, `retrieval`, `context_building`, `prompt_building`, `llm_generation` и `response_validation`. Использование токенов появляется, если его вернул провайдер. Ошибки экспорта видны в локальном логе и в предупреждениях запуска.

Экспорт передаёт технические ID, шкалы и оценки retrieval, длительности и код ошибки. Текст вопроса, промпт и содержимое документов доступны в авторизованном инспекторе TaskFlow. Проект Langfuse открывается преподавателю, поскольку его метаданные включают использованный fault profile. [Приём OTLP в Langfuse](https://langfuse.com/integrations/native/opentelemetry)
