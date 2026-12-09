import { useEffect, useRef, useState } from "react";
import { get, wsUrl, type Snapshot } from "./api";

export type LinkState = "connexion" | "direct" | "reconnexion";

/** Instantané du tableau de bord poussé par WS /ws ; reconnexion avec attente croissante (1 s -> 30 s) et
 *  lecture HTTP de secours (/dashboard/summary) pour afficher quelque chose avant la première trame. */
export function useDashboardSocket() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [state, setState] = useState<LinkState>("connexion");
  const [error, setError] = useState<string | null>(null);
  const retry = useRef(0);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let timer: number | undefined;
    let closed = false;

    get<Snapshot>("/dashboard/summary").then((s) => !closed && setSnapshot((cur) => cur ?? s)).catch(() => undefined);

    const connect = () => {
      socket = new WebSocket(wsUrl());
      socket.onopen = () => { retry.current = 0; setState("direct"); setError(null); };
      socket.onmessage = (ev) => {
        const data = JSON.parse(ev.data);
        if (data.type === "snapshot") setSnapshot(data as Snapshot);
        else if (data.type === "error") setError(data.detail);
      };
      socket.onclose = () => {
        if (closed) return;
        setState("reconnexion");
        const delay = Math.min(30_000, 1000 * 2 ** retry.current++);
        timer = window.setTimeout(connect, delay);
      };
      socket.onerror = () => socket?.close();
    };
    connect();
    return () => { closed = true; window.clearTimeout(timer); socket?.close(); };
  }, []);

  return { snapshot, state, error };
}
