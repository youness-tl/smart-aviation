import { useEffect, useState } from "react";
import AirlineChart from "../components/AirlineChart";
import RouteMap, { RouteTable } from "../components/RouteMap";
import StatTile from "../components/StatTile";
import { Skeleton } from "../components/ui/motion";
import { get, type AirlineStat, type LiveStatus } from "../lib/api";
import { dateTime } from "../lib/format";
import { useDashboardSocket } from "../lib/useDashboardSocket";

const LINK = {
  direct: { dot: "good", text: "En direct" },
  connexion: { dot: "neutral", text: "Connexion…" },
  reconnexion: { dot: "warning", text: "Reconnexion…" },
} as const;

function LiveNotice({ live }: { live?: LiveStatus }) {
  if (live?.active) {
    return (
      <div className="notice live" style={{ margin: "16px 0" }}>
        <span className="source-tag live">vols réels</span> Départs de Casablanca relevés chez <strong>AirLabs</strong>
        {live.last_ok_at && <> le {dateTime(live.last_ok_at)} UTC</>} ({live.flights} vols, de{" "}
        {dateTime(live.window_start)} à {dateTime(live.window_end)} UTC ; relevé toutes les heures). Colonne
        « Annoncé » : statut et retard publiés par la compagnie ; « Statut prévu » : prédiction du modèle. Au-delà de
        cette période, le programme <strong>simulé</strong> prend le relais.
      </div>
    );
  }
  return (
    <div className="notice" style={{ margin: "16px 0" }}>
      Le programme des vols est <strong>simulé</strong>
      {live?.configured
        ? <> : le dernier relevé AirLabs a échoué ou date de plus de 3 h{live.last_error && <> ({live.last_error})</>}.</>
        : <> (aucune clé AirLabs dans .env).</>}{" "}
      Le statut « retard prévu » vient du modèle de prédiction, ce n'est pas un retard annoncé par la compagnie.
    </div>
  );
}

function TableSkeleton() {
  return <div aria-hidden="true">{[0, 1, 2, 3, 4, 5].map((i) => <Skeleton key={i} style={{ height: 18, margin: "10px 0" }} />)}</div>;
}

export default function Dashboard() {
  const { snapshot, state, error } = useDashboardSocket();
  const [airlines, setAirlines] = useState<{ source: string; airlines: AirlineStat[] } | null>(null);
  const [airlineError, setAirlineError] = useState<string | null>(null);

  useEffect(() => {
    get<{ source: string; airlines: AirlineStat[] }>("/dashboard/airlines")
      .then(setAirlines).catch((e: Error) => setAirlineError(e.message));
  }, []);

  const c = snapshot?.counts;
  const routes = snapshot?.routes ?? [];
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Tableau de bord</h1>
          <div className="muted small">
            Hub Casablanca (CMN) · mis à jour {dateTime(snapshot?.server_time)} UTC
          </div>
        </div>
        <span className="badge" aria-live="polite">
          <i className={`dot ${LINK[state].dot}`} /> {LINK[state].text}
        </span>
      </div>
      {error && <div className="error-box" style={{ marginBottom: 16 }}>Données momentanément indisponibles : {error}</div>}

      <div className="tiles">
        <StatTile index={0} label="Vols du jour" value={c?.vols_du_jour ?? "—"} hint="programme (UTC)" />
        <StatTile index={1} label="En vol" value={c?.en_vol ?? "—"} hint="partis, pas encore arrivés" />
        <StatTile index={2} label="Départs dans les 24 h" value={c?.departs_24h ?? "—"} />
        <StatTile index={3} label="Retards prévus" value={c ? `${c.retards_prevus} / ${c.routes_evaluees}` : "—"}
                  hint="prochaine liaison de chaque route (modèle)" />
        <StatTile index={4} label="Annulés aujourd'hui" value={c?.annules ?? "—"} />
      </div>

      <div className="grid grid-3-1">
        <section className="card">
          <div className="card-head">
            <h2>Routes et statut prévu</h2>
            <span className="small muted">prédictions du {dateTime(snapshot?.routes_updated_at)} UTC</span>
          </div>
          {routes.length ? <RouteMap routes={routes} /> : (
            <p className="muted">
              {snapshot?.routes_error ? `Prédictions indisponibles : ${snapshot.routes_error}` :
                "Calcul des prédictions des routes en cours (quelques secondes après le démarrage de l'API)…"}
            </p>
          )}
        </section>
        <section className="card">
          <div className="card-head"><h2>Prochains départs</h2></div>
          {routes.length ? <RouteTable routes={routes} /> : <TableSkeleton />}
        </section>
      </div>

      <LiveNotice live={snapshot?.live} />

      <section className="card">
        <div className="card-head">
          <h2>Taux de vols en retard par compagnie</h2>
          <span className="small muted">{airlines?.source}</span>
        </div>
        {airlineError ? <div className="error-box">{airlineError}</div> :
          airlines ? <AirlineChart airlines={airlines.airlines} /> : <p className="muted">Chargement…</p>}
        <p className="small muted" style={{ marginBottom: 0 }}>
          Vol en retard : arrivée avec 15 minutes ou plus de retard (définition du modèle). Données publiques BTS des
          vols intérieurs américains, période d'entraînement du modèle.
        </p>
      </section>
    </>
  );
}
