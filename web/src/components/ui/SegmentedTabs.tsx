import { useLayoutEffect, useRef, useState } from "react";

/** Onglets à indicateur glissant (l'équivalent CSS d'un layoutId) ; flèches gauche/droite au clavier. */
export function SegmentedTabs<T extends string>({ value, options, onChange, label }: {
  value: T; options: readonly (readonly [T, string])[]; onChange: (v: T) => void; label: string;
}) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [box, setBox] = useState({ left: 0, width: 0 });

  useLayoutEffect(() => {
    const measure = () => {
      const el = refs.current[value];
      if (el) setBox({ left: el.offsetLeft, width: el.offsetWidth });
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [value]);

  const move = (delta: number) => {
    const i = options.findIndex(([v]) => v === value);
    const next = options[(i + delta + options.length) % options.length][0];
    onChange(next);
    refs.current[next]?.focus();
  };

  return (
    <div className="seg-tabs" role="tablist" aria-label={label}
         onKeyDown={(e) => { if (e.key === "ArrowRight") move(1); if (e.key === "ArrowLeft") move(-1); }}>
      <span className="indicator" aria-hidden="true" style={{ width: box.width, transform: `translateX(${box.left}px)` }} />
      {options.map(([v, text]) => (
        <button key={v} type="button" role="tab" aria-selected={v === value} tabIndex={v === value ? 0 : -1}
                ref={(el) => { refs.current[v] = el; }} onClick={() => onChange(v)}>{text}</button>
      ))}
    </div>
  );
}
