import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiError, clearCsrf, message, User } from "./api";
import { Brand, ErrorNote } from "./components";
import { Auth } from "./Auth";
import { Tasks } from "./Tasks";
import { AiWorkspace } from "./ai/AiWorkspace";
import { type Setup } from "./ai/types";
import "./styles.css";

function App() {
  const [route, setRoute] = useState(location.pathname);
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [startupError, setStartupError] = useState("");
  const [notice, setNotice] = useState("");
  const [ai, setAi] = useState<Setup | null>(null);
  const [aiError, setAiError] = useState("");
  const [loginDestination, setLoginDestination] = useState(() =>
    location.pathname.match(/^\/ai(?:\/|$)/) ? location.pathname : "/tasks",
  );
  function navigate(path: string) {
    history.pushState({}, "", path);
    setRoute(location.pathname);
    setNotice(
      path.includes("registered=1")
        ? "Account created. Sign in to continue."
        : "",
    );
  }
  useEffect(() => {
    const pop = () => {
      setRoute(location.pathname);
      setNotice("");
    };
    const expired = () => {
      setUser(null);
      setAi(null);
      setAiError("");
      clearCsrf();
      history.replaceState({}, "", "/login");
      setRoute("/login");
      setNotice("Your session has expired. Please sign in again.");
    };
    window.addEventListener("popstate", pop);
    window.addEventListener("session-expired", expired);
    return () => {
      window.removeEventListener("popstate", pop);
      window.removeEventListener("session-expired", expired);
    };
  }, []);
  async function load() {
    setLoading(true);
    setStartupError("");
    try {
      const current = await api<User>("/auth/me", "GET", undefined, false);
      setUser(current);
      if (!location.pathname.match(/^\/ai(?:\/|$)/)) {
        history.replaceState({}, "", "/tasks");
        setRoute("/tasks");
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setNotice("");
        if (location.pathname !== "/register") {
          history.replaceState({}, "", "/login");
          setRoute("/login");
        }
      } else setStartupError(message(e));
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  useEffect(() => {
    if (!user) return;
    let active = true;
    setAiError("");
    api<Setup>("/ai/availability", "GET", undefined, false)
      .then((setup) => { if (active) setAi(setup); })
      .catch((e) => { if (active) setAiError(message(e)); });
    return () => { active = false; };
  }, [user]);
  function loggedOut() {
    setUser(null);
    setAi(null);
    setAiError("");
    navigate("/login");
  }
  if (loading)
    return (
      <div className="startup" role="status">
        <Brand />
        <p>Getting things ready…</p>
      </div>
    );
  if (startupError)
    return (
      <main className="startup">
        <Brand />
        <ErrorNote>{startupError}</ErrorNote>
        <button onClick={load}>Try again</button>
      </main>
    );
  if (user && route.match(/^\/ai(?:\/|$)/))
    return <AiWorkspace key={user.id} user={user} setup={ai} initialError={aiError} route={route} onLogout={loggedOut} />;
  if (user)
    return (
      <Tasks
        user={user}
        aiEnabled={ai?.enabled}
        onLogout={loggedOut}
      />
    );
  return (
    <Auth
      key={route}
      register={route === "/register"}
      navigate={navigate}
      notice={notice}
      onLogin={(current) => {
        setUser(current);
        navigate(loginDestination);
        setLoginDestination("/tasks");
      }}
    />
  );
}

createRoot(document.getElementById("root")!).render(<App />);
