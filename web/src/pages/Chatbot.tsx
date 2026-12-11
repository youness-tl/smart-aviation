import { useEffect, useRef } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ChatWindow, useChat } from "../components/ChatWindow";
import NotificationsPanel from "../components/NotificationsPanel";
import { useAuth } from "../lib/auth";

export default function Chatbot() {
  const { user } = useAuth();
  const chat = useChat(user!.id);
  const [params, setParams] = useSearchParams();
  const asked = useRef<string | null>(null);
  const q = params.get("q");

  useEffect(() => {   // question transmise par un lien (/chatbot?q=...), même si la page est déjà ouverte
    if (q && chat.loaded && asked.current !== q) {
      asked.current = q;                          // jamais envoyée deux fois (double effet du mode strict)
      setParams({}, { replace: true });
      chat.send(q);
    }
    if (!q) asked.current = null;
  }, [chat.loaded, q]);   // eslint-disable-line react-hooks/exhaustive-deps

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
          <button className="secondary" onClick={chat.clear} disabled={!chat.messages.length || chat.busy}>
            Effacer l'historique
          </button>
        </div>
      </div>
      <NotificationsPanel userId={user!.id} />
      <section className="card chat">
        <ChatWindow chat={chat} inputId="chat-input" />
      </section>
      <p className="small muted">
        Votre conversation est enregistrée dans votre compte (retrouvée sur tous vos appareils). Vols et réservations
        simulés, sans paiement ; l'assistant peut se tromper : vérifiez les sources citées.
      </p>
    </>
  );
}
