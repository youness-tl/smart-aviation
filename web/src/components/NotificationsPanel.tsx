import { useCallback, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import { get, post } from "../lib/api";
import { dateTime } from "../lib/format";

export interface PassengerNotification {
  id: number;
  flight: string;
  message: string;
  probability: number;
  niveau: "faible" | "modere" | "eleve";
  created_at: string;
  read: boolean;
}

const DOT = { faible: "good", modere: "warning", eleve: "critical" } as const;
const LABEL = { faible: "Risque faible", modere: "Risque modéré", eleve: "Risque élevé" } as const;
const POLL_MS = 30_000;

/** Notifications de risque de retard envoyées par l'assistant au passager (rafraîchies toutes les 30 s). */
export default function NotificationsPanel({ userId }: { userId: number }) {
  const [items, setItems] = useState<PassengerNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(true);
  const [showAll, setShowAll] = useState(false);

  const load = useCallback(() => {
    get<{ unread: number; notifications: PassengerNotification[] }>(`/passengers/${userId}/notifications`)
      .then((r) => { setItems(r.notifications); setUnread(r.unread); })
      .catch(() => undefined);
  }, [userId]);

  useEffect(() => {
    setItems([]);
    setUnread(0);
    setShowAll(false);
    load();
    const t = window.setInterval(load, POLL_MS);
    return () => window.clearInterval(t);
  }, [load]);

  const markRead = async () => {
    await post(`/passengers/${userId}/notifications/read`, {}).catch(() => undefined);
    load();
  };

  if (!items.length) {
    return (
      <div className="notif-panel empty small muted">
        <span className="bell" aria-hidden="true">🔔</span> Aucune notification : l'assistant vous préviendra du risque
        de retard de vos prochains vols (départs dans les 72 h).
      </div>
    );
  }
  const visible = showAll ? items : items.slice(0, 3);
  return (
    <section className="notif-panel" aria-label="Notifications de l'assistant">
      <header>
        <button className="link" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span className="bell" aria-hidden="true">🔔</span> Notifications de l'assistant
          {unread > 0 && <span className="notif-badge">{unread} nouvelle{unread > 1 ? "s" : ""}</span>}
        </button>
        {unread > 0 && <button className="secondary small" onClick={markRead}>Tout marquer comme lu</button>}
      </header>
      {open && (
        <ul>
          {visible.map((n) => (
            <li key={n.id} className={n.read ? "" : "unread"}>
              <div className="notif-meta">
                <span className="badge"><i className={`dot ${DOT[n.niveau]}`} /> {LABEL[n.niveau]}</span>
                <span className="small muted">vol {n.flight} · envoyée le {dateTime(n.created_at)} UTC</span>
              </div>
              <ReactMarkdown>{n.message}</ReactMarkdown>
            </li>
          ))}
          {items.length > 3 && (
            <li className="more">
              <button className="link small" onClick={() => setShowAll(!showAll)}>
                {showAll ? "Afficher moins" : `Afficher les ${items.length} notifications`}
              </button>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}
