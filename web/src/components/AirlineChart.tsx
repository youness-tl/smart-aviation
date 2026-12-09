import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { AirlineStat } from "../lib/api";
import { pct } from "../lib/format";

function Tip({ active, payload }: { active?: boolean; payload?: { payload: AirlineStat }[] }) {
  if (!active || !payload?.length) return null;
  const a = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div className="t">{a.name} ({a.airline_iata})</div>
      <div>Vols en retard : <strong>{pct(a.delay_rate, 1)}</strong></div>
      <div className="muted">{a.n_flights.toLocaleString("fr-FR")} vols · annulés {pct(a.cancellation_rate, 1)}</div>
    </div>
  );
}

/** Taux de retard par compagnie : une seule série, barres horizontales triées, survol détaillé. */
export default function AirlineChart({ airlines }: { airlines: AirlineStat[] }) {
  const data = [...airlines].sort((a, b) => b.delay_rate - a.delay_rate);
  return (
    <ResponsiveContainer width="100%" height={Math.max(220, data.length * 26 + 40)}>
      <BarChart data={data} layout="vertical" margin={{ top: 4, right: 24, bottom: 4, left: 4 }} barCategoryGap={2}>
        <CartesianGrid horizontal={false} stroke="var(--grid)" />
        <XAxis type="number" tickFormatter={(v: number) => pct(v)} stroke="var(--axis)"
               tick={{ fill: "var(--text-secondary)", fontSize: 12 }} domain={[0, "auto"]} />
        <YAxis type="category" dataKey="name" width={140} stroke="var(--axis)" interval={0}
               tick={{ fill: "var(--text-secondary)", fontSize: 12 }} />
        <Tooltip content={<Tip />} cursor={{ fill: "var(--grid)", opacity: 0.5 }} />
        <Bar dataKey="delay_rate" fill="var(--series-1)" radius={[0, 4, 4, 0]} maxBarSize={18} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  );
}
