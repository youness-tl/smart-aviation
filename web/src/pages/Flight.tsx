import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import ExplanationChart from "../components/ExplanationChart";
import RiskGauge from "../components/RiskGauge";
import { Skeleton, stagger } from "../components/ui/motion";
import { ApiError, post, type DelayPrediction } from "../lib/api";
import { CONFIDENCE_LABEL, dateTime, normalizeFlight } from "../lib/format";

const POLL_MS = 30_000;
const SOURCE = { request: "requête", postgres: "programme PostgreSQL", airlabs: "AirLabs" } as Record<string, string>;

export default function Flight() {
  const { id = "" } = useParams();
  const flight = normalizeFlight(id);
  const [data, setData] = useState<DelayPrediction | null>(null);
  const [error, setError] = useState<{ status: number; message: string } | null>(null);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);

  const load = useCallback(async () => {
    if (!flight) return;
    try {
      const p = await post<DelayPrediction>("/predict/delay?explain=true", { flight_iata: flight });
      setData(p);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? { status: e.status, message: e.message } : { status: 0, message: String(e) });
    } finally {
      setCheckedAt(new Date());
    }
  }, [flight]);

  useEffect(() => {
    setData(null);
    setError(null);
    load();
    const t = window.setInterval(load, POLL_MS);   // statut rafraîchi toutes les 30 s
    return () => window.clearInterval(t);
  }, [load]);

  if (!flight) return <div className="error-box">« {id} » n'est pas un numéro de vol IATA (ex. AT700, AF1234).</div>;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Vol <span className="code">{flight}</span></h1>
          {data && <div className="muted">{data.dep_iata} → {data.arr_iata} · départ prévu {dateTime(data.sched_dep_utc)} UTC</div>}
        </div>
        <span className="small muted">
          Actualisé toutes les 30 s{checkedAt && ` · dernière vérification ${checkedAt.toLocaleTimeString("fr-FR")}`}
        </span>
      </div>

      {error && (
        <div className="error-box" style={{ marginBottom: 16 }}>
          {error.status === 404 ? <>Vol introuvable dans le programme : {error.message}. <Link to="/dashboard">Voir les vols du tableau de bord</Link>.</> :
            error.status === 503 ? <>Le modèle est momentanément indisponible ({error.message}).</> :
              <>Erreur : {error.message}</>}
        </div>
      )}
      {!data && !error && (
        <div className="grid grid-2" aria-busy="true">
          {[0, 1].map((i) => (
            <section key={i} className="card">
              <Skeleton kind="title" /><Skeleton kind="value" width="100%" style={{ height: 160 }} />
              <Skeleton width="80%" /><Skeleton width="65%" /><Skeleton width="72%" />
            </section>
          ))}
          <span className="sr-only">Calcul de la prédiction…</span>
        </div>
      )}

      {data && (
        <div className="grid grid-2">
          <section className="card stagger-item" style={stagger(0)}>
            <h2>Risque de retard</h2>
            <RiskGauge probability={data.probability} threshold={data.decision_threshold} />
            <dl className="facts" style={{ marginTop: 16 }}>
              <dt>Prévision</dt>
              <dd>{data.is_delayed ? <strong className="text-critical">Retard probable</strong> : <strong className="text-good">Pas de retard prévu</strong>}</dd>
              {data.is_delayed === 1 && <><dt>Retard estimé</dt><dd>environ {data.delay_minutes_predicted} min</dd></>}
              <dt>Confiance</dt><dd>{CONFIDENCE_LABEL[data.confidence]} (écart au seuil)</dd>
              <dt>Horaire</dt><dd>{SOURCE[data.schedule_source] ?? data.schedule_source}</dd>
              <dt>Météo</dt><dd>{data.weather_available ? "prévision Open-Meteo à l'heure du vol" : "indisponible (valeurs typiques)"}</dd>
              <dt>Modèle</dt><dd>v{data.model_version} ({data.model_stage}) · {data.inference_ms} ms</dd>
            </dl>
            {data.missing_features.length > 0 && (
              <p className="small muted">Données manquantes, remplacées par des valeurs typiques : {data.missing_features.join(", ")}.</p>
            )}
          </section>
          <section className="card stagger-item" style={stagger(1)}>
            <h2>Pourquoi ce niveau de risque ?</h2>
            <p className="small muted" style={{ marginTop: 0 }}>
              Effet de chaque variable sur la probabilité de CE vol, comparé à un vol typique (médiane des vols
              d'entraînement). Explication approchée : les variables sont examinées une par une.
            </p>
            <ExplanationChart items={data.explanation ?? []} />
          </section>
        </div>
      )}
      <div className="notice" style={{ marginTop: 16 }}>
        Estimation statistique, pas un statut officiel : consultez votre compagnie pour l'état réel du vol.
        Le modèle a une performance modeste (AUC 0,63) ; voir la page Supervision.
      </div>
    </>
  );
}
