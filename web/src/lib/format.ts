// Fonctions pures de présentation (testées par vitest).

export type RiskLevel = "faible" | "modere" | "eleve";

/** Seuils d'affichage de la jauge : vert < 30 %, orange < 60 %, rouge >= 60 %. */
export function riskLevel(probability: number): RiskLevel {
  if (probability < 0.3) return "faible";
  if (probability < 0.6) return "modere";
  return "eleve";
}

export const RISK_LABEL: Record<RiskLevel, string> = {
  faible: "Risque faible",
  modere: "Risque modéré",
  eleve: "Risque élevé",
};

export function pct(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(digits).replace(".", ",")} %`;
}

export function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value.toLocaleString("fr-FR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** Effet d'une variable en points de pourcentage signés : +4,2 pts / −1,0 pt. */
export function effectPoints(effect: number): string {
  const pts = Math.abs(effect * 100);
  const sign = effect > 0 ? "+" : effect < 0 ? "−" : "";
  return `${sign}${pts.toFixed(1).replace(".", ",")} ${pts >= 2 ? "pts" : "pt"}`;
}

export function dateTime(iso: string | null | undefined, timeZone = "UTC"): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("fr-FR", { timeZone, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Numéro de vol IATA : 2 caractères de compagnie + 1 à 4 chiffres (même règle que l'API). */
export function normalizeFlight(raw: string): string | null {
  const v = raw.replace(/\s+/g, "").toUpperCase();
  return /^[A-Z0-9]{2}\d{1,4}[A-Z]?$/.test(v) ? v : null;
}

export const CONFIDENCE_LABEL: Record<string, string> = { low: "faible", medium: "moyenne", high: "élevée" };

export const ALERT_LEVEL_LABEL = ["Aucune alerte", "Alerte orange", "Alerte rouge"];
