// Client de l'API FastAPI. Par défaut le site appelle /api (même domaine) : Nginx ou Vite relaient vers FastAPI.
export const API_URL: string = (import.meta.env.VITE_API_URL as string | undefined) ?? "/api";

export function wsUrl(): string {
  const explicit = import.meta.env.VITE_WS_URL as string | undefined;
  if (explicit) return explicit;
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws`;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await fetch(`${API_URL}${path}`, {
    credentials: "include",   // cookie de session du client connecté
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* corps non JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  return resp.json() as Promise<T>;
}

export const get = <T>(path: string, headers?: Record<string, string>) => request<T>(path, { headers });
export const post = <T>(path: string, body: unknown, headers?: Record<string, string>) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body), headers });
export const put = <T>(path: string, body: unknown) => request<T>(path, { method: "PUT", body: JSON.stringify(body) });
export const del = <T>(path: string) => request<T>(path, { method: "DELETE" });

// ---------------------------------------------------------------- types renvoyés par l'API
export interface Explanation {
  feature: string;
  label: string;
  value: number | string | null;
  reference: number | string;
  effect: number;
}

export interface DelayPrediction {
  flight: string;
  dep_iata: string;
  arr_iata: string;
  sched_dep_utc: string;
  is_delayed: number;
  probability: number;
  decision_threshold: number;
  delay_minutes_predicted: number;
  delay_minutes_if_delayed: number;
  confidence: "low" | "medium" | "high";
  model_version: string;
  model_stage: string;
  schedule_source: string;
  weather_available: boolean;
  missing_features: string[];
  inference_ms: number;
  explanation: Explanation[] | null;
}

export interface RouteStatus {
  flight: string;
  dep_iata: string;
  arr_iata: string;
  airline: string;
  sched_dep_utc: string;
  status: "retard_prevu" | "a_l_heure_prevu" | "inconnu";
  source?: "airlabs" | "simulation";
  real_status?: string;
  announced_delay_min?: number;
  probability?: number;
  is_delayed?: number;
  decision_threshold?: number;
  dep_lat?: number;
  dep_lon?: number;
  arr_lat?: number;
  arr_lon?: number;
}

export interface Counts {
  vols_du_jour: number;
  en_vol: number;
  annules: number;
  retards_signales: number;
  departs_24h: number;
  routes_surveillees: number;
  routes_evaluees: number;
  retards_prevus: number;
}

export interface Snapshot {
  type: "snapshot";
  server_time: string;
  counts: Counts;
  routes: RouteStatus[];
  routes_updated_at: string | null;
  routes_error: string | null;
  synthetic_schedule: boolean;
  live?: LiveStatus;
}

/** Source des vols : réels (AirLabs) ou programme simulé (GET /live/status). */
export interface LiveStatus {
  configured: boolean;
  active: boolean;
  source: "airlabs" | "simulation";
  last_ok_at: string | null;
  window_start: string | null;
  window_end: string | null;
  flights: number | null;
  last_error: string | null;
  quota?: { used: number; limit: number; month: string };
}

export interface AirlineStat {
  airline_iata: string;
  name: string;
  delay_rate: number;
  n_flights: number;
  cancellation_rate: number;
  as_of: string;
}

export interface ChatSource {
  source: string;
  title: string;
  similarity: number;
}

export interface FlightOffer {
  vol_id: number;
  flight: string;
  airline: string;
  dep_iata: string;
  arr_iata: string;
  destination: string;
  sched_dep_utc: string;
  sched_dep_local: string;
  sched_arr_utc?: string;
  classe: "ECONOMY" | "BUSINESS";
  price_mad: number;
  book_message: string;
  delay_probability?: number;
  delay_predicted?: boolean;
  source?: "airlabs" | "simulation";
}

export interface Booking {
  reference: string;
  flight: string;
  arr_iata?: string;
  sched_dep_utc?: string;
  classe?: string;
  seat?: string;
  price_mad?: number;
  created?: boolean;
  cancelled?: boolean;
}

export interface ChatResponse {
  response: string;
  sources: ChatSource[];
  model: string;
  latency_ms: number;
  offers?: FlightOffer[];
  booking?: Booking | null;
  suggestions?: string[];
}

export interface WebConfig {
  grafana_url: string;
  grafana_dashboard: string;
  admin_enabled: boolean;
  ws_interval_s: number;
}

export interface Monitoring {
  run_date: string | null;
  auc: number | null;
  drift_score: number | null;
  n_drifted_features: number | null;
  alert_level: number | null;
  max_null_rate: number | null;
  top_drift: { feature: string; score: number }[];
  daily_auc: { day: string; auc: number }[];
}

export interface RetrainStatus {
  dag_run_id: string;
  state: string;
  tasks?: Record<string, string | null>;
  verdict?: string;
}
