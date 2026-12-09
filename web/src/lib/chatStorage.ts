import type { Booking, FlightOffer } from "./api";

// Historique du chatbot, conservé dans le navigateur (localStorage) par passager.

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  at: string;
  model?: string;
  sources?: { source: string; title: string; similarity: number }[];
  offers?: FlightOffer[];
  booking?: Booking | null;
  suggestions?: string[];
  error?: boolean;
}

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export const MAX_MESSAGES = 100;
const key = (userId: number) => `sa-chat-${userId}`;

export function loadHistory(store: KeyValueStore, userId: number): ChatMessage[] {
  try {
    const raw = store.getItem(key(userId));
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((m) => m && typeof m.content === "string") : [];
  } catch {
    return [];   // historique corrompu : on repart de zéro plutôt que de casser la page
  }
}

export function saveHistory(store: KeyValueStore, userId: number, messages: ChatMessage[]): void {
  store.setItem(key(userId), JSON.stringify(messages.slice(-MAX_MESSAGES)));
}

export function clearHistory(store: KeyValueStore, userId: number): void {
  store.removeItem(key(userId));
}
