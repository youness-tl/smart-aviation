import type { Explanation } from "../lib/api";
import { effectPoints, num } from "../lib/format";

function show(v: number | string | null) {
  if (v === null) return "inconnue";
  return typeof v === "number" ? num(v, v % 1 === 0 ? 0 : 1) : v;
}

/** Barres divergentes autour de zéro : rouge = la variable augmente le risque de CE vol, bleu = elle le diminue. */
export default function ExplanationChart({ items }: { items: Explanation[] }) {
  if (!items.length) return <p className="muted">Aucune variable ne s'écarte assez d'un vol typique pour peser.</p>;
  const max = Math.max(...items.map((i) => Math.abs(i.effect)), 0.01);
  return (
    <div role="table" aria-label="Effet de chaque variable sur la probabilité">
      {items.map((i) => {
        const width = `${(Math.abs(i.effect) / max) * 50}%`;
        return (
          <div className="explain-row" role="row" key={i.feature}
               title={`${i.label} : ${show(i.value)} (référence ${show(i.reference)})`}>
            <div role="cell">
              {i.label}
              <div className="small muted">{show(i.value)} · réf. {show(i.reference)}</div>
            </div>
            <div className="explain-bar" role="cell" aria-hidden="true">
              <i className="axis" />
              <i className={`fill ${i.effect > 0 ? "up" : "down"}`} style={{ width }} />
            </div>
            <div className={`value ${i.effect > 0 ? "text-critical" : ""}`} role="cell">{effectPoints(i.effect)}</div>
          </div>
        );
      })}
      <div className="legend">
        <span><i className="swatch" style={{ background: "var(--diverging-up)" }} /> augmente le risque</span>
        <span><i className="swatch" style={{ background: "var(--diverging-down)" }} /> diminue le risque</span>
      </div>
    </div>
  );
}
