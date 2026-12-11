import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { get } from "../lib/api";
import { type Account, useAuth } from "../lib/auth";
import { ChatWindow, useChat } from "./ChatWindow";

const OPEN_KEY = "sa-chat-open";

function ChatIcon() {
  return (
    <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-9l-5 4v-4H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z" />
      <path d="M8 10h.01M12 10h.01M16 10h.01" strokeWidth="2.6" />
    </svg>
  );
}

/** Conversation du client connecté dans la bulle (montée seulement quand le panneau est ouvert). */
function LauncherChat({ user }: { user: Account }) {
  const chat = useChat(user.id);
  return (
    <>
      <div className="chat-pop-sub small muted">
        {user.prenom} · conversation enregistrée dans votre compte
        {chat.messages.length > 0 && (
          <button className="link small" onClick={chat.clear} disabled={chat.busy}>Effacer</button>
        )}
      </div>
      <div className="chat-pop-body">
        <ChatWindow chat={chat} compact inputId="chat-pop-input" />
      </div>
    </>
  );
}

/** Icône « Assistant passagers » en bas à droite de toutes les pages : ouvre le chat dans un panneau. */
export default function ChatLauncher() {
  const { user, loading } = useAuth();
  const location = useLocation();
  const [open, setOpen] = useState(() => sessionStorage.getItem(OPEN_KEY) === "1");
  const [unread, setUnread] = useState(0);

  useEffect(() => { sessionStorage.setItem(OPEN_KEY, open ? "1" : "0"); }, [open]);
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {   // pastille : notifications de risque de retard non lues
    if (!user) { setUnread(0); return; }
    const load = () => get<{ unread: number }>("/me/notifications").then((r) => setUnread(r.unread)).catch(() => undefined);
    load();
    const t = window.setInterval(load, 60_000);
    return () => window.clearInterval(t);
  }, [user]);

  // la page Assistant affiche déjà le chat en grand ; les pages de connexion ont leur propre formulaire
  if (loading || ["/chatbot", "/connexion", "/inscription"].includes(location.pathname)) return null;
  const next = encodeURIComponent(location.pathname + location.search);

  return (
    <>
      {open && (
        <section className={`chat-pop${user ? "" : " guest"}`} role="dialog" aria-label="Assistant passagers">
          <header className="chat-pop-head">
            <div className="chat-pop-title"><span className="chat-pop-avatar"><ChatIcon /></span> Assistant passagers</div>
            <div className="chat-pop-actions">
              {user && (
                <Link to="/chatbot" className="icon-btn" title="Ouvrir en plein écran" aria-label="Ouvrir en plein écran"
                      onClick={() => setOpen(false)}>⤢</Link>
              )}
              <button className="icon-btn" onClick={() => setOpen(false)} title="Fermer" aria-label="Fermer">✕</button>
            </div>
          </header>
          {user ? <LauncherChat user={user} /> : (
            <div className="chat-pop-guest">
              <p><strong>Bonjour !</strong> Je réponds à vos questions sur les retards, vos droits et les bagages, et je
                réserve vos billets.</p>
              <p className="small muted">Connectez-vous pour discuter : votre conversation et vos réservations sont
                gardées dans votre compte.</p>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <Link to={`/connexion?next=${next}`} className="button" onClick={() => setOpen(false)}>Se connecter</Link>
                <Link to={`/inscription?next=${next}`} className="button secondary-link" onClick={() => setOpen(false)}>
                  Créer un compte
                </Link>
              </div>
            </div>
          )}
        </section>
      )}
      <button className={`chat-fab${open ? " open" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open}
              aria-label={open ? "Fermer l'assistant passagers" : "Ouvrir l'assistant passagers"}
              title="Assistant passagers">
        {open ? <span className="chat-fab-x" aria-hidden="true">✕</span> : <ChatIcon />}
        {!open && unread > 0 && <span className="chat-fab-badge">{unread}</span>}
      </button>
    </>
  );
}
