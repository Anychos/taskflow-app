import React, { useEffect, useState } from "react";
import { api, message } from "../api";
import { ErrorNote } from "../components";
import type { Document, DocumentFields, DocumentPage, DocumentSummary, IndexJob } from "./types";

function localDate(value: string) {
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

export function JobStatus({ job }: { job: IndexJob }) {
  return <div aria-live="polite">
    <p>{job.status} · {job.chunk_count} чанков
      {job.embedding_dimension ? ` · ${job.embedding_dimension} измерений` : ""}</p>
    <p className="muted ai-break">{job.id}</p>
    {job.error_message && <ErrorNote>{job.error_message}</ErrorNote>}
  </div>;
}

export function useJob(onFinished: () => void) {
  const [job, setJob] = useState<IndexJob | null>(null);
  const [jobError, setJobError] = useState("");
  useEffect(() => {
    if (!job || !["PENDING", "PROCESSING"].includes(job.status)) return;
    let active = true;
    const timer = window.setTimeout(async () => {
      try {
        const updated = await api<IndexJob>(`/ai/indexing-jobs/${job.id}`);
        if (!active) return;
        setJob(updated);
        setJobError("");
        if (updated.status === "READY" || updated.status === "FAILED") onFinished();
      } catch (e) {
        if (active) {
          setJobError(message(e));
          setJob({ ...job });
        }
      }
    }, 1400);
    return () => { active = false; window.clearTimeout(timer); };
  }, [job, onFinished]);
  return { job, setJob, jobError };
}

type EditMode = "new" | "edit" | "version" | "upload";

function DocumentForm({ mode, from, save, cancel }: {
  mode: EditMode; from?: Document; save: (doc: Document) => void; cancel: () => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [access, setAccess] = useState(from?.access_level ?? "INTERNAL");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const fields = new FormData(event.currentTarget);
      const value = (key: string) => String(fields.get(key) ?? "").trim();
      const until = value("effective_until");
      const data: DocumentFields = {
        document_code: mode === "edit" || mode === "version" ? from!.document_code : value("document_code"),
        title: value("title"),
        category: value("category"),
        department: value("department") || null,
        language: value("language") as DocumentFields["language"],
        version: mode === "edit" ? from!.version : value("version"),
        status: value("status") as DocumentFields["status"],
        access_level: access,
        effective_from: new Date(value("effective_from")).toISOString(),
        effective_until: until ? new Date(until).toISOString() : null,
        metadata: JSON.parse(value("metadata") || "{}"),
      };
      let result: Document;
      if (mode === "upload") {
        const upload = new FormData();
        upload.append("file", fields.get("file") as File);
        upload.append("document", JSON.stringify(data));
        result = await api("/ai/documents/upload", "POST", upload);
      } else if (mode === "edit") {
        const { document_code, version, ...patch } = data;
        const body = from?.status === "DRAFT" ? { ...patch, content: value("content") } : patch;
        result = await api(`/ai/documents/${from!.id}`, "PATCH", body);
      } else {
        const url = mode === "version" ? `/ai/documents/${from!.id}/versions` : "/ai/documents";
        result = await api(url, "POST", { ...data, content: value("content") });
      }
      save(result);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return <form className="ai-stack" onSubmit={submit}>
    <h2>{({ new: "Новый документ", edit: "Редактирование", version: "Новая версия", upload: "Загрузка файла" })[mode]}</h2>
    <div className="ai-form-grid">
      <label>Код<input name="document_code" defaultValue={from?.document_code} required maxLength={64}
        pattern="[A-Z0-9][A-Z0-9_-]*" readOnly={mode === "edit" || mode === "version"} /></label>
      <label>Версия<input name="version" defaultValue={mode === "version" ? "" : from?.version ?? "1.0"}
        maxLength={32} pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]*" required readOnly={mode === "edit"} /></label>
      <label>Название<input name="title" defaultValue={from?.title} maxLength={240} required
        readOnly={mode === "edit" && from?.status !== "DRAFT"} /></label>
      <label>Категория<input name="category" defaultValue={from?.category} maxLength={60} required /></label>
      <label>Уровень доступа<select value={access} onChange={(e) => setAccess(e.target.value as DocumentFields["access_level"])}>
        <option>PUBLIC</option><option>INTERNAL</option><option>DEPARTMENT_ONLY</option><option>ADMIN_ONLY</option>
      </select></label>
      <label>Отдел<input name="department" defaultValue={from?.department ?? ""} maxLength={60}
        required={access === "DEPARTMENT_ONLY"} /></label>
      <label>Язык<select name="language" defaultValue={from?.language ?? "ru"}
        disabled={mode === "edit" && from?.status !== "DRAFT"}>
        <option value="ru">Русский</option><option value="en">English</option><option value="other">Другой</option>
      </select></label>
      {mode === "edit" && from?.status !== "DRAFT" && <input type="hidden" name="language" value={from?.language} />}
      <label>Статус<select name="status" defaultValue={mode === "edit" ? from?.status : "DRAFT"}>
        {(mode !== "edit" || from?.status === "DRAFT") && <option>DRAFT</option>}
        <option>ACTIVE</option><option>ARCHIVED</option>
      </select></label>
      <label>Действует с<input name="effective_from" type="datetime-local" required
        defaultValue={localDate(mode === "edit" && from ? from.effective_from : new Date().toISOString())} /></label>
      <label>Действует до<input name="effective_until" type="datetime-local"
        defaultValue={mode === "edit" && from?.effective_until ? localDate(from.effective_until) : ""} /></label>
    </div>
    {mode === "upload"
      ? <label>Файл TXT, Markdown или PDF<input type="file" name="file" accept=".txt,.md,.markdown,.pdf" required /></label>
      : (mode !== "edit" || from?.status === "DRAFT") &&
        <label>Текст<textarea name="content" rows={10} required maxLength={400000} defaultValue={from?.content} /></label>}
    <details><summary>Метаданные</summary><label>JSON<textarea name="metadata" rows={3}
      defaultValue={JSON.stringify(from?.metadata ?? {}, null, 2)} /></label></details>
    {error && <ErrorNote>{error}</ErrorNote>}
    <div className="ai-actions">
      <button type="submit" className="primary" disabled={busy}>{busy ? "Сохранение…" : "Сохранить"}</button>
      <button type="button" disabled={busy} onClick={cancel}>Отмена</button>
    </div>
  </form>;
}

export function KnowledgeBase({ route, admin }: { route: string; admin: boolean }) {
  const documentId = route.split("/")[3];
  const [results, setResults] = useState<DocumentPage | null>(null);
  const [doc, setDoc] = useState<Document | null>(null);
  const [versions, setVersions] = useState<DocumentSummary[]>([]);
  const [editor, setEditor] = useState<EditMode | null>(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [offset, setOffset] = useState(0);
  const [inactive, setInactive] = useState(false);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [remove, setRemove] = useState(false);
  const [error, setError] = useState("");
  const refresh = React.useCallback(() => setRevision((value) => value + 1), []);
  const { job, setJob, jobError } = useJob(refresh);
  const limit = 20;

  useEffect(() => {
    let active = true;
    setError("");
    if (documentId) {
      Promise.all([api<Document>(`/ai/documents/${documentId}`), api<DocumentSummary[]>(`/ai/documents/${documentId}/versions`)])
        .then(([row, list]) => { if (active) { setDoc(row); setVersions(list); } })
        .catch((e) => { if (active) setError(message(e)); });
    } else {
      const params = new URLSearchParams({ q: search, offset: String(offset), limit: String(limit) });
      if (category) params.set("category", category);
      if (inactive && admin) params.set("include_inactive", "true");
      api<DocumentPage>(`/ai/documents?${params}`).then((page) => { if (active) setResults(page); })
        .catch((e) => { if (active) setError(message(e)); });
    }
    return () => { active = false; };
  }, [documentId, search, category, offset, inactive, admin, revision]);

  async function change(action: "archive" | "delete" | "index") {
    setBusy(true);
    setError("");
    try {
      const path = `/ai/documents/${documentId}`;
      if (action === "archive") {
        setDoc(await api<Document>(path, "PATCH", { status: "ARCHIVED" }));
        refresh();
      } else if (action === "index") {
        setJob(await api<IndexJob>(path + "/index", "POST", {}));
      } else {
        await api(path, "DELETE");
        location.assign("/ai/documents");
      }
    } catch (error) {
      setError(message(error));
    } finally {
      setBusy(false);
    }
  }

  return <section className="ai-panel ai-stack">
    {error && <ErrorNote>{error}</ErrorNote>}
    {jobError && <ErrorNote>{jobError}</ErrorNote>}
    {job && <JobStatus job={job} />}
    {editor ? <DocumentForm key={editor} mode={editor} from={doc ?? undefined}
      cancel={() => setEditor(null)} save={(row) => {
        if (documentId !== row.id) location.assign(`/ai/documents/${row.id}`);
        else { setDoc(row); setEditor(null); refresh(); }
      }} />
      : documentId ? <>
        <a href="/ai/documents">К списку документов</a>
        {doc && <>
          <div className="ai-controls">
            <div><h2>{doc.title}</h2><p className="muted">{doc.document_code} · v{doc.version} · {doc.status} · {doc.access_level}</p></div>
            {versions.length > 1 && <label>Версия
              <select value={doc.id} onChange={(event) => location.assign(`/ai/documents/${event.target.value}`)}>
                {versions.map((row) => <option key={row.id} value={row.id}>v{row.version} · {row.status}</option>)}
              </select>
            </label>}
          </div>
          <p>Действует с {new Date(doc.effective_from).toLocaleString("ru-RU")}
            {doc.effective_until && ` по ${new Date(doc.effective_until).toLocaleString("ru-RU")}`}
            {admin && ` · ${doc.indexed_chunks} чанков`}
          </p>
          {admin && <div className="ai-actions">
            <button type="button" disabled={busy} onClick={() => setEditor("edit")}>Редактировать</button>
            <button type="button" disabled={busy} onClick={() => setEditor("version")}>Новая версия</button>
            {doc.status !== "ARCHIVED" && <button type="button" disabled={busy} onClick={() => void change("archive")}>Архивировать</button>}
            <button type="button" disabled={busy || doc.status === "DRAFT"} onClick={() => void change("index")}>Индексировать</button>
            <button type="button" disabled={busy} onClick={() => remove ? void change("delete") : setRemove(true)}>
              {remove ? "Подтвердить удаление" : "Удалить"}
            </button>
          </div>}
          <pre className="ai-document">{doc.content}</pre>
        </>}
        {!doc && !error && <p role="status">Загрузка документа…</p>}
      </> : <>
        <form className="ai-controls" onSubmit={(event) => { event.preventDefault(); setSearch(query); setOffset(0); }}>
          <label>Поиск<input type="search" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={120} /></label>
          <label>Категория<select value={category} onChange={(event) => { setCategory(event.target.value); setOffset(0); }}>
            <option value="">Все категории</option>
            {results?.categories.map((name) => <option key={name}>{name}</option>)}
          </select></label>
          <button type="submit">Найти</button>
        </form>
        {admin && <div className="ai-actions">
          <button type="button" className="primary" onClick={() => setEditor("new")}>Создать документ</button>
          <button type="button" onClick={() => setEditor("upload")}>Загрузить файл</button>
          <label className="ai-checkbox"><input type="checkbox" checked={inactive}
            onChange={(e) => { setInactive(e.target.checked); setOffset(0); }} /> Черновики и архив</label>
        </div>}
        {results ? <>
          <ul className="ai-list">{results.items.map((row) => <li key={row.id}>
            <a href={`/ai/documents/${row.id}`}>{row.title}</a>
            <span className="muted">{row.document_code} · {row.category} · v{row.version} · {row.status}
              {admin && ` · ${row.indexed_chunks} чанков`}</span>
          </li>)}</ul>
          {!results.items.length && <p>Документы не найдены.</p>}
          <div className="ai-actions">
            <button type="button" disabled={!offset} onClick={() => setOffset(offset - limit)}>Назад</button>
            <span>{results.items.length ? offset + 1 : 0}–{offset + results.items.length} из {results.total}</span>
            <button type="button" disabled={offset + limit >= results.total} onClick={() => setOffset(offset + limit)}>Вперёд</button>
          </div>
        </> : !error && <p role="status">Загрузка базы знаний…</p>}
      </>}
  </section>;
}
