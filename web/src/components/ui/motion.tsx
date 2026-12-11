import { CSSProperties, ReactNode, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

// Mouvement du design system (styles : bloc « thème 3 » de styles.css). Tout passe par des classes CSS :
// prefers-reduced-motion coupe les animations à un seul endroit, sans dépendance JavaScript (pas de Framer Motion).

/** Apparition douce (opacité + 8 px) à chaque changement de page. */
export function PageTransition({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  return <div key={pathname} className="page-transition">{children}</div>;
}

/** Style d'un élément d'une cascade : délai = index × 35 ms (plafonné à 14 éléments). */
export function stagger(index: number): CSSProperties {
  return { "--i": index } as CSSProperties;
}

/** true une image après le montage : sert à animer une valeur depuis 0 (barres, jauges). */
export function useMounted(): boolean {
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    const id = requestAnimationFrame(() => setMounted(true));
    return () => cancelAnimationFrame(id);
  }, []);
  return mounted;
}

export function Skeleton({ kind = "line", width, style }: { kind?: "line" | "title" | "value"; width?: string | number;
                                                         style?: CSSProperties }) {
  return <span className={`skeleton ${kind}`} style={{ width, ...style }} aria-hidden="true" />;
}
