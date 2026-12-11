import { useMounted } from "./motion";

export type Tone = "good" | "warning" | "critical" | "info" | "neutral";

/** Pastille de statut : couleur + libellé (jamais la couleur seule). */
export function StatusBadge({ tone, children }: { tone: Tone; children: string }) {
  return <span className={`status-badge ${tone}`}>{children}</span>;
}

/** Même seuils que la jauge de la fiche vol : faible < 30 %, modéré < 60 %, élevé au-delà. */
export function riskTone(p: number | null | undefined): Tone {
  if (p === null || p === undefined) return "neutral";
  return p >= 0.6 ? "critical" : p >= 0.3 ? "warning" : "good";
}

export const RISK_TEXT: Record<Tone, string> = {
  good: "Risque faible", warning: "Risque modéré", critical: "Risque élevé", info: "En vol", neutral: "Risque inconnu",
};

/** Barre de probabilité de retard, animée de 0 à sa valeur au montage. */
export function RiskBar({ probability, label }: { probability: number | null | undefined; label?: string }) {
  const mounted = useMounted();
  const tone = riskTone(probability);
  const value = probability ?? 0;
  const text = probability === null || probability === undefined ? "—" : `${Math.round(value * 100)} %`;
  return (
    <div className="risk-bar" role="img" aria-label={`${label ?? "Probabilité de retard"} : ${text}, ${RISK_TEXT[tone].toLowerCase()}`}>
      <div className="track"><div className={`fill ${tone}`} style={{ width: mounted ? `${value * 100}%` : 0 }} /></div>
      <span className="value">{text}</span>
    </div>
  );
}
