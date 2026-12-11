import { CircleMarker, MapContainer, Polyline, TileLayer, Tooltip } from "react-leaflet";
import { Link } from "react-router-dom";
import type { RouteStatus } from "../lib/api";
import { dateTime, pct } from "../lib/format";
import { RiskBar, StatusBadge } from "./ui/StatusBadge";
import { stagger } from "./ui/motion";

const COLOR = { retard_prevu: "#dc3c3d", a_l_heure_prevu: "#0aac23", inconnu: "#9aa0a6" } as const;
const LABEL = { retard_prevu: "Retard prévu", a_l_heure_prevu: "À l'heure (prévu)", inconnu: "Non évalué" } as const;

/** Liaisons du programme ; couleur = prédiction du modèle pour la prochaine liaison de chaque route. */
export default function RouteMap({ routes }: { routes: RouteStatus[] }) {
  const placed = routes.filter((r) => r.dep_lat !== undefined && r.arr_lat !== undefined);
  const hubs = new Map<string, [number, number]>();
  placed.forEach((r) => {
    hubs.set(r.dep_iata, [r.dep_lat!, r.dep_lon!]);
    hubs.set(r.arr_iata, [r.arr_lat!, r.arr_lon!]);
  });
  return (
    <>
      <div className="map">
        <MapContainer center={[30, 2]} zoom={3} minZoom={2} scrollWheelZoom={false} style={{ height: "100%", width: "100%" }}>
          <TileLayer attribution='&copy; contributeurs <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
                     url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
          {placed.map((r) => (
            <Polyline key={`${r.dep_iata}-${r.arr_iata}`} weight={r.status === "retard_prevu" ? 4 : 2.5}
                      positions={[[r.dep_lat!, r.dep_lon!], [r.arr_lat!, r.arr_lon!]]}
                      pathOptions={{ color: COLOR[r.status], opacity: 0.9, dashArray: r.status === "inconnu" ? "6 6" : undefined }}>
              <Tooltip sticky>
                <strong>{r.flight}</strong> {r.dep_iata} → {r.arr_iata}<br />
                Départ {dateTime(r.sched_dep_utc)} UTC<br />
                {LABEL[r.status]}{r.probability !== undefined && ` · probabilité ${pct(r.probability, 0)}`}
              </Tooltip>
            </Polyline>
          ))}
          {[...hubs.entries()].map(([code, pos]) => (
            <CircleMarker key={code} center={pos} radius={code === "CMN" ? 7 : 4}
                          pathOptions={{ color: "#ffffff", weight: 2, fillColor: "#1757ac", fillOpacity: 1 }}>
              <Tooltip direction="top">{code}</Tooltip>
            </CircleMarker>
          ))}
        </MapContainer>
      </div>
      <div className="legend" aria-label="Légende de la carte">
        <span><i className="swatch" style={{ background: COLOR.a_l_heure_prevu }} /> À l'heure (prévu)</span>
        <span><i className="swatch" style={{ background: COLOR.retard_prevu, height: 4 }} /> Retard prévu</span>
        <span><i className="swatch" style={{ background: COLOR.inconnu }} /> Non évalué</span>
      </div>
      <details className="small muted" style={{ marginTop: 8 }}>
        <summary>Voir les liaisons sous forme de tableau</summary>
        <RouteTable routes={routes} />
      </details>
    </>
  );
}

/** Ce qu'annonce la compagnie (vol réel AirLabs) ; « simulé » pour le programme de secours. */
function Announced({ r }: { r: RouteStatus }) {
  if (r.source !== "airlabs") return <span className="source-tag sim">simulé</span>;
  if (r.real_status === "CANCELLED") return <StatusBadge tone="critical">Annulé</StatusBadge>;
  const d = r.announced_delay_min ?? 0;
  if (d >= 15) return <StatusBadge tone="warning">{`Retard ${d} min`}</StatusBadge>;
  return <StatusBadge tone="info">{d > 0 ? `À l'heure (+${d} min)` : "À l'heure"}</StatusBadge>;
}

export function RouteTable({ routes }: { routes: RouteStatus[] }) {
  const sorted = [...routes].sort((a, b) => (b.probability ?? -1) - (a.probability ?? -1));
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr><th>Vol</th><th>Route</th><th>Départ (UTC)</th><th>Annoncé</th><th>Probabilité</th><th>Statut prévu</th></tr>
        </thead>
        <tbody>
          {sorted.map((r, i) => (
            <tr key={`${r.flight}-${r.sched_dep_utc}`} className="stagger-item" style={stagger(i)}>
              <td><Link className="code" to={`/flight/${r.flight}`}>{r.flight}</Link></td>
              <td className="code">{r.dep_iata} → {r.arr_iata}</td>
              <td className="num">{dateTime(r.sched_dep_utc)}</td>
              <td><Announced r={r} /></td>
              <td><RiskBar probability={r.probability} /></td>
              <td>
                <StatusBadge tone={r.status === "retard_prevu" ? "warning" : r.status === "inconnu" ? "neutral" : "good"}>
                  {LABEL[r.status]}
                </StatusBadge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
