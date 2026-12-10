import { FormEvent, useCallback, useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import StatTile from "../components/StatTile";
import { ApiError, get, post, type Monitoring, type RetrainStatus, type WebConfig } from "../lib/api";
import { ALERT_LEVEL_LABEL, num, pct } from "../lib/format";

const TOKEN_KEY = "sa-admin-token";
const FINAL = new Set(["success", "failed"]);

function AucTip({ active, payload }: { active?: boolean; payload?: { payload: { day: string; auc: number } }[] }) {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;
  return <div className="chart-tooltip"><div className="t">{d.day}</div>AUC <strong>{num(d.auc, 3)}</strong></div>;
}

interface NotifyRun {
  reservations: number;
  flights: number;
  created: number;
  created_by_level: Record<"faible" | "modere" | "eleve", number>;
  horizon_h: number;
  ran_at: string;
}
interface NotifyStatus {
  last_run: NotifyRun | null;
  interval_s: number;
  horizon_h: number;
  totals: Record<string, { notifications: number; clients: number }>;
}

/** Notifications de risque de retard aux clients : bilan et envoi immédiat. */
function NotifyCard({ token }: { token: string }) {
  const [status, setStatus] = useState<NotifyStatus | null>(null);
  const [run, setRun] = useState<NotifyRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const headers = { "X-Admin-Token": token };
  const load = useCallback(() => {
    get<NotifyStatus>("/admin/notify-delays", { "X-Admin-Token": token }).then(setStatus).catch(() => undefined);
  }, [token]);
  useEffect(load, [load]);

  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      setRun(await post<NotifyRun>("/admin/notify-delays", {}, headers));
      load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const t = status?.totals ?? {};
  const total = (k: string) => t[k]?.notifications ?? 0;
  return (
    <section className="card" style={{ marginTop: 16 }}>
      <div className="card-head"><h2>Notifications de risque de retard aux clients</h2></div>
      <p className="small muted" style={{ marginTop: 0 }}>
        L'assistant prévient chaque client dont le vol part dans les {status?.horizon_h ?? 72} h : une prédiction par vol,
        un message par réservation, envoyé à nouveau seulement si le niveau de risque change. Envoi automatique
        toutes les {Math.round((status?.interval_s ?? 900) / 60)} min ; les messages apparaissent dans l'Assistant
        (passagers fictifs : ni e-mail ni SMS).
      </p>
      <div className="tiles" style={{ marginBottom: 12 }}>
        <div className="tile"><div className="label">Risque faible</div><div className="value">{total("faible")}</div>
          <div className="hint"><i className="dot good" /> notifications envoyées</div></div>
        <div className="tile"><div className="label">Risque modéré</div><div className="value">{total("modere")}</div>
          <div className="hint"><i className="dot warning" /> notifications envoyées</div></div>
        <div className="tile"><div className="label">Risque élevé</div><div className="value">{total("eleve")}</div>
          <div className="hint"><i className="dot critical" /> notifications envoyées</div></div>
      </div>
      <button onClick={send} disabled={busy}>{busy ? "Envoi en cours…" : "Envoyer les notifications maintenant"}</button>
      {error && <div className="error-box" style={{ marginTop: 12 }}>{error}</div>}
      {(run ?? status?.last_run) && (() => {
        const r = (run ?? status?.last_run)!;
        return (
          <p className="small" aria-live="polite" style={{ marginBottom: 0 }}>
            Dernier envoi : {r.reservations} réservations sur {r.flights} vols examinées, <strong>{r.created} nouvelles
            notifications</strong> (faible {r.created_by_level.faible}, modéré {r.created_by_level.modere}, élevé{" "}
            {r.created_by_level.eleve}).{r.created === 0 && " Tous les clients concernés ont déjà été prévenus de leur niveau de risque actuel."}
          </p>
        );
      })()}
    </section>
  );
}

export default function AdminMonitoring() {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) ?? "");
  const [draft, setDraft] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [config, setConfig] = useState<WebConfig | null>(null);
  const [mon, setMon] = useState<Monitoring | null>(null);
  const [force, setForce] = useState(false);
  const [run, setRun] = useState<RetrainStatus | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const headers = { "X-Admin-Token": token };

  useEffect(() => { get<WebConfig>("/web/config").then(setConfig).catch(() => undefined); }, []);

  const loadMonitoring = useCallback(() => {
    if (!token) return;
    get<Monitoring>("/admin/monitoring", { "X-Admin-Token": token }).then(setMon).catch((e: Error) => {
      if (e instanceof ApiError && e.status === 401) { sessionStorage.removeItem(TOKEN_KEY); setToken(""); setAuthError("Jeton refusé."); }
    });
  }, [token]);
  useEffect(loadMonitoring, [loadMonitoring]);

  useEffect(() => {   // suivi du réentraînement toutes les 5 s jusqu'à la fin
    if (!run || FINAL.has(run.state)) return;
    const t = window.setTimeout(() => {
      get<RetrainStatus>(`/admin/retrain/${encodeURIComponent(run.dag_run_id)}`, headers)
        .then((r) => { setRun(r); if (FINAL.has(r.state)) loadMonitoring(); })
        .catch((e: Error) => setRunError(e.message));
    }, 5000);
    return () => window.clearTimeout(t);
  }, [run]);   // eslint-disable-line react-hooks/exhaustive-deps

  const login = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await get("/admin/check", { "X-Admin-Token": draft });
      sessionStorage.setItem(TOKEN_KEY, draft);
      setToken(draft);
      setDraft("");
      setAuthError(null);
    } catch (err) {
      setAuthError(err instanceof ApiError && err.status === 503 ? err.message : "Jeton refusé.");
    }
  };
  const trigger = async () => {
    setRunError(null);
    try {
      setRun(await post<RetrainStatus>("/admin/trigger-retrain", { force }, headers));
    } catch (e) {
      setRunError((e as Error).message);
    }
  };

  if (!token) {
    return (
      <>
        <h1>Supervision MLOps</h1>
        <section className="card" style={{ maxWidth: 460 }}>
          <h2>Accès administrateur</h2>
          {config && !config.admin_enabled ? (
            <p className="muted">Administration désactivée : définir <code>ADMIN_TOKEN</code> dans le fichier <code>.env</code> puis redémarrer l'API.</p>
          ) : (
            <form onSubmit={login} className="stack">
              <label htmlFor="admin-token">Jeton d'administration (ADMIN_TOKEN du fichier .env)</label>
              <input id="admin-token" type="password" autoComplete="off" value={draft} onChange={(e) => setDraft(e.target.value)} />
              <button type="submit" disabled={!draft}>Se connecter</button>
              {authError && <div className="error-box">{authError}</div>}
            </form>
          )}
        </section>
      </>
    );
  }

  const level = mon?.alert_level ?? 0;
  const grafana = config ? `${config.grafana_url}${config.grafana_dashboard}?orgId=1&kiosk&refresh=1m` : null;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Supervision MLOps</h1>
          <div className="muted small">Dernier rapport de surveillance : {mon?.run_date ?? "—"} (dag_drift_monitoring)</div>
        </div>
        <button className="secondary" onClick={() => { sessionStorage.removeItem(TOKEN_KEY); setToken(""); }}>Se déconnecter</button>
      </div>

      <div className="tiles">
        <StatTile label="AUC actuelle" value={<span className={mon?.auc != null && mon.auc < 0.75 ? "text-critical" : ""}>{num(mon?.auc, 3)}</span>}
                  hint="seuil d'alerte 0,75" />
        <StatTile label="Score de dérive" value={pct(mon?.drift_score)} hint={`${mon?.n_drifted_features ?? "—"} colonnes en dérive`} />
        <StatTile label="Valeurs manquantes max." value={pct(mon?.max_null_rate, 1)} hint="alerte au-delà de 5 %" />
        <StatTile label="Alertes" value={<span className="badge"><i className={`dot ${level === 2 ? "critical" : level === 1 ? "warning" : "good"}`} />{ALERT_LEVEL_LABEL[level]}</span>} />
      </div>

      <div className="grid grid-2">
        <section className="card">
          <h2>AUC par jour de vol</h2>
          <ResponsiveContainer width="100%" height={240}>
            <LineChart data={mon?.daily_auc ?? []} margin={{ top: 8, right: 16, bottom: 4, left: 0 }}>
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="day" stroke="var(--axis)" tick={{ fill: "var(--text-secondary)", fontSize: 12 }} tickFormatter={(d: string) => d.slice(5)} />
              <YAxis domain={[0.5, 1]} stroke="var(--axis)" tick={{ fill: "var(--text-secondary)", fontSize: 12 }} width={40} />
              <ReferenceLine y={0.75} stroke="var(--status-critical)" strokeDasharray="5 4"
                             label={{ value: "seuil 0,75", position: "insideTopRight", fill: "var(--text-secondary)", fontSize: 11 }} />
              <Tooltip content={<AucTip />} />
              <Line dataKey="auc" stroke="var(--series-1)" strokeWidth={2} dot={{ r: 4 }} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </section>
        <section className="card">
          <h2>Colonnes qui dérivent le plus</h2>
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={mon?.top_drift ?? []} layout="vertical" margin={{ top: 4, right: 16, bottom: 4, left: 4 }} barCategoryGap={2}>
              <CartesianGrid horizontal={false} stroke="var(--grid)" />
              <XAxis type="number" stroke="var(--axis)" tick={{ fill: "var(--text-secondary)", fontSize: 12 }} />
              <YAxis type="category" dataKey="feature" width={170} interval={0} stroke="var(--axis)" tick={{ fill: "var(--text-secondary)", fontSize: 11 }} />
              <Tooltip formatter={(v: number) => [num(v, 3), "score de dérive"]} contentStyle={{ background: "var(--surface-1)", border: "1px solid var(--border)" }} />
              <Bar dataKey="score" fill="var(--series-1)" radius={[0, 4, 4, 0]} maxBarSize={16} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <p className="small muted" style={{ margin: 0 }}>Score Evidently (Wasserstein / Jensen-Shannon) ; dérive au-delà de 0,1.</p>
        </section>
      </div>

      <NotifyCard token={token} />

      <section className="card" style={{ margin: "16px 0" }}>
        <div className="card-head"><h2>Ré-entraînement</h2></div>
        <p className="small muted" style={{ marginTop: 0 }}>
          Lance <code>dag_retrain_trigger</code> dans Airflow : contrôle des données, entraînement d'un candidat,
          promotion seulement s'il gagne au moins 0,01 d'AUC.
        </p>
        <div style={{ display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap" }}>
          <button onClick={trigger} disabled={!!run && !FINAL.has(run.state)}>Déclencher ré-entraînement</button>
          <label className="inline small">
            <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
            même si les données n'ont pas changé
          </label>
        </div>
        {runError && <div className="error-box" style={{ marginTop: 12 }}>{runError}</div>}
        {run && (
          <div style={{ marginTop: 12 }} aria-live="polite">
            <span className="badge">
              <i className={`dot ${run.state === "success" ? "good" : run.state === "failed" ? "critical" : "warning"}`} />
              {run.dag_run_id} : {run.state}
            </span>
            {run.verdict && <p style={{ marginBottom: 0 }}>{run.verdict}</p>}
            {run.tasks && (
              <p className="small muted">{Object.entries(run.tasks).map(([t, s]) => `${t} : ${s ?? "en attente"}`).join(" · ")}</p>
            )}
          </div>
        )}
      </section>

      <section className="card iframe-wrap">
        <div className="card-head">
          <h2>Grafana — Qualité ML</h2>
          {grafana && <a href={grafana.replace("&kiosk", "")} target="_blank" rel="noreferrer" className="small">Ouvrir dans Grafana ↗</a>}
        </div>
        {grafana ? <iframe title="Tableau de bord Grafana Smart Aviation" src={grafana} loading="lazy" /> : <p className="muted">Chargement…</p>}
        <p className="small muted">Si le cadre demande une connexion, connectez-vous à Grafana (compte admin du fichier .env).</p>
      </section>
    </>
  );
}
