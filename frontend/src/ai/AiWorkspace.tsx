import React, { useState } from "react";
import { api, clearCsrf, message, type User } from "../api";
import { Brand, ErrorNote } from "../components";
import { Notifications } from "../Notifications";
import { AiChat } from "./AiChat";
import { KnowledgeBase } from "./KnowledgeBase";
import { AiSettings, RunInspector, AiLab } from "./AiTools";
import type { Setup } from "./types";
import "./ai.css";

export function AiWorkspace({ user, setup, initialError, route, onLogout }: {
  user: User; setup: Setup | null; initialError: string; route: string; onLogout: () => void;
}) {
  const [error, setError] = useState("");
  const [loggingOut, setLoggingOut] = useState(false);
  const access = setup?.access;
  const items = [
    { href: "/ai", text: "AI Assistant", show: true },
    { href: "/ai/documents", text: "База знаний", show: true },
    { href: "/ai/settings", text: "Настройки AI", show: !!access?.can_manage_configurations },
    { href: "/ai/runs", text: "Инспектор запусков", show: !!access?.can_debug },
    { href: "/ai/lab", text: "AI Lab", show: !!access?.can_use_lab },
  ];
  const section = items.slice(1).find((item) => route === item.href || route.startsWith(item.href + "/")) ?? items[0];

  async function logout() {
    setLoggingOut(true);
    try {
      await api("/auth/logout", "POST");
      clearCsrf();
      onLogout();
    } catch (e) {
      setError(message(e));
    } finally {
      setLoggingOut(false);
    }
  }

  return (
    <div className="app-shell ai-shell">
      <aside className="sidebar">
        <Brand />
        <nav className="ai-navigation" aria-label="Разделы TaskFlow">
          <a className="ai-nav-link" href="/tasks">My Tasks</a>
          {setup?.enabled && items.filter((item) => item.show).map((item) => (
            <a key={item.href} href={item.href} className={section.href === item.href ? "nav-active" : "ai-nav-link"}
                aria-current={section.href === item.href ? "page" : undefined}>{item.text}</a>
          ))}
        </nav>
      </aside>
      <div className="app-content">
        <header className="topbar">
          <span className="breadcrumb">TaskFlow <span>/</span> <strong>{section.text}</strong></span>
          <div className="account">
            <Notifications key={user.id} />
            <span className="user-email">{user.email}</span>
            <button type="button" className="logout" onClick={logout} disabled={loggingOut}>Выйти</button>
          </div>
        </header>
        <main className="dashboard ai-dashboard">
          <div className="page-heading"><h1>{section.text}</h1></div>
          {error && <ErrorNote>{error}</ErrorNote>}
          {setup === null ? initialError ? <ErrorNote>{initialError}</ErrorNote> : <p role="status">Загрузка настроек AI…</p>
            : !setup.enabled ? <p>Модуль AI отключён.</p>
              : !section.show || !access ? <ErrorNote>Доступ к разделу ограничен.</ErrorNote>
                : section.href === "/ai/documents" ? <KnowledgeBase route={route} admin={access.can_manage_documents} />
                  : section.href === "/ai/settings" ? <AiSettings admin={access.can_manage_documents} />
                    : section.href === "/ai/runs" ? <RunInspector route={route} />
                      : section.href === "/ai/lab" ? <AiLab /> : <AiChat debug={access.can_debug} />}
        </main>
      </div>
    </div>
  );
}
