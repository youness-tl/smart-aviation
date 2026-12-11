import { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { useLocation, useNavigate } from "react-router-dom";
import { get, post } from "../lib/api";
import { useAuth } from "../lib/auth";
import { dateTime } from "../lib/format";
import { RiskBar, StatusBadge, type Tone } from "./ui/StatusBadge";
import { stagger } from "./ui/motion";

export interface PassengerNotification {
  id: number;
  flight: string;
  message: string;
  probability: number;
  niveau: "faible" | "modere" | "eleve";
  created_at: string;
  read: boolean;
}

const TONE: Record<PassengerNotification["niveau"], Tone> = { faible: "good", modere: "warning", eleve: "critical" };
const LABEL = { faible: "Risque faible", modere: "Risque modéré", eleve: "Risque élevé" } as const;
const TITLE = { faible: "Vol à l'heure prévu", modere: "Retard possible", eleve: "Retard probable" } as const;
const POLL_MS = 30_000;
const HORIZON_H = 72;

interface Trip { reference: string; flight: string; destination: string; sched_dep_utc: string; sched_dep_local: string;
                 status: string; upcoming: boolean }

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
  const [trips, setTrips] = useState<Trip[] | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();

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
    load();
    if (!items.length) {                          // liste vide : on explique pourquoi à partir des réservations
      get<{ reservations: Trip[] }>("/me/reservations").then((r) => setTrips(r.reservations)).catch(() => setTrips([]));
    }
    if (news.size) {                              // ouvrir la liste vaut lecture
      post("/me/notifications/read", {}).then(load).catch(() => undefined);
      setUnread(0);
    }
  };

  const go = (to: string) => { setOpen(false); navigate(to); };

  if (!user) return null;
  const upcoming = (trips ?? []).filter((t) => t.status === "CONFIRMED" && t.upcoming)
    .sort((a, b) => a.sched_dep_utc.localeCompare(b.sched_dep_utc));
  const next = upcoming[0];
  const hoursToNext = next ? (new Date(next.sched_dep_utc).getTime() - Date.now()) / 3_600_000 : null;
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
              {trips === null ? (
                <p className="small muted">Vérification de vos voyages…</p>
              ) : next && hoursToNext !== null && hoursToNext > HORIZON_H ? (
                <p className="small muted">
                  Votre prochain vol <span className="code">{next.flight}</span> ({next.destination}, le {next.sched_dep_local})
                  part dans plus de {HORIZON_H} h : l'assistant vous préviendra du risque de retard {HORIZON_H} h avant
                  le départ.
                </p>
              ) : next ? (
                <p className="small muted">
                  Le risque de retard de votre vol <span className="code">{next.flight}</span> est en cours de calcul :
                  la notification arrive dans quelques instants.
                </p>
              ) : (
                <p className="small muted">
                  Vous n'avez pas de vol à venir{(trips ?? []).length ? " (vos réservations concernent des vols déjà partis)" : ""}.
                  Réservez un vol : l'assistant vous préviendra ici si son départ risque d'être retardé.
                </p>
              )}
              <div className="bell-actions center">
                {next ? (
                  <button type="button" className="small" onClick={() => go(`/flight/${next.flight}`)}>
                    Voir le risque du vol {next.flight}
                  </button>
                ) : (
                  <button type="button" className="small" onClick={() => go("/chatbot?q=Je veux réserver un vol")}>
                    Réserver un vol
                  </button>
                )}
                <button type="button" className="ghost small" onClick={() => go("/mon-espace")}>Mes voyages</button>
              </div>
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
                          <button type="button" className="small" onClick={() => go(`/flight/${n.flight}`)}>
                            Voir le détail du vol
                          </button>
                          <button type="button" className="ghost small" onClick={() => go("/mon-espace")}>Mes voyages</button>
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
