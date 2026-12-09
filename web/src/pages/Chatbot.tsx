import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { post, type ChatResponse } from "../lib/api";
import { clearHistory, loadHistory, saveHistory, type ChatMessage } from "../lib/chatStorage";

const SUGGESTIONS = [
  "Mon vol AT700 est-il retardé ?",
  "Mon vol a 4 heures de retard, ai-je droit à une indemnisation ?",
  "Ma valise est arrivée abîmée, que faire ?",
  "Quelles destinations me recommandez-vous ?",
];

export default function Chatbot() {
  const [userId, setUserId] = useState(() => Number(localStorage.getItem("sa-chat-user") ?? 1) || 1);
  const [messages, setMessages] = useState<ChatMessage[]>(() => loadHistory(localStorage, userId));
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const log = useRef<HTMLDivElement>(null);

  useEffect(() => { setMessages(loadHistory(localStorage, userId)); localStorage.setItem("sa-chat-user", String(userId)); }, [userId]);
  useEffect(() => { saveHistory(localStorage, userId, messages); log.current?.scrollTo({ top: log.current.scrollHeight, behavior: "smooth" }); }, [messages, userId, busy]);

  const send = async (text: string) => {
    const message = text.trim();
    if (!message || busy) return;
    setInput("");
    setMessages((m) => [...m, { role: "user", content: message, at: new Date().toISOString() }]);
    setBusy(true);
    try {
      const r = await post<ChatResponse>("/chat", { user_id: userId, message });
      setMessages((m) => [...m, { role: "assistant", content: r.response, at: new Date().toISOString(),
                                  model: r.model, sources: r.sources }]);
    } catch (e) {
      setMessages((m) => [...m, { role: "assistant", content: `Désolé, l'assistant ne répond pas (${(e as Error).message}).`,
                                  at: new Date().toISOString(), error: true }]);
    } finally {
      setBusy(false);
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); send(input); };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input); }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Assistant passagers</h1>
          <div className="muted small">Droits des passagers, bagages, retards, vos réservations — réponses sourcées.</div>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <label className="inline small">
            Passager n°
            <input type="number" min={1} max={100000} value={userId} style={{ width: 90 }}
                   onChange={(e) => setUserId(Math.max(1, Number(e.target.value) || 1))} />
          </label>
          <button className="secondary" onClick={() => { clearHistory(localStorage, userId); setMessages([]); }}
                  disabled={!messages.length || busy}>Effacer l'historique</button>
        </div>
      </div>
      <section className="card chat">
        <div className="chat-log" aria-live="polite" ref={log}>
          {!messages.length && (
            <div>
              <p className="muted">Posez une question, par exemple :</p>
              <div className="suggestions">
                {SUGGESTIONS.map((s) => <button key={s} className="secondary" onClick={() => send(s)}>{s}</button>)}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}${m.error ? " error" : ""}`}>
              {m.role === "assistant" ? <ReactMarkdown>{m.content}</ReactMarkdown> : m.content}
              {m.role === "assistant" && !m.error && (
                <div className="meta">
                  {m.sources?.length ? <>Sources : {[...new Set(m.sources.map((s) => s.title))].join(" · ")}<br /></> : null}
                  {m.model === "fallback" ? "Réponse de secours (LLM indisponible)" : `Modèle ${m.model}`}
                </div>
              )}
            </div>
          ))}
          {busy && (
            <div className="msg assistant" aria-label="L'assistant rédige sa réponse">
              <span className="typing"><i /><i /><i /></span>
              <div className="meta">10 à 20 secondes (jusqu'à une minute au premier message)</div>
            </div>
          )}
        </div>
        <form className="chat-form" onSubmit={submit}>
          <label htmlFor="chat-input" className="sr-only">Votre message</label>
          <textarea id="chat-input" rows={1} maxLength={2000} placeholder="Votre question… (Entrée pour envoyer)"
                    value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={onKey} />
          <button type="submit" disabled={busy || !input.trim()}>Envoyer</button>
        </form>
      </section>
      <p className="small muted">
        L'historique reste dans ce navigateur. Les passagers sont fictifs (données simulées) ; l'assistant peut se
        tromper : vérifiez les sources citées.
      </p>
    </>
  );
}
