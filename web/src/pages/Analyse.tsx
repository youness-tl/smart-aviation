import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import StatTile from "../components/StatTile";
import { Skeleton, stagger } from "../components/ui/motion";
import { get } from "../lib/api";
import { num, pct } from "../lib/format";

/** Cube Gold (Spark SQL GROUP BY CUBE) : GET /analytics/cube. */
type Dim = "compagnie" | "aeroport_depart" | "jour_semaine" | "periode" | "meteo_depart";
type Sort = "vols" | "taux_retard" | "taux_annulation" | "retard_moyen_min" | "retard_p90_min";
interface Cell extends Partial<Record<Dim, string>> {
  vols: number;
  annules: number;
  taux_annulation: number;
  vols_retardes: number;
  taux_retard: number | null;
  retard_moyen_min: number | null;
  retard_p90_min: number | null;
  part_retard_meteo: number | null;
}
interface CubeResponse { dimensions: Dim[]; rows: Cell[]; source: string }

const DIMS: { key: Dim; label: string }[] = [
  { key: "compagnie", label: "Compagnie" },
  { key: "aeroport_depart", label: "Aéroport de départ" },
  { key: "jour_semaine", label: "Jour de la semaine" },
  { key: "periode", label: "Tranche horaire" },
  { key: "meteo_depart", label: "Météo au départ" },
];
const SORTS: { key: Sort; label: string }[] = [
  { key: "vols", label: "Nombre de vols" },
  { key: "taux_retard", label: "Taux de retard" },
  { key: "taux_annulation", label: "Taux d'annulation" },
  { key: "retard_moyen_min", label: "Retard moyen" },
  { key: "retard_p90_min", label: "Retard p90" },
];
const AIRLINES: Record<string, string> = {
  AA: "American", AS: "Alaska", B6: "JetBlue", DL: "Delta", F9: "Frontier", G4: "Allegiant", HA: "Hawaiian",
  MQ: "Envoy", NK: "Spirit", OH: "PSA", OO: "SkyWest", UA: "United", WN: "Southwest", YX: "Republic", "9E": "Endeavor",
};

/** Les valeurs du cube portent un préfixe d'ordre (« 2-matin (6h-12h) ») : on l'enlève à l'affichage. */
const show = (d: Dim, v: string | undefined) =>
  v == null ? "" : d === "compagnie" ? `${v} · ${AIRLINES[v] ?? v}` : v.replace(/^\d-/, "");

export default function Analyse() {
  const [dims, setDims] = useState<Dim[]>(["compagnie"]);
  const [filters, setFilters] = useState<Partial<Record<Dim, string>>>({});
  const [sort, setSort] = useState<Sort>("taux_retard");
  const [data, setData] = useState<CubeResponse | null>(null);
  const [total, setTotal] = useState<Cell | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    get<CubeResponse>("/analytics/cube?dims=&min_vols=0&limit=1").then((r) => setTotal(r.rows[0] ?? null))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const q = new URLSearchParams({ dims: dims.join(","), sort, limit: "40", min_vols: "30" });
    Object.entries(filters).forEach(([k, v]) => v && q.set(k, v));
    setData(null);
    setError(null);
    get<CubeResponse>(`/analytics/cube?${q}`).then(setData).catch((e) => setError((e as Error).message));
  }, [dims, filters, sort]);

  const toggle = (d: Dim) => {
    if (dims.includes(d)) {
      setDims(dims.filter((x) => x !== d));
      setFilters(({ [d]: _drop, ...rest }) => rest);
    } else setDims(DIMS.map((x) => x.key).filter((k) => k === d || dims.includes(k)));
  };
  /** Forer : fixer la valeur cliquée et ouvrir la dimension suivante non encore choisie. */
  const drill = (d: Dim, v: string) => {
    setFilters((f) => ({ ...f, [d]: v }));
    const next = DIMS.map((x) => x.key).find((k) => !dims.includes(k));
    if (next) setDims(DIMS.map((x) => x.key).filter((k) => k === next || dims.includes(k)));
  };

  const free = dims.filter((d) => !filters[d]);
  const chart = useMemo(() => (data?.rows ?? []).slice(0, 12).map((r) => ({
    name: free.map((d) => show(d, r[d])).join(" · ") || "Total",
    retard: Math.round((r.taux_retard ?? 0) * 1000) / 10,
  })), [data, free]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Analyse des retards</h1>
          <div className="muted small">
            Cube Gold calculé par Spark SQL (<code>GROUP BY CUBE</code>) sur 5 dimensions · vols BTS de janvier 2024
          </div>
        </div>
      </div>

      <div className="kpi-row" style={{ marginBottom: 16 }}>
        <StatTile index={0} label="Vols analysés" value={total ? num(total.vols, 0) : "—"} hint="niveau « total général » du cube" />
        <StatTile index={1} label="Taux de retard" value={total ? pct(total.taux_retard ?? 0, 1) : "—"} hint="départ > 15 min" />
        <StatTile index={2} label="Taux d'annulation" value={total ? pct(total.taux_annulation, 1) : "—"} />
        <StatTile index={3} label="Retard moyen" value={total ? `${num(total.retard_moyen_min ?? 0, 1)} min` : "—"}
                  hint={total ? `90 % des vols partent avec moins de ${num(total.retard_p90_min ?? 0, 0)} min` : undefined} />
      </div>

      <section className="card stagger-item" style={{ marginBottom: 16, ...stagger(1) }}>
        <div className="card-head"><h2>Dimensions</h2><span className="muted small">cliquez une ligne pour forer</span></div>
        <div className="chips">
          {DIMS.map((d) => (
            <button key={d.key} type="button" className={`chip${dims.includes(d.key) ? " active" : ""}`}
                    aria-pressed={dims.includes(d.key)} onClick={() => toggle(d.key)}>
              {d.label}{filters[d.key] && <strong> = {show(d.key, filters[d.key])}</strong>}
            </button>
          ))}
          <label className="small muted" style={{ marginLeft: "auto" }}>
            Trier par{" "}
            <select value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
              {SORTS.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
          </label>
        </div>
        {Object.keys(filters).length > 0 && (
          <button type="button" className="link-plain small" style={{ marginTop: 8 }} onClick={() => setFilters({})}>
            Retirer les filtres
          </button>
        )}
      </section>

      {error && <div className="notice">{error}</div>}
      <div className="grid grid-3-1">
        <section className="card stagger-item" style={stagger(2)}>
          <div className="card-head">
            <h2>{dims.length ? `Par ${dims.map((d) => DIMS.find((x) => x.key === d)!.label.toLowerCase()).join(" × ")}` : "Total général"}</h2>
            <span className="muted small">{data ? `${data.rows.length} cellules (≥ 30 vols)` : ""}</span>
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  {dims.map((d) => <th key={d}>{DIMS.find((x) => x.key === d)!.label}</th>)}
                  <th className="num">Vols</th><th className="num">Retard</th><th className="num">Annulés</th>
                  <th className="num">Moyen</th><th className="num">p90</th><th className="num">Part météo</th>
                </tr>
              </thead>
              <tbody>
                {!data && !error && Array.from({ length: 6 }, (_, i) => (
                  <tr key={i}><td colSpan={dims.length + 6}><Skeleton /></td></tr>
                ))}
                {data?.rows.map((r, i) => (
                  <tr key={i} className="stagger-item clickable" style={stagger(i)}
                      onClick={() => { const d = free[0]; if (d && r[d]) drill(d, r[d]!); }}>
                    {dims.map((d) => <td key={d}>{show(d, r[d])}</td>)}
                    <td className="num">{num(r.vols, 0)}</td>
                    <td className="num"><strong>{pct(r.taux_retard ?? 0, 1)}</strong></td>
                    <td className="num">{pct(r.taux_annulation, 1)}</td>
                    <td className="num">{num(r.retard_moyen_min ?? 0, 1)} min</td>
                    <td className="num">{num(r.retard_p90_min ?? 0, 0)} min</td>
                    <td className="num">{pct(r.part_retard_meteo ?? 0, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        <section className="card stagger-item" style={stagger(3)}>
          <div className="card-head"><h2>Taux de retard (%)</h2></div>
          <div style={{ height: Math.max(220, chart.length * 30) }}>
            <ResponsiveContainer>
              <BarChart data={chart} layout="vertical" margin={{ left: 8, right: 16 }}>
                <CartesianGrid horizontal={false} stroke="var(--border)" />
                <XAxis type="number" unit="%" tick={{ fontSize: 11 }} />
                <YAxis type="category" dataKey="name" width={130} tick={{ fontSize: 11 }} />
                <Tooltip formatter={(v: number) => [`${v} %`, "retard"]} />
                <Bar dataKey="retard" fill="var(--accent)" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <p className="small muted">
            Lecture : part des vols partis avec plus de 15 min de retard. « Part météo » : part des retards dont une
            partie est attribuée à la météo par la compagnie.
          </p>
        </section>
      </div>
    </>
  );
}
