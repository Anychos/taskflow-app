import React, { useEffect, useState } from "react";
import { api, message } from "../api";
import { ErrorNote } from "../components";
import type { Citation, Configuration, Conversation, ConversationDetail, Run } from "./types";

export function Citations({ citations }: { citations: Citation[] }) {
  if (!citations.length) return null;
  return <ul className="ai-sources" aria-label="Источники">
    {citations.map((item) => (
      <li key={item.chunk_id}>
        <a href={`/ai/documents/${item.document_id}`}>
          {item.document_code} · {item.document_title} · v{item.document_version}
          {item.page ? ` · стр. ${item.page}` : ""}
        </a>
      </li>
    ))}
  </ul>;
}

export function ConfigPicker({ configs, selected, onChange }: {
  configs: Configuration[]; selected: string; onChange: (id: string) => void;
}) {
  return <label>Конфигурация
    <select value={selected} onChange={(event) => onChange(event.target.value)} required>
      <option value="" disabled>Выберите конфигурацию</option>
      {configs.map((config) => <option value={config.id} key={config.id}>{config.name} · v{config.version}</option>)}
    </select>
  </label>;
}

export function AiChat({ debug }: { debug: boolean }) {
  const [configs, setConfigs] = useState<Configuration[]>([]);
  const [config, setConfig] = useState("");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [current, setCurrent] = useState<ConversationDetail | null>(null);
  const [question, setQuestion] = useState("");
  const [method, setMethod] = useState<"rag" | "direct">("rag");
  const [stateless, setStateless] = useState(false);
  const [run, setRun] = useState<Run | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [confirming, setConfirming] = useState(false);
  const selected = configs.find((item) => item.id === config);

  useEffect(() => {
    let active = true;
    Promise.all([api<Configuration[]>("/ai/configurations"), api<Conversation[]>("/ai/conversations")])
      .then(([versions, list]) => {
        if (!active) return;
        setConfigs(versions);
        setConfig(versions[0]?.id ?? "");
        setConversations(list);
      }).catch((e) => { if (active) setError(message(e)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  async function loadConversation(id: string) {
    setBusy(true);
    setError("");
    setConfirming(false);
    try {
      setCurrent(await api<ConversationDetail>(`/ai/conversations/${id}`));
      setRun(null);
      setStateless(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!current) return;
    setBusy(true);
    setError("");
    try {
      await api(`/ai/conversations/${current.id}`, "DELETE");
      setConversations(conversations.filter((item) => item.id !== current.id));
      setCurrent(null);
      setRun(null);
      setConfirming(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function send(event: React.FormEvent) {
    event.preventDefault();
    if (!question.trim() || !config || busy) return;
    setBusy(true);
    setError("");
    setRun(null);
    try {
      let id = current?.id;
      if (!stateless && !id) {
        const created = await api<Conversation>("/ai/conversations", "POST", {});
        id = created.id;
        setCurrent({ ...created, messages: [] });
        setConversations((list) => [created, ...list]);
      }
      const result = await api<Run>("/ai/chat", "POST", {
        question, configuration_id: config, mode: method, conversation_id: stateless ? null : id,
      });
      setRun(result);
      setQuestion("");
      if (!stateless && id) {
        const [detail, list] = await Promise.all([
          api<ConversationDetail>(`/ai/conversations/${id}`),
          api<Conversation[]>("/ai/conversations"),
        ]);
        setCurrent(detail);
        setConversations(list);
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return <div className="ai-split">
    <section className="ai-panel ai-history">
      <button type="button" disabled={busy} onClick={() => {
        setCurrent(null);
        setRun(null);
        setConfirming(false);
        setStateless(false);
        setQuestion("");
      }}>Новый диалог</button>
      <h2>Диалоги</h2>
      {conversations.map((item) => (
        <button key={item.id} type="button" className={current?.id === item.id ? "ai-selected" : ""}
          disabled={busy} onClick={() => void loadConversation(item.id)}>{item.title}</button>
      ))}
    </section>
    <section className="ai-panel">
      <form className="ai-stack" onSubmit={send}>
        <div className="ai-controls">
          <ConfigPicker configs={configs} selected={config} onChange={setConfig} />
          <label>Режим<select value={method} onChange={(e) => setMethod(e.target.value as "rag" | "direct")}>
            <option value="rag">RAG</option><option value="direct">Direct LLM</option>
          </select></label>
        </div>
        <p className="muted">{selected?.parameters.llm_model_id ?? "Модель не выбрана"}
          {method === "direct" ? " · Без обращения к базе знаний" : selected ? ` · ${selected.index_state}` : ""}</p>
        <label className="ai-checkbox"><input type="checkbox" checked={stateless}
          onChange={(e) => { setStateless(e.target.checked); setRun(null); }} /> Без сохранения в диалог</label>
        {current && !stateless && <div className="ai-messages">
          {current.messages.map((entry) => (
            <article key={entry.id} className={`ai-message ai-${entry.role}`}>
              <strong>{entry.role === "user" ? "Вы" : "Assistant"}</strong>
              <p>{entry.content}</p>
              <Citations citations={entry.citations} />
              {debug && entry.role === "assistant" && <a href={`/ai/runs/${entry.run_id}`}>Инспектор</a>}
            </article>
          ))}
        </div>}
        {run && (stateless || !current?.messages.some((entry) => entry.run_id === run.run_id)) &&
          <article className="ai-message ai-assistant"><p>{run.answer}</p><Citations citations={run.citations} /></article>}
        {run && <div aria-live="polite">
          <p className="muted">{run.status} · {Math.round(run.latency_ms)} мс
            {debug && <> · <a href={`/ai/runs/${run.run_id}`}>Инспектор</a></>}</p>
          {run.error_code && <ErrorNote>{run.error_code}</ErrorNote>}
          {run.validation_errors.length > 0 && <ErrorNote>{run.validation_errors.join(", ")}</ErrorNote>}
          {run.warnings.map((warning) => <p className="notice" key={warning}>{warning}</p>)}
        </div>}
        <label>Вопрос<textarea maxLength={4000} value={question} onChange={(e) => setQuestion(e.target.value)}
          placeholder="Каков срок реакции на критический инцидент?" rows={3} required /></label>
        <div className="ai-actions">
          <button type="submit" className="primary" disabled={busy || !config || !question.trim()}>
            {busy ? "Выполняется запрос…" : "Отправить"}
          </button>
          {current && !stateless && <button type="button" disabled={busy}
            onClick={() => confirming ? void remove() : setConfirming(true)}>
            {confirming ? "Подтвердить удаление" : "Удалить диалог"}
          </button>}
        </div>
      </form>
      {loading && <p role="status">Загрузка диалогов…</p>}
      {error && <ErrorNote>{error}</ErrorNote>}
    </section>
  </div>;
}
