import { FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import PlaneHero from "../components/PlaneHero";
import { ApiError, get, type FlightOffer, type Snapshot } from "../lib/api";
import { normalizeFlight, pct } from "../lib/format";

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

const PIPELINE = [
  { step: "Ingestion", tech: "Kafka · AirLabs · OpenSky · BTS" },
  { step: "Lakehouse", tech: "Spark · Delta Lake · MinIO" },
  { step: "Modèles", tech: "scikit-learn · MLflow · DVC" },
  { step: "Orchestration", tech: "Airflow" },
  { step: "Services", tech: "FastAPI · pgvector · Ollama" },
  { step: "Supervision", tech: "Evidently · Prometheus · Grafana" },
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

  const pick = (code: string) => {
    setDest(code);
    if (mode === "STATUS") setMode("ECONOMY");
    search(code, null);
  };

  const c = snapshot?.counts;
  return (
    <div className="home">
      <section className="hero">
        <PlaneHero />
        <div className="hero-content">
          <p className="eyebrow">Smart Aviation · au départ de Casablanca</p>
          <h1 className="hero-title">
            <span>Où voulez-vous</span>
            <strong>voyager ?</strong>
          </h1>
          <p className="hero-lead">
            Trouvez un vol, connaissez son risque de retard avant de partir et posez vos questions à notre assistant.
          </p>

          <div className="hero-tabs" role="tablist" aria-label="Type de recherche">
            {([["ECONOMY", "Économie"], ["BUSINESS", "Affaires"], ["STATUS", "Statut d'un vol"]] as const).map(([m, label]) => (
              <button key={m} role="tab" aria-selected={mode === m} className={mode === m ? "active" : ""}
                      onClick={() => setMode(m)} type="button">{label}</button>
            ))}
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
              {searching ? "…" : <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor"
                                      strokeWidth="2" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" /></svg>}
            </button>
          </form>
          {flightError && <p className="hero-error">Numéro de vol IATA attendu, par exemple AT700.</p>}

          <div className="quick-links">
            <button type="button" onClick={() => setMode("STATUS")}>Statut d'un vol <span>›</span></button>
            <Link to="/chatbot?q=Ma valise est arrivée abîmée, que faire ?">Infos bagages <span>›</span></Link>
            <Link to="/chatbot?q=Mon vol a 4 heures de retard, ai-je droit à une indemnisation ?">Vos droits <span>›</span></Link>
            <Link to="/dashboard">Tableau de bord <span>›</span></Link>
          </div>
        </div>
      </section>

      <div ref={results} className="home-section results-anchor">
        {searchError && <div className="error-box">{searchError}</div>}
        {offers && (
          <section>
            <p className="eyebrow">Résultats</p>
            <h2 className="section-title">Vols vers {offers.name}</h2>
            {offers.list.length === 0 ? (
              <p className="muted">Aucun vol disponible à cette date (la vente ferme 2 h avant le départ). Essayez un autre jour.</p>
            ) : (
              <div className="offer-grid">
                {offers.list.map((o) => {
                  const risk = o.delay_probability;
                  const level = risk === undefined ? "neutral" : risk >= 0.6 ? "critical" : risk >= 0.3 ? "warning" : "good";
                  return (
                    <article key={o.vol_id} className="offer-card">
                      <header>
                        <strong>{o.flight}</strong>
                        <span className="muted small">{o.classe === "BUSINESS" ? "Affaires" : "Économie"}</span>
                      </header>
                      <div className="route"><b>CMN</b><i /><b>{o.arr_iata}</b></div>
                      <div className="small muted">{o.destination}</div>
                      <div className="small">Départ {o.sched_dep_local}</div>
                      <div className="small"><i className={`dot ${level}`} /> Risque de retard {risk === undefined ? "inconnu" : pct(risk)}</div>
                      <footer>
                        <span className="price">{Math.round(o.price_mad).toLocaleString("fr-FR")} MAD</span>
                        <div className="actions">
                          <Link className="ghost" to={`/flight/${o.flight}`}>Détails</Link>
                          <Link className="button" to={`/chatbot?q=${encodeURIComponent(o.book_message)}`}>Réserver</Link>
                        </div>
                      </footer>
                    </article>
                  );
                })}
              </div>
            )}
            <p className="small muted">Programme et réservations simulés (projet de démonstration) : aucun paiement.
              Le risque de retard est une estimation du modèle, pas un statut officiel.</p>
          </section>
        )}
      </div>

      <section className="home-section">
        <div className="stats-band">
          <div><b>{c?.vols_du_jour ?? "—"}</b><span>vols aujourd'hui</span></div>
          <div><b>{c?.departs_24h ?? "—"}</b><span>départs dans les 24 h</span></div>
          <div><b>{destinations.length || 20}</b><span>destinations depuis Casablanca</span></div>
          <div><b>{c && c.routes_evaluees > 0 ? `${c.retards_prevus}/${c.routes_evaluees}` : "—"}</b><span>retards prévus par le modèle</span></div>
          <div><b>{model ?? "—"}</b><span>modèle de prédiction en service</span></div>
        </div>
      </section>

      <section className="home-section">
        <p className="eyebrow">La plateforme</p>
        <h2 className="section-title">Une plateforme, quatre services</h2>
        <div className="service-grid">
          {SERVICES.map((s) => (
            <Link key={s.to} to={s.to} className="service-card">
              <span className="service-icon"><Icon d={s.icon} /></span>
              <h3>{s.title}</h3>
              <p>{s.text}</p>
              <span className="more">Découvrir ›</span>
            </Link>
          ))}
        </div>
      </section>

      <section className="home-section">
        <p className="eyebrow">Sous le capot</p>
        <h2 className="section-title">Comment ça marche</h2>
        <p className="muted" style={{ maxWidth: 760 }}>
          Smart Aviation est une plateforme Big Data et MLOps : les données de vols et de météo sont collectées en continu,
          nettoyées dans un lakehouse, transformées en variables pour un modèle qui prédit les retards de plus de 15 minutes,
          puis servies par une API et surveillées en production.
        </p>
        <ol className="pipeline">
          {PIPELINE.map((p, i) => (
            <li key={p.step}><span className="n">{String(i + 1).padStart(2, "0")}</span><b>{p.step}</b><span>{p.tech}</span></li>
          ))}
        </ol>
      </section>

      <section className="home-section">
        <p className="eyebrow">Destinations</p>
        <h2 className="section-title">Au départ de Casablanca</h2>
        <div className="region-grid">
          {REGIONS.map((r) => (
            <div key={r.name} className="region">
              <h3>{r.name}</h3>
              <div className="chips">
                {r.codes.map((code) => {
                  const name = destinations.find((d) => d.iata === code)?.name ?? code;
                  return <button key={code} type="button" onClick={() => pick(code)}>{name} <span>{code}</span></button>;
                })}
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
