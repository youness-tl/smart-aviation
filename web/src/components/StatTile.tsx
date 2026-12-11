import type { ReactNode } from "react";
import { Skeleton, stagger } from "./ui/motion";

/** Indicateur clé. value « — » = donnée pas encore reçue : skeleton à la place. index : rang dans la cascade. */
export default function StatTile({ label, value, hint, index = 0 }: { label: string; value: ReactNode; hint?: ReactNode;
                                                                    index?: number }) {
  return (
    <div className="tile stagger-item" style={stagger(index)}>
      <div className="label">{label}</div>
      <div className="value">{value === "—" ? <Skeleton kind="value" /> : value}</div>
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}
