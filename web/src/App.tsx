import { FormEvent, useState } from "react";
import { Link, NavLink, Route, Routes, useNavigate } from "react-router-dom";
import ChatLauncher from "./components/ChatLauncher";
import NotificationBell from "./components/NotificationBell";
import { PageTransition } from "./components/ui/motion";
import { RequireAuth, useAuth } from "./lib/auth";
import { normalizeFlight } from "./lib/format";
import Account from "./pages/Account";
import AdminMonitoring from "./pages/AdminMonitoring";
import Analyse from "./pages/Analyse";
import Chatbot from "./pages/Chatbot";
import Dashboard from "./pages/Dashboard";
import Flight from "./pages/Flight";
import Governance from "./pages/Governance";
import Home from "./pages/Home";
import Login from "./pages/Login";

function FlightSearch() {
  const [value, setValue] = useState("");
  const [invalid, setInvalid] = useState(false);
  const navigate = useNavigate();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const flight = normalizeFlight(value);
    setInvalid(!flight);
    if (flight) {
      navigate(`/flight/${flight}`);
      setValue("");
    }
  };
  return (
    <form className="flight-search" onSubmit={submit} role="search">
      <label htmlFor="flight-search" className="sr-only">Numéro de vol</label>
      <input id="flight-search" placeholder="Vol, ex. AT700" value={value} aria-invalid={invalid}
             onChange={(e) => { setValue(e.target.value); setInvalid(false); }}
             title={invalid ? "Numéro de vol IATA attendu, ex. AT700" : undefined} />
      <button type="submit" className="secondary">Voir</button>
    </form>
  );
}

function UserMenu() {
  const { user, loading } = useAuth();
  if (loading) return null;
  if (!user) {
    return (
      <div className="user-menu">
        <Link to="/connexion" className="link-plain">Connexion</Link>
        <Link to="/inscription" className="button small">Inscription</Link>
      </div>
    );
  }
  return (
    <div className="user-menu">
      <NotificationBell />
      <NavLink to="/mon-espace" className="account-link" title="Mon espace client">
        <span className="avatar" aria-hidden="true">{user.prenom.charAt(0).toUpperCase()}</span>{user.prenom}
      </NavLink>
    </div>
  );
}

export default function App() {
  return (
    <>
      <header className="topbar">
        <NavLink to="/" className="brand">
          <img src="/favicon.svg" alt="" width={26} height={26} /> Smart Aviation
        </NavLink>
        <nav aria-label="Navigation principale">
          <NavLink to="/" end>Accueil</NavLink>
          <NavLink to="/dashboard">Tableau de bord</NavLink>
          <NavLink to="/analyse">Analyse</NavLink>
          <NavLink to="/chatbot">Assistant</NavLink>
          <NavLink to="/gouvernance">Gouvernance</NavLink>
          <NavLink to="/admin/monitoring">Supervision</NavLink>
        </nav>
        <FlightSearch />
        <UserMenu />
      </header>
      <main>
        <PageTransition>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/flight/:id" element={<Flight />} />
          <Route path="/analyse" element={<Analyse />} />
          <Route path="/gouvernance" element={<Governance />} />
          <Route path="/chatbot" element={<RequireAuth><Chatbot /></RequireAuth>} />
          <Route path="/connexion" element={<Login mode="login" />} />
          <Route path="/inscription" element={<Login mode="register" />} />
          <Route path="/mon-espace" element={<RequireAuth><Account /></RequireAuth>} />
          <Route path="/admin/monitoring" element={<AdminMonitoring />} />
          <Route path="*" element={<p>Page introuvable. <NavLink to="/">Retour à l'accueil</NavLink></p>} />
        </Routes>
        </PageTransition>
      </main>
      <ChatLauncher />
      <footer>
        Projet de démonstration : programme des vols et réservations simulés, prédictions statistiques indicatives
        (jamais un statut officiel). Fonds de carte © contributeurs OpenStreetMap.
      </footer>
    </>
  );
}
