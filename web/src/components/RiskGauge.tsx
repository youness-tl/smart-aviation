import { pct, RISK_LABEL, riskLevel } from "../lib/format";
import { useMounted } from "./ui/motion";

const COLOR = { faible: "var(--status-good)", modere: "var(--status-warning)", eleve: "var(--status-critical)" };
const TEXT = { faible: "text-good", modere: "text-warning", eleve: "text-critical" };

/** Jauge circulaire de la probabilité de retard : vert < 30 %, orange < 60 %, rouge >= 60 %, avec libellé
 *  (la couleur ne porte jamais seule le sens). Le trait gris marque le seuil de décision du modèle. */
export default function RiskGauge({ probability, threshold }: { probability: number; threshold: number }) {
  const level = riskLevel(probability);
  const mounted = useMounted();                            // l'arc part de 0 au montage
  const r = 70;
  const c = 2 * Math.PI * r;
  const arc = c * 0.75;                                    // jauge sur 270°
  const angle = (t: number) => 135 + 270 * t;              // 0 % en bas à gauche, 100 % en bas à droite
  const tick = (t: number, len: number) => {
    const a = (angle(t) * Math.PI) / 180;
    return { x1: 90 + (r - len) * Math.cos(a), y1: 90 + (r - len) * Math.sin(a),
             x2: 90 + (r + len) * Math.cos(a), y2: 90 + (r + len) * Math.sin(a) };
  };
  return (
    <div className="gauge-wrap">
      <svg viewBox="0 0 180 160" width="220" role="img"
           aria-label={`Probabilité de retard ${pct(probability, 0)}, ${RISK_LABEL[level]}`}>
        <circle cx="90" cy="90" r={r} fill="none" stroke="var(--grid)" strokeWidth="14" strokeLinecap="round"
                strokeDasharray={`${arc} ${c}`} transform="rotate(135 90 90)" />
        <circle className="gauge-arc" cx="90" cy="90" r={r} fill="none" stroke={COLOR[level]} strokeWidth="14" strokeLinecap="round"
                strokeDasharray={`${Math.max(0.001, arc * (mounted ? probability : 0))} ${c}`} transform="rotate(135 90 90)" />
        <line {...tick(threshold, 11)} stroke="var(--text-secondary)" strokeWidth="2" />
        <text x="90" y="92" textAnchor="middle" fontSize="30" fontWeight="700" fill="var(--text-primary)">
          {pct(probability, 0)}
        </text>
        <text x="90" y="114" textAnchor="middle" fontSize="11" fill="var(--text-secondary)">probabilité de retard</text>
        <text x="28" y="152" textAnchor="middle" fontSize="10" fill="var(--text-secondary)">0 %</text>
        <text x="152" y="152" textAnchor="middle" fontSize="10" fill="var(--text-secondary)">100 %</text>
      </svg>
      <span className={`badge ${TEXT[level]}`}>
        <i className={`dot ${level === "faible" ? "good" : level === "modere" ? "warning" : "critical"}`} />
        {RISK_LABEL[level]}
      </span>
      <span className="small muted">Trait gris : seuil de décision du modèle ({pct(threshold, 0)})</span>
    </div>
  );
}
