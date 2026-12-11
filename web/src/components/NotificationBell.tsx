import { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Link, useLocation } from "react-router-dom";
import { get, post } from "../lib/api";
import { useAuth } from "../lib/auth";
import { dateTime } from "../lib/format";
import type { PassengerNotification } from "./NotificationsPanel";
import { RiskBar, StatusBadge, type Tone } from "./ui/StatusBadge";
import { stagger } from "./ui/motion";

const TONE: Record<PassengerNotification["niveau"], Tone> = { faible: "good", modere: "warning", eleve: "critical" };
const LABEL = { faible: "Risque faible", modere: "Risque modéré", eleve: "Risque élevé" } as const;
const TITLE = { faible: "Vol à l'heure prévu", modere: "Retard possible", eleve: "Retard probable" } as const;
const POLL_MS = 30_000;

function ago(iso: string): string {
  const min = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (min < 1) return "à l'instant";
  if (min < 60) return `il y a ${min} min`;
  if (min < 24 * 60) return `il y a ${Math.round(min / 60)} h`;
  return `le ${dateTime(iso)} UTC`;
}

/** Cloche de l'en-tête (client connecté) : pastille du nombre de notifications non lues ; un clic ouvre la liste,
 *  un clic sur une notification en affiche le détail (message de l'assistant, probabilité, lien vers le vol). */
export default function NotificationBell() {
  const { user } = useAuth();
  const { pathname } = useLocation();
  const [items, setItems] = useState<PassengerNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [fresh, setFresh] = useState<Set<number>>(new Set());   // non lues au moment de l'ouverture
  const root = useRef<HTMLDivElement>(null);

  const load = useCallback(() => {
    get<{ unread: number; notifications: PassengerNotification[] }>("/me/notifications")
      .then((r) => { setItems(r.notifications); setUnread(r.unread); })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (!user) return;
    load();
    const t = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(t);
  }, [user, load]);

  useEffect(() => { setOpen(false); }, [pathname]);

  useEffect(() => {                               // fermeture : clic à l'extérieur ou Échap
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);

  const toggle = () => {
    if (open) { setOpen(false); return; }
    const news = new Set(items.filter((n) => !n.read).map((n) => n.id));
    setFresh(news);
    setExpanded(items.find((n) => !n.read)?.id ?? null);   // la plus récente non lue s'ouvre directement
    setOpen(true);
    if (news.size) {                              // ouvrir la liste vaut lecture
      post("/me/notifications/read", {}).then(load).catch(() => undefined);
      setUnread(0);
    }
  };

  if (!user) return null;
  return (
    <div className="notif-bell" ref={root}>
      <button type="button" className={`bell-btn${unread ? " has-unread" : ""}`} onClick={toggle} aria-expanded={open}
              aria-haspopup="dialog"
              aria-label={unread ? `Notifications : ${unread} non lue${unread > 1 ? "s" : ""}` : "Notifications"}>
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.9"
             strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9" /><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {unread > 0 && <span className="bell-count">{unread > 9 ? "9+" : unread}</span>}
      </button>

      {open && (
        <div className="bell-pop" role="dialog" aria-label="Notifications de retard">
          <header className="bell-pop-head">
            <div>
              <strong>Notifications</strong>
              <span className="small muted">Risque de retard de vos vols (départs dans les 72 h)</span>
            </div>
          </header>

          {items.length === 0 ? (
            <div className="bell-empty">
              <p><strong>Aucune notification</strong></p>
              <p className="small muted">L'assistant vous préviendra ici si un de vos prochains vols risque d'être retardé.</p>
              <Link to="/chatbot" className="button small">Réserver un vol</Link>
            </div>
          ) : (
            <ul className="bell-list">
              {items.map((n, i) => {
                const isOpen = expanded === n.id;
                return (
                  <li key={n.id} className={`bell-item stagger-item${fresh.has(n.id) ? " fresh" : ""}${isOpen ? " open" : ""}`}
                      style={stagger(i)}>
                    <button type="button" className="bell-item-head" aria-expanded={isOpen}
                            onClick={() => setExpanded(isOpen ? null : n.id)}>
                      <span className={`bell-dot ${TONE[n.niveau]}`} aria-hidden="true" />
                      <span className="bell-item-text">
                        <span className="bell-item-title">{TITLE[n.niveau]} · <span className="code">{n.flight}</span></span>
                        <span className="small muted">{ago(n.created_at)}{fresh.has(n.id) && " · nouvelle"}</span>
                      </span>
                      <StatusBadge tone={TONE[n.niveau]}>{LABEL[n.niveau]}</StatusBadge>
                    </button>
                    {isOpen && (
                      <div className="bell-detail">
                        <RiskBar probability={n.probability} label={`Probabilité de retard du vol ${n.flight}`} />
                        <div className="bell-message"><ReactMarkdown>{n.message}</ReactMarkdown></div>
                        <div className="bell-actions">
                          <Link to={`/flight/${n.flight}`} className="button small">Voir le détail du vol</Link>
                          <Link to="/mon-espace" className="ghost small">Mes voyages</Link>
                        </div>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          <footer className="bell-pop-foot small muted">
            Estimation du modèle, pas un statut officiel de la compagnie.
          </footer>
        </div>
      )}
    </div>
  );
}
