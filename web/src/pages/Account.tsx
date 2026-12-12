import { FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { API_URL, get, post, put } from "../lib/api";
import { type Preferences, useAuth } from "../lib/auth";
import { stagger } from "../components/ui/motion";

interface Reservation {
  id: number;
  reference: string;
  flight: string;
  arr_iata: string;
  destination: string;
  sched_dep_local: string;
  classe_label: string;
  seat: string | null;
  price_mad: number | null;
  status: string;
  upcoming: boolean;
}

const SEAT = { fenetre: "Hublot", couloir: "Couloir", indifferent: "Indifférent" };
const MEAL = { standard: "Standard", vegetarien: "Végétarien", halal: "Halal", sans_gluten: "Sans gluten", enfant: "Enfant" };

function Trips() {
  const [items, setItems] = useState<Reservation[] | null>(null);
  const [showPast, setShowPast] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const load = useCallback(() => {
    get<{ reservations: Reservation[] }>("/me/reservations").then((r) => setItems(r.reservations)).catch(() => setItems([]));
  }, []);
  useEffect(load, [load]);

  const cancel = async (r: Reservation) => {
    if (!window.confirm(`Annuler la réservation ${r.reference} (vol ${r.flight} vers ${r.destination}) ?`)) return;
    try {
      await post(`/me/reservations/${r.id}/cancel`, {});
      setMsg(`Réservation ${r.reference} annulée.`);
      load();
    } catch (e) {
      setMsg((e as Error).message);
    }
  };
  if (items === null) return <p className="muted">Chargement…</p>;
  const upcoming = items.filter((r) => r.upcoming && r.status === "CONFIRMED");
  const others = items.filter((r) => !(r.upcoming && r.status === "CONFIRMED"));
  const row = (r: Reservation, canCancel: boolean) => (
    <tr key={r.id}>
      <td><strong>{r.reference}</strong></td>
      <td><Link to={`/flight/${r.flight}`}>{r.flight}</Link></td>
      <td>{r.destination}</td>
      <td>{r.sched_dep_local}</td>
      <td>{r.classe_label}{r.seat ? `, ${r.seat}` : ""}</td>
      <td className="num">{r.price_mad != null ? `${Math.round(r.price_mad).toLocaleString("fr-FR")} MAD` : "—"}</td>
      <td>{canCancel
        ? <button className="secondary small" onClick={() => cancel(r)}>Annuler</button>
        : <span className="badge">{r.status === "CANCELLED" ? "Annulée" : "Effectuée"}</span>}</td>
    </tr>
  );
  return (
    <>
      {msg && <p className="small" aria-live="polite">{msg}</p>}
      {upcoming.length === 0
        ? <p className="muted">Aucun voyage à venir. <Link to="/chatbot?q=Je%20veux%20un%20billet">Réserver avec l'assistant →</Link></p>
        : <div className="table-wrap"><table><thead><tr><th>Référence</th><th>Vol</th><th>Destination</th>
            <th>Départ (Casablanca)</th><th>Classe, siège</th><th className="num">Prix</th><th /></tr></thead>
            <tbody>{upcoming.map((r) => row(r, true))}</tbody></table></div>}
      {others.length > 0 && (
        <>
          <button className="link small" style={{ marginTop: 10 }} onClick={() => setShowPast(!showPast)}>
            {showPast ? "Masquer l'historique" : `Voir l'historique (${others.length})`}
          </button>
          {showPast && <div className="table-wrap"><table><tbody>{others.map((r) => row(r, false))}</tbody></table></div>}
        </>
      )}
    </>
  );
}

function ProfileForm() {
  const { user, update } = useAuth();
  const [form, setForm] = useState({ prenom: user!.prenom, nom: user!.nom, telephone: user!.telephone ?? "" });
  const [prefs, setPrefs] = useState<Preferences>(user!.preferences);
  const [msg, setMsg] = useState<string | null>(null);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await update({ ...form, preferences: prefs });
      setMsg("Enregistré : l'assistant utilisera ces préférences pour vos prochaines réservations.");
    } catch (err) {
      setMsg((err as Error).message);
    }
  };
  const choice = <K extends keyof Preferences>(k: K, options: Record<string, string>) => (
    <div className="chips" role="radiogroup" aria-label={k}>
      {Object.entries(options).map(([v, label]) => (
        <button type="button" key={v} role="radio" aria-checked={prefs[k] === v}
                className={prefs[k] === v ? "chip active" : "chip"} onClick={() => setPrefs({ ...prefs, [k]: v })}>{label}</button>
      ))}
    </div>
  );
  return (
    <form onSubmit={save} className="auth-form">
      <div className="auth-row">
        <label>Prénom<input required maxLength={100} value={form.prenom} onChange={(e) => setForm({ ...form, prenom: e.target.value })} /></label>
        <label>Nom<input required maxLength={100} value={form.nom} onChange={(e) => setForm({ ...form, nom: e.target.value })} /></label>
      </div>
      <div className="auth-row">
        <label>E-mail<input value={user!.email} disabled /></label>
        <label>Téléphone<input type="tel" maxLength={20} value={form.telephone} onChange={(e) => setForm({ ...form, telephone: e.target.value })} /></label>
      </div>
      <h3>Préférences de voyage</h3>
      <div className="pref-grid">
        <span>Classe</span>{choice("classe", { ECONOMY: "Économie", BUSINESS: "Affaires" })}
        <span>Siège</span>{choice("siege", SEAT)}
        <span>Repas</span>{choice("repas", MEAL)}
      </div>
      <label className="inline small">
        <input type="checkbox" checked={prefs.notifications} onChange={(e) => setPrefs({ ...prefs, notifications: e.target.checked })} />
        Recevoir les notifications de risque de retard de mes vols
      </label>
      <div><button type="submit">Enregistrer</button></div>
      {msg && <p className="small" aria-live="polite" style={{ margin: 0 }}>{msg}</p>}
    </form>
  );
}

function PasswordForm() {
  const [f, setF] = useState({ current: "", next: "", confirm: "" });
  const [msg, setMsg] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (f.next !== f.confirm) { setMsg("Les deux nouveaux mots de passe ne sont pas identiques."); return; }
    try {
      await put("/me/password", { current_password: f.current, new_password: f.next });
      setF({ current: "", next: "", confirm: "" });
      setMsg("Mot de passe modifié ; vos autres appareils ont été déconnectés.");
    } catch (err) {
      setMsg((err as Error).message);
    }
  };
  return (
    <form onSubmit={submit} className="auth-form">
      <label>Mot de passe actuel<input type="password" required autoComplete="current-password" value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} /></label>
      <div className="auth-row">
        <label>Nouveau<input type="password" required minLength={8} autoComplete="new-password" value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} /></label>
        <label>Confirmer<input type="password" required minLength={8} autoComplete="new-password" value={f.confirm} onChange={(e) => setF({ ...f, confirm: e.target.value })} /></label>
      </div>
      <div><button type="submit" className="secondary">Changer le mot de passe</button></div>
      {msg && <p className="small" aria-live="polite" style={{ margin: 0 }}>{msg}</p>}
    </form>
  );
}

/** RGPD : export des données (accès, portabilité) et suppression du compte (effacement). */
function PrivacyCard() {
  const { logout } = useAuth();
  const navigate = useNavigate();
  const [askDelete, setAskDelete] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const download = async () => {
    setError(null);
    const r = await fetch(`${API_URL}/me/data-export`, { credentials: "include" });
    if (!r.ok) { setError("export impossible, réessayez"); return; }
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "smart-aviation-mes-donnees.json" });
    a.click();
    URL.revokeObjectURL(url);
  };
  const remove = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await post("/me/delete", { password, confirmation });
      await logout().catch(() => undefined);
      navigate("/", { replace: true });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <p className="small muted" style={{ marginTop: 0 }}>
        Vos droits (RGPD) : télécharger toutes vos données, ou supprimer votre compte. La suppression efface votre
        identité, vos conversations avec l'assistant et vos alertes ; vos réservations passées restent, sans votre
        nom, pour la comptabilité.
      </p>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button type="button" className="secondary" onClick={download}>Télécharger mes données</button>
        {!askDelete && <button type="button" className="danger" onClick={() => setAskDelete(true)}>Supprimer mon compte</button>}
      </div>
      {askDelete && (
        <form onSubmit={remove} className="auth-form" style={{ marginTop: 12 }}>
          <label>Mot de passe
            <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          </label>
          <label>Tapez SUPPRIMER pour confirmer
            <input value={confirmation} onChange={(e) => setConfirmation(e.target.value)} required />
          </label>
          <div style={{ display: "flex", gap: 8 }}>
            <button type="submit" className="danger" disabled={busy || confirmation.trim().toUpperCase() !== "SUPPRIMER"}>
              {busy ? "Suppression…" : "Supprimer définitivement"}
            </button>
            <button type="button" className="secondary" onClick={() => setAskDelete(false)}>Annuler</button>
          </div>
        </form>
      )}
      {error && <p className="small" role="alert" style={{ color: "var(--status-critical)" }}>{error}</p>}
    </>
  );
}

export default function Account() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Bonjour {user!.prenom}</h1>
          <div className="muted small">Client n°{user!.id} · {user!.email}</div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <Link to="/chatbot" className="button">Parler à l'assistant</Link>
          <button className="secondary" onClick={async () => { await logout(); navigate("/"); }}>Se déconnecter</button>
        </div>
      </div>
      <section className="card stagger-item" style={{ marginBottom: 16, ...stagger(0) }}>
        <div className="card-head"><h2>Mes voyages</h2></div>
        <Trips />
      </section>
      <div className="grid-2">
        <section className="card stagger-item" style={stagger(1)}>
          <div className="card-head"><h2>Mon profil</h2></div>
          <ProfileForm />
        </section>
        <section className="card stagger-item" style={stagger(2)}>
          <div className="card-head"><h2>Sécurité</h2></div>
          <PasswordForm />
        </section>
      </div>
      <section className="card stagger-item" style={{ marginTop: 16, ...stagger(3) }}>
        <div className="card-head"><h2>Mes données personnelles</h2></div>
        <PrivacyCard />
      </section>
    </>
  );
}
