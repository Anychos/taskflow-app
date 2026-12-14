import React, { useCallback, useEffect, useState } from "react";
import { api, message } from "../api";
import { ErrorNote } from "../components";
import { Citations, ConfigPicker } from "./AiChat";
import { JobStatus, useJob } from "./KnowledgeBase";
import type { Configuration, Health, IndexJob, Parameters, Profile, Run } from "./types";

const defaults: Parameters = {
  provider: "openai_compatible",
  llm_model_id: "",
  embedding_model_id: null,
  retrieval_strategy: "vector",
  chunk_size: 512,
  chunk_overlap: 64,
  retrieval_top_k: 5,
  similarity_threshold: 0.25,
  temperature: 0.2,
  top_p: 0.9,
  max_tokens: 768,
  timeout_seconds: 120,
  seed: null,
  context_window: 10000,
  context_budget: 4096,
  prompt_version: "v1",
  require_citations: true,
  allow_abstention: true,
};

const numeric = [
  ["retrieval_top_k", "Top K", 1, 30, 1],
  ["similarity_threshold", "Порог cosine similarity", -1, 1, 0.01],
  ["chunk_size", "Размер чанка", 32, 2048, 1],
  ["chunk_overlap", "Перекрытие чанков", 0, 2047, 1],
  ["temperature", "Temperature", 0, 2, 0.01],
  ["top_p", "Top P", 0.01, 1, 0.01],
  ["max_tokens", "Лимит токенов ответа", 32, 8192, 1],
  ["timeout_seconds", "Timeout, сек.", 1, 300, 1],
  ["context_window", "Окно модели", 2048, 262144, 1],
  ["context_budget", "Бюджет контекста", 32, 32768, 1],
] as const;

export function AiSettings({ admin }: { admin: boolean }) {
  const [configs, setConfigs] = useState<Configuration[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [name, setName] = useState("");
  const [values, setValues] = useState<Parameters>(defaults);
  const [health, setHealth] = useState<Health | null>(null);
  const [history, setHistory] = useState<IndexJob[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [rebuildBusy, setRebuildBusy] = useState(false);
  const current = configs.find((entry) => entry.id === selectedId);
  const latest = current && !configs.some((entry) => entry.name === current.name && entry.version > current.version);

  const refresh = useCallback(async () => {
    try {
      const [versions, indexes] = await Promise.all([
        api<Configuration[]>("/ai/configurations"), api<IndexJob[]>("/ai/indexes"),
      ]);
      setConfigs(versions);
      setHistory(indexes);
    } catch (e) {
      setError(message(e));
    }
  }, []);
  const afterJob = useCallback(() => { void refresh(); }, [refresh]);
  const { job, setJob, jobError } = useJob(afterJob);

  useEffect(() => {
    let active = true;
    Promise.all([api<Configuration[]>("/ai/configurations"), api<IndexJob[]>("/ai/indexes"), api<Health>("/ai/health")])
      .then(([versions, indexes, report]) => {
        if (!active) return;
        setConfigs(versions);
        setHistory(indexes);
        setHealth(report);
        if (versions[0]) {
          setSelectedId(versions[0].id);
          setName(versions[0].name);
          setValues(versions[0].parameters);
        } else {
          setValues({ ...defaults, llm_model_id: report.llm.model_id ?? "", embedding_model_id: report.embedding.model_id });
        }
      }).catch((e) => { if (active) setError(message(e)); });
    return () => { active = false; };
  }, []);

  function choose(id: string) {
    const row = configs.find((item) => item.id === id);
    if (!row) return;
    setSelectedId(id);
    setName(row.name);
    setValues(row.parameters);
    setNotice("");
  }

  function field<K extends keyof Parameters>(key: K, value: Parameters[K]) {
    setValues((before) => ({ ...before, [key]: value }));
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const sameName = current?.name === name.trim();
      const saved = await api<Configuration>(
        sameName ? `/ai/configurations/${current.id}` : "/ai/configurations",
        sameName ? "PATCH" : "POST", { name: name.trim(), parameters: values },
      );
      setSelectedId(saved.id);
      setName(saved.name);
      setValues(saved.parameters);
      setNotice(`Сохранена конфигурация ${saved.name} · v${saved.version}`);
      await refresh();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function rebuild() {
    setError("");
    setRebuildBusy(true);
    try {
      setJob(await api<IndexJob>("/ai/indexes/rebuild", "POST", { configuration_id: selectedId }));
      await refresh();
    } catch (e) {
      setError(message(e));
    } finally {
      setRebuildBusy(false);
    }
  }

  return <div className="ai-stack">
    {error && <ErrorNote>{error}</ErrorNote>}
    {notice && <p className="success-note">{notice}</p>}
    <form className="ai-panel ai-stack" onSubmit={save}>
      <div className="ai-controls">
        {configs.length > 0 && <ConfigPicker configs={configs} selected={selectedId} onChange={choose} />}
        <label>Имя конфигурации<input required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} /></label>
      </div>
      {health && <ul className="ai-health">
        <li>LLM: {health.llm.available ? "доступна" : health.llm.error_code}</li>
        <li>Embeddings: {health.embedding.available ? "доступны" : health.embedding.error_code}</li>
        <li>pgvector: {health.pgvector ?? "недоступен"}</li>
        <li>Langfuse: {health.langfuse}</li>
      </ul>}
      <div className="ai-form-grid">
        <label>Провайдер<select value={values.provider} onChange={() => field("provider", "openai_compatible")}>
          <option value="openai_compatible">OpenAI-compatible</option>
        </select></label>
        <label>Языковая модель<input list="ai-llm-models" required maxLength={240} value={values.llm_model_id}
          onChange={(e) => field("llm_model_id", e.target.value)} /></label>
        <datalist id="ai-llm-models">{health?.llm.models.map((row) => <option key={row.id} value={row.id} />)}</datalist>
        <label>Embedding-модель<input list="ai-embedding-models" maxLength={240} value={values.embedding_model_id ?? ""}
          onChange={(e) => field("embedding_model_id", e.target.value || null)} /></label>
        <datalist id="ai-embedding-models">{health?.embedding.models.map((row) => <option key={row.id} value={row.id} />)}</datalist>
        <label>Стратегия поиска<select value={values.retrieval_strategy}
          onChange={(e) => field("retrieval_strategy", e.target.value as Parameters["retrieval_strategy"])}>
          <option value="vector">Vector</option><option value="keyword">Keyword</option><option value="hybrid">Hybrid</option>
        </select></label>
        {numeric.map(([key, text, min, max, step]) => <label key={key}>{text}
          <input type="number" value={values[key]} min={min} max={max} step={step} required
            onChange={(e) => field(key, e.target.valueAsNumber)} />
        </label>)}
        <label>Seed<input type="number" min={0} max={2147483647} step={1} value={values.seed ?? ""}
          onChange={(e) => field("seed", e.target.value ? e.target.valueAsNumber : null)} /></label>
        <label>Версия промпта<select value={values.prompt_version} onChange={() => field("prompt_version", "v1")}>
          <option>v1</option>
        </select></label>
      </div>
      <label className="ai-checkbox"><input type="checkbox" checked={values.require_citations}
        onChange={(e) => field("require_citations", e.target.checked)} /> Требовать ссылки на источники</label>
      <label className="ai-checkbox"><input type="checkbox" checked={values.allow_abstention}
        onChange={(e) => field("allow_abstention", e.target.checked)} /> Сообщать о недостаточности контекста</label>
      <button type="submit" className="primary" disabled={busy || (name.trim() === current?.name && !latest)}>
        {name.trim() === current?.name ? "Сохранить новую версию" : "Сохранить конфигурацию"}
      </button>
    </form>
    <section className="ai-panel ai-stack">
      <h2>Индексация</h2>
      <p>{current?.index_state ?? "Выберите конфигурацию"}</p>
      {admin && <button type="button" disabled={rebuildBusy || !current?.parameters.embedding_model_id
        || job?.status === "PENDING" || job?.status === "PROCESSING"} onClick={() => void rebuild()}>Перестроить индекс</button>}
      {jobError && <ErrorNote>{jobError}</ErrorNote>}
      {job && <JobStatus job={job} />}
      {history.length > 0 && <details>
        <summary>Задания индексации</summary>
        <ul className="ai-list">{history.map((row) => <li key={row.id}><JobStatus job={row} /></li>)}</ul>
      </details>}
    </section>
  </div>;
}

function JsonDetails({ label, data }: { label: string; data: unknown }) {
  return <details>
    <summary>{label}</summary>
    <pre className="ai-code">{typeof data === "string" ? data : JSON.stringify(data ?? null, null, 2)}</pre>
  </details>;
}

export function RunInspector({ route }: { route: string }) {
  const id = route.split("/")[3];
  const [runs, setRuns] = useState<Run[]>([]);
  const [current, setCurrent] = useState<Run | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);

  useEffect(() => {
    let active = true;
    setError("");
    setBusy(true);
    const request = id
      ? api<Run>(`/ai/runs/${id}/debug`).then((row) => { if (active) setCurrent(row); })
      : api<Run[]>("/ai/runs").then((rows) => { if (active) setRuns(rows); });
    request.catch((e) => { if (active) setError(message(e)); }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [id]);

  const debug = current?.debug;
  return <section className="ai-panel ai-stack">
    {busy && <p role="status">Загрузка запуска…</p>}
    {error && <ErrorNote>{error}</ErrorNote>}
    {id ? <>
      <a href="/ai/runs">К списку запусков</a>
      {current && <>
        <h2>{current.question}</h2>
        <dl className="ai-facts">
          <dt>Run ID</dt><dd>{current.run_id}</dd>
          <dt>Trace ID</dt><dd>{current.trace_id ?? "Трейс хранится локально"}</dd>
          <dt>Состояние</dt><dd>{current.status}</dd>
          <dt>Модель</dt><dd>{current.model_id}</dd>
          <dt>Режим</dt><dd>{current.mode}</dd>
          <dt>Время</dt><dd>{Math.round(current.latency_ms)} мс</dd>
          <dt>Индекс</dt><dd>{current.index_version ?? "—"}</dd>
          <dt>Промпт</dt><dd>{current.prompt_version}</dd>
        </dl>
        <p className="ai-preserve">{current.answer}</p>
        <Citations citations={current.citations} />
        {current.error_code && <ErrorNote>{current.error_code}</ErrorNote>}
        {current.validation_errors.length > 0 && <ErrorNote>{current.validation_errors.join(", ")}</ErrorNote>}
        {current.warnings.map((warning) => <p className="notice" key={warning}>{warning}</p>)}
        {debug && <>
          <details open><summary>Найденные чанки ({debug.retrieved_chunks.length})</summary>
            <ol className="ai-list">{debug.retrieved_chunks.map((chunk) => <li key={chunk.chunk_id}>
              <a href={`/ai/documents/${chunk.document_id}`}>{chunk.document_code} v{chunk.document_version}</a>
              <span className="muted">Ранг {chunk.retrieval_rank} · {chunk.score_type} {chunk.score.toFixed(5)}</span>
              <p className="ai-preserve">{chunk.chunk_content}</p>
            </li>)}</ol>
          </details>
          <JsonDetails label="Включённые и исключённые чанки" data={{ included: debug.context_chunks, excluded: debug.excluded_chunks }} />
          <JsonDetails label="Итоговый контекст" data={debug.context} />
          <JsonDetails label="Сообщения модели" data={debug.prompt} />
          <JsonDetails label="Исходный ответ модели" data={debug.raw_response} />
          <JsonDetails label="Время этапов и использование токенов" data={{
            latency: current.latency, stages: debug.stage_timings, usage: current.token_usage,
            embedding_usage: current.embedding_token_usage,
            model_status: debug.model_status, finish_reason: debug.finish_reason,
          }} />
        </>}
        <JsonDetails label="Снимок конфигурации" data={current.configuration_snapshot} />
      </>}
    </> : <>
      {!busy && !error && !runs.length && <p>Пока нет запусков.</p>}
      <ul className="ai-list">{runs.map((row) => <li key={row.run_id}>
        <a href={`/ai/runs/${row.run_id}`}>{row.question}</a>
        <span className="muted">{row.status} · {row.model_id} · {Math.round(row.latency_ms)} мс</span>
      </li>)}</ul>
    </>}
  </section>;
}

export function AiLab() {
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Profile[]>("/ai/lab/profiles").then(setProfiles).catch((e) => setError(message(e)));
  }, []);

  async function choose(id?: string) {
    setError("");
    setBusy(true);
    try {
      setProfiles(await api<Profile[]>(id ? `/ai/lab/profiles/${id}/activate` : "/ai/lab/reset", "POST"));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return <section className="ai-panel ai-stack">
    <div className="ai-controls">
      <p aria-live="polite">{profiles.some((row) => row.active) ? "Учебный сценарий активен" : "Штатный режим"}</p>
      <button type="button" disabled={busy || !profiles.some((row) => row.active)} onClick={() => void choose()}>
        Сбросить сценарий
      </button>
    </div>
    {error && <ErrorNote>{error}</ErrorNote>}
    <ul className="ai-list">{profiles.map((row) => (
      <li key={row.id}>
        <p className="muted ai-break">{row.id}</p>
        <p>{row.symptoms}</p>
        <p>{row.task}</p>
        <button type="button" disabled={busy || row.active} onClick={() => void choose(row.id)}>
          {row.active ? "Активен" : "Активировать"}
        </button>
      </li>
    ))}</ul>
  </section>;
}
