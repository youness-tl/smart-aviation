import { FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import PlaneHero from "../components/PlaneHero";
import { FlightCard, FlightCardSkeleton } from "../components/ui/FlightCard";
import { Skeleton, stagger } from "../components/ui/motion";
import { SegmentedTabs } from "../components/ui/SegmentedTabs";
import { ApiError, get, type FlightOffer, type Snapshot } from "../lib/api";
import { normalizeFlight } from "../lib/format";

interface Destination { iata: string; name: string }
type Mode = "ECONOMY" | "BUSINESS" | "STATUS";

const REGIONS: { name: string; codes: string[] }[] = [
  { name: "France", codes: ["CDG", "ORY", "LYS", "MRS", "NCE", "TLS", "BOD", "NTE"] },
  { name: "Europe", codes: ["BRU", "GVA", "ZRH", "AMS", "FRA", "MUC", "BER", "LHR", "MAD", "BCN", "LIS", "FCO", "MXP"] },
  { name: "Afrique", codes: ["DSS", "ABJ", "NKC", "BKO", "LOS", "TUN", "CAI"] },
  { name: "Maroc", codes: ["RAK", "AGA", "TNG", "FEZ", "OUD"] },
  { name: "Moyen-Orient et Turquie", codes: ["DXB", "DOH", "JED", "IST"] },
  { name: "Amérique du Nord", codes: ["JFK", "YUL"] },
];

const SERVICES = [
  { to: "/dashboard", title: "Tableau de bord en direct", icon: "M3 13h4v8H3zM10 8h4v13h-4zM17 3h4v18h-4z",
    text: "Vols du jour, carte des routes au départ de Casablanca et taux de retard par compagnie, mis à jour en continu (WebSocket)." },
  { to: "/flight/AT700", title: "Risque de retard par vol", icon: "M12 3a9 9 0 1 0 9 9M12 7v5l3 3",
    text: "Probabilité de retard calculée par un modèle d'apprentissage automatique, avec l'explication des facteurs qui pèsent." },
  { to: "/chatbot", title: "Assistant passagers", icon: "M4 5h16v11H8l-4 4z",
    text: "Droits des passagers, bagages, réservation de billets : un assistant IA (RAG) qui cite ses sources." },
  { to: "/admin/monitoring", title: "Supervision MLOps", icon: "M3 12h4l3-7 4 14 3-7h4",
    text: "Qualité du modèle (AUC), dérive des données, alertes et ré-entraînement automatique." },
];

function isoDay(offset: number): string {
  const d = new Date();
  d.setDate(d.getDate() + offset);
  return d.toLocaleDateString("sv-SE");   // AAAA-MM-JJ dans le fuseau du navigateur
}

function Icon({ d }: { d: string }) {
  return (
    <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.8"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
  );
}

export default function Home() {
  const navigate = useNavigate();
  const [mode, setMode] = useState<Mode>("ECONOMY");
  const [booking, setBooking] = useState(false);   // formulaire de réservation affiché à la demande
  const panel = useRef<HTMLDivElement>(null);
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [dest, setDest] = useState("CDG");
  const [day, setDay] = useState(isoDay(1));
  const [flight, setFlight] = useState("");
  const [flightError, setFlightError] = useState(false);
  const [offers, setOffers] = useState<{ name: string; list: FlightOffer[] } | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const results = useRef<HTMLDivElement>(null);

  useEffect(() => {
    get<{ destinations: Destination[] }>("/booking/destinations").then((r) => setDestinations(r.destinations)).catch(() => undefined);
    get<Snapshot>("/dashboard/summary").then(setSnapshot).catch(() => undefined);
    get<{ model_version: string; model_stage: string }>("/health")
      .then((h) => setModel(`v${h.model_version} (${h.model_stage})`)).catch(() => undefined);
  }, []);

  const search = async (code = dest, date: string | null = day) => {
    setSearching(true);
    setSearchError(null);
    const classe = mode === "BUSINESS" ? "BUSINESS" : "ECONOMY";
    try {
      const r = await get<{ destination: string; offers: FlightOffer[] }>(
        `/booking/offers?dest=${code}&classe=${classe}${date ? `&date=${date}` : ""}`);
      setOffers({ name: r.destination, list: r.offers });
      window.setTimeout(() => results.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
    } catch (e) {
      setSearchError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setSearching(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mode === "STATUS") {
      const code = normalizeFlight(flight);
      setFlightError(!code);
      if (code) navigate(`/flight/${code}`);
      return;
    }
    search();
  };

  const openBooking = (m: Mode = "ECONOMY") => {
    setMode(m);
    setBooking(true);
    window.setTimeout(() => panel.current?.querySelector<HTMLElement>("select, input")?.focus(), 60);
  };

  const pick = (code: string) => {
    setDest(code);
    setBooking(true);
    if (mode === "STATUS") setMode("ECONOMY");
    search(code, null);
  };

  const c = snapshot?.counts;
  return (
    <div className="home">
      <section className="hero">
        <PlaneHero />
        <div className="hero-content">
          <p className="hero-pill"><i className="live-dot" /> {c ? `${c.departs_24h} départs dans les 24 h` : "Au départ de Casablanca"} · prédiction en direct</p>
          <h1 className="hero-title">
            Où voulez-vous <em>voyager</em>&nbsp;?
          </h1>
          <p className="hero-lead">
            Trouvez un vol, connaissez son risque de retard avant de partir et posez vos questions à notre assistant.
          </p>

          {!booking ? (
            <div className="hero-cta">
              <button type="button" className="cta-primary" onClick={() => openBooking("ECONOMY")}>
                <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true">
                  <path d="M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z" />
                </svg>
                Réserver un vol
              </button>
              <button type="button" className="cta-secondary" onClick={() => openBooking("STATUS")}>Statut d'un vol</button>
            </div>
          ) : (
          <div ref={panel} className="booking-panel" role="region" aria-label="Réserver un vol">
          <div className="booking-panel-head">
          <SegmentedTabs label="Type de recherche" value={mode} onChange={setMode}
                         options={[["ECONOMY", "Économie"], ["BUSINESS", "Affaires"], ["STATUS", "Statut d'un vol"]] as const} />
          <button type="button" className="icon-btn booking-close" aria-label="Fermer la réservation"
                  onClick={() => setBooking(false)}>×</button>
          </div>

          <form className="hero-form" onSubmit={submit}>
            {mode === "STATUS" ? (
              <label className="field wide">
                <span>Numéro de vol</span>
                <input value={flight} placeholder="ex. AT700" aria-invalid={flightError}
                       onChange={(e) => { setFlight(e.target.value); setFlightError(false); }} />
              </label>
            ) : (
              <>
                <label className="field where">
                  <span>Où ?</span>
                  <select value={dest} onChange={(e) => setDest(e.target.value)}>
                    {(destinations.length ? destinations : [{ iata: "CDG", name: "Paris-Charles de Gaulle" }]).map((d) => (
                      <option key={d.iata} value={d.iata}>{d.name} ({d.iata})</option>
                    ))}
                  </select>
                </label>
                <div className="field static">
                  <span>Depuis</span>
                  <div>Casablanca (CMN)</div>
                </div>
                <label className="field narrow">
                  <span>Date</span>
                  <input type="date" value={day} min={isoDay(0)} max={isoDay(13)} onChange={(e) => setDay(e.target.value)} />
                </label>
              </>
            )}
            <button type="submit" className="go" aria-label={mode === "STATUS" ? "Voir le statut du vol" : "Rechercher des vols"}
                    disabled={searching}>
              {searching ? <span className="spinner" aria-hidden="true" /> : <svg viewBox="0 0 24 24" width="20" height="20" fill="none"
                    stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
                    <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>}
              <span className="go-label">{mode === "STATUS" ? "Voir" : "Rechercher"}</span>
            </button>
          </form>
          {flightError && <p className="hero-error">Numéro de vol IATA attendu, par exemple AT700.</p>}
          </div>
          )}

        </div>
      </section>

      <div ref={results} className="home-section results-anchor">
        {searchError && <div className="error-box">{searchError}</div>}
        {searching && !offers && (
          <section aria-busy="true">
            <p className="eyebrow">Recherche</p>
            <h2 className="section-title">Recherche des vols…</h2>
            <div className="flight-grid">{[0, 1, 2].map((i) => <FlightCardSkeleton key={i} />)}</div>
          </section>
        )}
        {offers && (
          <section aria-busy={searching}>
            <p className="eyebrow">Résultats</p>
            <h2 className="section-title">Vols vers {offers.name}</h2>
            {offers.list.length === 0 ? (
              <p className="muted">Aucun vol disponible à cette date (la vente ferme 2 h avant le départ). Essayez un autre jour.</p>
            ) : (
              <div className="flight-grid" key={`${offers.name}-${mode}-${day}`}>
                {offers.list.map((o, i) => (
                  <FlightCard key={o.vol_id} offer={o} style={stagger(i)} actions={<>
                    <Link className="ghost" to={`/flight/${o.flight}`}>Détails</Link>
                    <Link className="button" to={`/chatbot?q=${encodeURIComponent(o.book_message)}`}>Réserver</Link>
                  </>} />
                ))}
              </div>
            )}
            <p className="small muted">Programme et réservations simulés (projet de démonstration) : aucun paiement.
              Le risque de retard est une estimation du modèle, pas un statut officiel.</p>
          </section>
        )}
      </div>

      <section className="home-section">
        <div className="kpi-row">
          {[
            [c?.vols_du_jour, "vols aujourd'hui", "M2 16l20-6-20-6 4 6z"],
            [c?.departs_24h, "départs dans les 24 h", "M12 7v5l3 3M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18"],
            [destinations.length || undefined, "destinations depuis CMN", "M12 21s-7-6.5-7-12a7 7 0 1 1 14 0c0 5.5-7 12-7 12zM12 11.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5"],
            [c && c.routes_evaluees > 0 ? `${c.retards_prevus}/${c.routes_evaluees}` : c ? "0" : undefined, "retards prévus par le modèle", "M12 9v4M12 17h.01M10.3 3.9 2.4 18a2 2 0 0 0 1.7 3h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0"],
            [model ?? undefined, "modèle en service", "M4 7h16M4 12h16M4 17h10"],
          ].map(([v, label, icon], i) => (
            <div key={label as string} className="kpi stagger-item" style={stagger(i)}>
              <span className="kpi-icon"><Icon d={icon as string} /></span>
              <b className="num">{v ?? <Skeleton kind="value" width={56} />}</b>
              <span>{label as string}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="home-section">
        <p className="eyebrow">La plateforme</p>
        <h2 className="section-title">Une plateforme, quatre services</h2>
        <div className="service-grid">
          {SERVICES.map((s, i) => (
            <Link key={s.to} to={s.to} className="service-card stagger-item" style={stagger(i)}>
              <span className="service-icon"><Icon d={s.icon} /></span>
              <h3>{s.title}</h3>
              <p>{s.text}</p>
              <span className="more">Découvrir <span aria-hidden="true">→</span></span>
            </Link>
          ))}
        </div>
      </section>

      <section className="home-section">
        <p className="eyebrow">Destinations</p>
        <h2 className="section-title">Au départ de Casablanca</h2>
        <div className="region-grid">
          {REGIONS.map((r, ri) => (
            <div key={r.name} className="region stagger-item" style={stagger(ri)}>
              <h3>{r.name}</h3>
              <div className="chips">
                {r.codes.map((code) => {
                  const name = destinations.find((d) => d.iata === code)?.name ?? code;
                  return <button key={code} type="button" onClick={() => pick(code)}><span className="code">{code}</span>{name}</button>;
                })}
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
