import type { CSSProperties, ReactNode } from "react";
import type { FlightOffer } from "../../lib/api";
import { Skeleton } from "./motion";
import { RISK_TEXT, RiskBar, riskTone, StatusBadge } from "./StatusBadge";

const HUB_TZ = "Africa/Casablanca";

function hour(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", timeZone: HUB_TZ }) : "—";
}

function day(iso: string): string {
  return new Date(iso).toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short", timeZone: HUB_TZ });
}

function duration(dep: string, arr: string | null | undefined): string | null {
  if (!arr) return null;
  const min = Math.round((new Date(arr).getTime() - new Date(dep).getTime()) / 60000);
  return min > 0 ? `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")}` : null;
}

function Plane() {
  return (
    <svg className="plane" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z"
            transform="rotate(90 12 12)" />
    </svg>
  );
}

/** Carte d'un vol : trajectoire CMN → destination (l'avion la parcourt au survol), statut, risque, prix, actions.
 *  compact : version du chat (bulle et page Assistant). */
export function FlightCard({ offer, actions, compact = false, style }: {
  offer: FlightOffer; actions: ReactNode; compact?: boolean; style?: CSSProperties;
}) {
  const tone = riskTone(offer.delay_probability);
  const length = duration(offer.sched_dep_utc, offer.sched_arr_utc);
  return (
    <article className={`flight-card hover-lift stagger-item${compact ? " compact" : ""}`} style={style}
             aria-label={`Vol ${offer.flight} Casablanca vers ${offer.destination}`}>
      <header className="flight-card-head">
        <div>
          <span className="code">{offer.flight}</span>
          <span className="airline">{offer.airline} · {offer.classe === "BUSINESS" ? "Affaires" : "Économie"}</span>
        </div>
        <StatusBadge tone={tone}>{RISK_TEXT[tone]}</StatusBadge>
      </header>
      {offer.source === "airlabs" && <span className="source-tag live" title="Horaire réel relevé chez AirLabs">vol réel</span>}
      <div className="trajectory">
        <div className="end">
          <span className="iata">{offer.dep_iata}</span>
          <span className="time">{hour(offer.sched_dep_utc)}</span>
        </div>
        <div className="path"><Plane /></div>
        <div className="end arr">
          <span className="iata">{offer.arr_iata}</span>
          <span className="time">{hour(offer.sched_arr_utc)}</span>
        </div>
      </div>
      <div className="flight-card-meta">
        <span>{offer.destination} · {day(offer.sched_dep_utc)}{length && ` · ${length}`}</span>
      </div>
      <RiskBar probability={offer.delay_probability} label="Risque de retard" />
      <footer className="flight-card-foot">
        <span className="price">{Math.round(offer.price_mad).toLocaleString("fr-FR")}<small>MAD</small></span>
        <div className="actions">{actions}</div>
      </footer>
    </article>
  );
}

export function FlightCardSkeleton({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`flight-card${compact ? " compact" : ""}`} aria-hidden="true">
      <Skeleton kind="title" width="40%" />
      <Skeleton kind="value" width="100%" />
      <Skeleton width="70%" />
      <Skeleton width="100%" />
      <Skeleton kind="value" width="45%" />
    </div>
  );
}
