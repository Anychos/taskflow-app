# Быстрый старт TaskFlow AI

1. В LM Studio запустите сервер на порту 41234. Загрузите `gemma-4-e4b-it` для ответов и `text-embedding-bge-m3` для поиска. Проверьте точные ID.

   ```powershell
   Invoke-RestMethod http://127.0.0.1:41234/v1/models
   ```

2. Создайте `.env` по `.env.example` при первом запуске. Задайте локальный пароль PostgreSQL. Для работающего TaskFlow сохраните действующие значения подключения и сделайте [резервную копию](#обновление-существующей-бд).

   ```dotenv
   AI_ENABLED=true
   AI_LAB_ENABLED=true
   LLM_BASE_URL=http://host.docker.internal:41234/v1
   LLM_MODEL_ID=gemma-4-e4b-it
   EMBEDDING_BASE_URL=http://host.docker.internal:41234/v1
   EMBEDDING_MODEL_ID=text-embedding-bge-m3
   ```

   Для backend, запущенного прямо на Windows, используйте `http://127.0.0.1:41234/v1`. При включённой авторизации LM Studio укажите токен в `LLM_API_KEY` и `EMBEDDING_API_KEY`.

3. Соберите и запустите стек. При использовании Notification Service добавьте существующий дополнительный Compose-файл, как в основном README.

   ```powershell
   docker compose up -d --build --wait
   docker compose exec -T backend alembic current
   .\scripts\ai.ps1 check-ai-health
   .\scripts\ai.ps1 generate-corpus
   .\scripts\ai.ps1 generate-dataset
   .\scripts\ai.ps1 validate-dataset
   .\scripts\ai.ps1 seed-knowledge-base -Accounts
   .\scripts\ai.ps1 index-knowledge-base -WaitSeconds 180
   ```

4. Откройте веб-интерфейс [TaskFlow](http://127.0.0.1:5173/). Для первой практики войдите как `ai.admin@example.com` или `ai.qa@example.com`. Пароли новых учебных аккаунтов находятся в локальном `ai-artifacts/lab-accounts.json`. Выберите AI Assistant, режим RAG и спросите «Каков SLA первичной реакции на критический инцидент?». Откройте источник и Инспектор запусков.

## Обновление существующей БД

Контейнер PostgreSQL остаётся на 17.9 Alpine. Новый образ добавляет файлы расширения pgvector и использует текущий volume. Alembic добавляет расширение и таблицы AI.

```powershell
# Подставьте имя пользователя и базы из действующей конфигурации.
docker compose exec -T db pg_dump -U taskflow -d taskflow -Fc -f /tmp/taskflow-before-ai.dump
$dbContainer = docker compose ps -q db
docker cp "${dbContainer}:/tmp/taskflow-before-ai.dump" .\taskflow-before-ai.dump
docker compose exec -T db pg_restore -l /tmp/taskflow-before-ai.dump
```

Храните дамп локально. Проверьте восстановление дампа в отдельной БД и применение миграции перед обновлением рабочего стека. Пересоздайте контейнеры с тем же Compose-проектом и тем же volume. Для отката кода до проверки сохраните тег прежнего образа. Если нужно откатить схему, учитывайте, что downgrade удаляет добавленные AI-таблицы. Сохраните отдельный дамп AI-данных перед downgrade.

При сетевой ошибке PyPI можно временно передать доступное зеркало с `docker compose build --build-arg PIP_INDEX_URL=<URL> backend`, затем запустить `docker compose up -d --wait`.
