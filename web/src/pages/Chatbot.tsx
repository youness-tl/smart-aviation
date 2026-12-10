import { FormEvent, KeyboardEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Link, useSearchParams } from "react-router-dom";
import remarkGfm from "remark-gfm";
import NotificationsPanel from "../components/NotificationsPanel";
import { del, get, post, type ChatResponse, type FlightOffer } from "../lib/api";
import { useAuth } from "../lib/auth";
import { pct } from "../lib/format";
import { type ChatMessage } from "../lib/chatStorage";

const SUGGESTIONS = [
  "Je veux un billet pour Paris demain",
  "Mes réservations",
  "Mon vol AT700 est-il retardé ?",
  "Mon vol a 4 heures de retard, ai-je droit à une indemnisation ?",
  "Ma valise est arrivée abîmée, que faire ?",
  "Quelles destinations me recommandez-vous ?",
];

/** Quand les vols sont affichés en cartes, on retire leur liste (« - **AT700** … ») du texte pour ne pas la répéter. */
function withoutOfferList(text: string): string {
  return text.split("\n").filter((line) => !/^- \*\*[A-Z0-9]{2}\d{1,4}\*\*/.test(line)).join("\n");
}

function OfferCard({ offer, disabled, onBook }: { offer: FlightOffer; disabled: boolean; onBook: () => void }) {
  const risk = offer.delay_probability;
  const level = risk === undefined ? "neutral" : risk >= 0.6 ? "critical" : risk >= 0.3 ? "warning" : "good";
  return (
    <div className="offer">
      <div className="offer-main">
        <strong>{offer.flight}</strong> <span className="muted">CMN → {offer.arr_iata}</span>
        <div className="small">{offer.destination} · départ {offer.sched_dep_local}</div>
        <div className="small muted">
          <i className={`dot ${level}`} /> risque de retard {risk === undefined ? "inconnu" : pct(risk)}
          {" · "}{offer.classe === "BUSINESS" ? "Affaires" : "Économie"}
        </div>
      </div>
      <div className="offer-side">
        <div className="offer-price">{Math.round(offer.price_mad).toLocaleString("fr-FR")} MAD</div>
        <button onClick={onBook} disabled={disabled}>Réserver</button>
      </div>
    </div>
  );
}

export default function Chatbot() {
  const { user } = useAuth();
  const userId = user!.id;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const [params, setParams] = useSearchParams();
  const asked = useRef(false);

  useEffect(() => {   // conversation enregistrée sur le serveur : la même sur tous les appareils du client
    get<{ messages: ChatMessage[] }>("/me/conversation")
      .then((r) => setMessages(r.messages))
      .catch(() => setMessages([]))
      .finally(() => setLoaded(true));
  }, [userId]);
  useEffect(() => { log.current?.scrollTo({ top: log.current.scrollHeight, behavior: "smooth" }); }, [messages, busy]);

  const send = async (text: string) => {
    const message = text.trim();
    if (!message || busy) return;
    setInput("");
    setMessages((m) => [...m, { role: "user", content: message, at: new Date().toISOString() }]);
    setBusy(true);
    try {
      const r = await post<ChatResponse>("/chat", { message });
      setMessages((m) => [...m, { role: "assistant", content: r.response, at: new Date().toISOString(),
                                  model: r.model, sources: r.sources, offers: r.offers, booking: r.booking,
                                  suggestions: r.suggestions }]);
    } catch (e) {
      setMessages((m) => [...m, { role: "assistant", content: `Désolé, l'assistant ne répond pas (${(e as Error).message}).`,
                                  at: new Date().toISOString(), error: true }]);
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {   // question transmise par l'accueil (/chatbot?q=...) : envoyée une seule fois
    const q = params.get("q");
    if (q && !asked.current && loaded) {
      asked.current = true;
      setParams({}, { replace: true });
      send(q);
    }
  }, [loaded]);   // eslint-disable-line react-hooks/exhaustive-deps

  const submit = (e: FormEvent) => { e.preventDefault(); send(input); };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input); }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Assistant passagers</h1>
          <div className="muted small">
            Connecté en tant que <strong>{user!.prenom} {user!.nom}</strong> · réservations en classe{" "}
            {user!.preferences.classe === "BUSINESS" ? "Affaires" : "Économie"}
            {user!.preferences.siege !== "indifferent" && `, siège ${user!.preferences.siege === "fenetre" ? "hublot" : "couloir"}`}
            {" "}(<Link to="/mon-espace">modifier mes préférences</Link>)
          </div>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <button className="secondary" onClick={async () => { await del("/me/conversation").catch(() => undefined); setMessages([]); }}
                  disabled={!messages.length || busy}>Effacer l'historique</button>
        </div>
      </div>
      <NotificationsPanel userId={userId} />
      <section className="card chat">
        <div className="chat-log" aria-live="polite" ref={log}>
          {loaded && !messages.length && (
            <div>
              <p className="muted">Posez une question, par exemple :</p>
              <div className="suggestions">
                {SUGGESTIONS.map((s) => <button key={s} className="secondary" onClick={() => send(s)}>{s}</button>)}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}${m.error ? " error" : ""}`}>
              {m.role === "assistant"
                ? <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.offers?.length ? withoutOfferList(m.content) : m.content}</ReactMarkdown>
                : m.content}
              {m.offers && m.offers.length > 0 && (
                <div className="offers">
                  {m.offers.map((o) => (
                    <OfferCard key={o.vol_id} offer={o} disabled={busy || i !== messages.length - 1}
                               onBook={() => send(o.book_message)} />
                  ))}
                </div>
              )}
              {m.booking && !m.booking.cancelled && (
                <div className="small" style={{ marginTop: 8 }}>
                  <Link to={`/flight/${m.booking.flight}`}>Suivre le risque de retard du vol {m.booking.flight} →</Link>
                </div>
              )}
              {m.suggestions && m.suggestions.length > 0 && i === messages.length - 1 && (
                <div className="suggestions" style={{ marginTop: 10 }}>
                  {m.suggestions.map((s) => (
                    <button key={s} className="secondary small" disabled={busy} onClick={() => send(s)}>{s}</button>
                  ))}
                </div>
              )}
              {m.role === "assistant" && !m.error && (
                <div className="meta">
                  {m.sources?.length ? <>Sources : {[...new Set(m.sources.map((s) => s.title))].join(" · ")}<br /></> : null}
                  {m.model === "fallback" ? "Réponse de secours (LLM indisponible)"
                    : m.model === "reservation" ? "Service de réservation (données simulées, sans paiement)"
                      : `Modèle ${m.model}`}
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
        Votre conversation est enregistrée dans votre compte (retrouvée sur tous vos appareils). Vols et réservations
        simulés, sans paiement ; l'assistant peut se tromper : vérifiez les sources citées.
      </p>
    </>
  );
}
