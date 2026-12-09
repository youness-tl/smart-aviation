import { describe, expect, it } from "vitest";
import { clearHistory, loadHistory, MAX_MESSAGES, saveHistory, type KeyValueStore } from "./chatStorage";
import { effectPoints, normalizeFlight, pct, riskLevel } from "./format";

describe("riskLevel (couleurs de la jauge)", () => {
  it("applique les seuils 30 % et 60 %", () => {
    expect(riskLevel(0)).toBe("faible");
    expect(riskLevel(0.299)).toBe("faible");
    expect(riskLevel(0.3)).toBe("modere");
    expect(riskLevel(0.599)).toBe("modere");
    expect(riskLevel(0.6)).toBe("eleve");
    expect(riskLevel(1)).toBe("eleve");
  });
});

describe("formats", () => {
  it("pourcentages à la française", () => {
    expect(pct(0.1583, 1)).toBe("15,8 %");
    expect(pct(null)).toBe("—");
  });
  it("effet en points signés", () => {
    expect(effectPoints(0.042)).toBe("+4,2 pts");
    expect(effectPoints(-0.01)).toBe("−1,0 pt");
  });
  it("numéro de vol normalisé comme l'API", () => {
    expect(normalizeFlight(" at 700 ")).toBe("AT700");
    expect(normalizeFlight("af1234")).toBe("AF1234");
    expect(normalizeFlight("bad!")).toBeNull();
    expect(normalizeFlight("A1")).toBeNull();
  });
});

class MemoryStore implements KeyValueStore {
  data = new Map<string, string>();
  getItem(k: string) { return this.data.get(k) ?? null; }
  setItem(k: string, v: string) { this.data.set(k, v); }
  removeItem(k: string) { this.data.delete(k); }
}

describe("historique du chat", () => {
  it("sépare les passagers et se vide", () => {
    const s = new MemoryStore();
    saveHistory(s, 1, [{ role: "user", content: "bonjour", at: "t" }]);
    expect(loadHistory(s, 1)).toHaveLength(1);
    expect(loadHistory(s, 2)).toHaveLength(0);
    clearHistory(s, 1);
    expect(loadHistory(s, 1)).toHaveLength(0);
  });
  it("garde les derniers messages seulement", () => {
    const s = new MemoryStore();
    const many = Array.from({ length: MAX_MESSAGES + 20 }, (_, i) => ({ role: "user" as const, content: `${i}`, at: "t" }));
    saveHistory(s, 1, many);
    const kept = loadHistory(s, 1);
    expect(kept).toHaveLength(MAX_MESSAGES);
    expect(kept[0].content).toBe("20");
  });
  it("résiste à un historique corrompu", () => {
    const s = new MemoryStore();
    s.setItem("sa-chat-1", "{pas du json");
    expect(loadHistory(s, 1)).toEqual([]);
  });
});
