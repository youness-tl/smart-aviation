import { useEffect, useMemo, useState } from "react";
import { Skeleton, stagger } from "../components/ui/motion";
import { SegmentedTabs } from "../components/ui/SegmentedTabs";
import { StatusBadge } from "../components/ui/StatusBadge";
import { get } from "../lib/api";
import { dateTime, num } from "../lib/format";

/** Gouvernance : qualité (Great Expectations), catalogue de métadonnées, lignage, RGPD. */
interface Expectation { expectation: string; column: string; success: boolean; unexpected_percent: number; mostly: number }
interface Validation {
  table: string; stage: "entree" | "sortie"; rows: number; success: boolean; evaluated: number; successful: number;
  validated_at: string; results: Expectation[];
}
interface Technical {
  rows?: number; delta_version?: number; last_operation?: string; last_modified?: string; partition_columns?: string[];
  size_bytes?: number; columns?: { name: string; type: string }[]; tables?: Record<string, { rows: number; columns: { name: string; type: string }[] }>;
  error?: string;
}
interface Dataset {
  name: string; layer: Layer; location: string; format: string; description: string; owner: string;
  sensitivity: "publique" | "interne" | "personnelle" | "pseudonymisee"; pii_columns: string[]; rgpd_measure: string | null;
  retention: string; quality: string | null; upstream: string[]; produced_by: string | null; tags: string[];
  technical?: Technical | null;
}
interface Catalog {
  datasets: Dataset[]; lineage: { from: string; to: string }[]; technical_scan_at: string | null;
  sensitivity_levels: Record<string, string>; roles: Record<string, string>;
}
type Layer = "source" | "bronze" | "silver" | "gold" | "serving";
type Tab = "qualite" | "catalogue" | "lignage" | "rgpd";

const LAYERS: { key: Layer; label: string }[] = [
  { key: "source", label: "Sources" }, { key: "bronze", label: "Bronze" }, { key: "silver", label: "Silver" },
  { key: "gold", label: "Gold" }, { key: "serving", label: "Service" },
];
const SENSITIVITY_TONE = { publique: "good", interne: "neutral", pseudonymisee: "info", personnelle: "warning" } as const;
const SENSITIVITY_LABEL = { publique: "publique", interne: "interne", pseudonymisee: "pseudonymisée", personnelle: "personnelle" };
const EXPECTATION_LABEL: Record<string, string> = {
  expect_column_to_exist: "colonne présente",
  expect_column_values_to_not_be_null: "valeur obligatoire",
  expect_column_values_to_be_between: "dans les bornes",
  expect_column_values_to_be_in_set: "valeur autorisée",
  expect_compound_columns_to_be_unique: "clé unique",
  expect_column_values_to_be_unique: "clé unique",
};
const mb = (b?: number) => (b == null ? "" : b > 1e6 ? `${num(b / 1e6, 1)} Mo` : `${num(b / 1e3, 0)} Ko`);

function Quality() {
  const [data, setData] = useState<{ validations: Validation[]; all_passed: boolean } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { get<typeof data>("/quality").then(setData).catch(() => setData({ validations: [], all_passed: false })); }, []);
  if (!data) return <Skeleton />;
  if (!data.validations.length) return <p className="muted">Aucune validation : lancer silver_layer.py (DAG quotidien).</p>;
  return (
    <>
      <p className="small muted" style={{ marginTop: 0 }}>
        Great Expectations contrôle chaque table à l'<strong>entrée de Silver</strong> (porte : au moins 95 % de lignes
        conformes par attente, sinon le job échoue et Silver n'est pas écrit) puis à la <strong>sortie</strong>
        (100 % conforme, clé unique). Les lignes refusées partent en quarantaine. Suites déduites de
        <code> quality_rules.py</code>.
      </p>
      <div className="table-scroll">
        <table>
          <thead><tr><th>Table</th><th>Étape</th><th className="num">Lignes</th><th>Attentes</th><th>Résultat</th><th>Validé le</th></tr></thead>
          <tbody>
            {data.validations.map((v, i) => {
              const id = `${v.table}/${v.stage}`;
              return [
                <tr key={id} className="stagger-item clickable" style={stagger(i)} onClick={() => setOpen(open === id ? null : id)}>
                  <td className="code">{v.table}</td>
                  <td>{v.stage === "entree" ? "entrée (porte 95 %)" : "sortie (100 %)"}</td>
                  <td className="num">{num(v.rows, 0)}</td>
                  <td>{v.successful} / {v.evaluated}</td>
                  <td><StatusBadge tone={v.success ? "good" : "critical"}>{v.success ? "conforme" : "refusé"}</StatusBadge></td>
                  <td className="num small">{dateTime(v.validated_at)}</td>
                </tr>,
                open === id && (
                  <tr key={`${id}-d`}><td colSpan={6}>
                    <div className="chips">
                      {v.results.map((r, j) => (
                        <span key={j} className={`chip${r.success ? "" : " active"}`} title={r.expectation}>
                          {r.column} · {EXPECTATION_LABEL[r.expectation] ?? r.expectation}
                          {r.unexpected_percent > 0 && ` (${num(r.unexpected_percent, 2)} % hors règle)`}
                        </span>
                      ))}
                    </div>
                  </td></tr>
                ),
              ];
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function CatalogTable({ catalog }: { catalog: Catalog }) {
  const [open, setOpen] = useState<string | null>(null);
  const [layer, setLayer] = useState<Layer | "all">("all");
  const rows = catalog.datasets.filter((d) => layer === "all" || d.layer === layer);
  return (
    <>
      <div className="chips" style={{ marginBottom: 10 }}>
        {[{ key: "all" as const, label: "Tout" }, ...LAYERS].map((l) => (
          <button key={l.key} type="button" className={`chip${layer === l.key ? " active" : ""}`} onClick={() => setLayer(l.key)}>
            {l.label}
          </button>
        ))}
        <span className="small muted" style={{ marginLeft: "auto" }}>
          métadonnées techniques relevées le {catalog.technical_scan_at ? dateTime(catalog.technical_scan_at) : "—"} UTC
        </span>
      </div>
      <div className="table-scroll">
        <table>
          <thead><tr><th>Jeu de données</th><th>Couche</th><th>Sensibilité</th><th className="num">Lignes</th><th>Version</th><th>Responsable</th></tr></thead>
          <tbody>
            {rows.map((d, i) => {
              const t = d.technical;
              const pgRows = t?.tables ? Object.values(t.tables).reduce((s, x) => s + (x.rows ?? 0), 0) : undefined;
              const cols = t?.columns ?? Object.entries(t?.tables ?? {}).flatMap(([tb, x]) => x.columns.map((c) => ({ ...c, name: `${tb}.${c.name}` })));
              return [
                <tr key={d.name} className="stagger-item clickable" style={stagger(i)} onClick={() => setOpen(open === d.name ? null : d.name)}>
                  <td><span className="code">{d.name}</span><div className="small muted">{d.description}</div></td>
                  <td>{LAYERS.find((l) => l.key === d.layer)!.label}</td>
                  <td><StatusBadge tone={SENSITIVITY_TONE[d.sensitivity]}>{SENSITIVITY_LABEL[d.sensitivity]}</StatusBadge></td>
                  <td className="num">{t?.rows != null ? num(t.rows, 0) : pgRows != null ? num(pgRows, 0) : "—"}</td>
                  <td className="small">{t?.delta_version != null ? `Delta v${t.delta_version}` : d.format}</td>
                  <td className="small">{d.owner}</td>
                </tr>,
                open === d.name && (
                  <tr key={`${d.name}-d`}><td colSpan={6}>
                    <dl className="meta-grid">
                      <dt>Emplacement</dt><dd className="code">{d.location}</dd>
                      <dt>Produit par</dt><dd>{d.produced_by ? `tâche Airflow « ${d.produced_by} »` : "source externe"}</dd>
                      <dt>Amont</dt><dd>{d.upstream.length ? d.upstream.join(", ") : "—"}</dd>
                      <dt>Qualité</dt><dd>{d.quality ?? "—"}</dd>
                      <dt>Conservation</dt><dd>{d.retention}</dd>
                      {d.pii_columns.length > 0 && <><dt>Données personnelles</dt><dd>{d.pii_columns.join(", ")}</dd></>}
                      {d.rgpd_measure && <><dt>Mesure RGPD</dt><dd>{d.rgpd_measure}</dd></>}
                      {t?.last_modified && <><dt>Dernière écriture</dt><dd>{dateTime(t.last_modified)} UTC · {t.last_operation} · {mb(t.size_bytes)}</dd></>}
                      {t?.partition_columns?.length ? <><dt>Partitions</dt><dd>{t.partition_columns.join(", ")}</dd></> : null}
                      {cols.length > 0 && <><dt>Schéma ({cols.length})</dt><dd className="small">{cols.map((c) => `${c.name}: ${c.type}`).join(" · ")}</dd></>}
                    </dl>
                  </td></tr>
                ),
              ];
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Lineage({ catalog }: { catalog: Catalog }) {
  const [focus, setFocus] = useState<string>("gold.cube_retards");
  const related = useMemo(() => {
    const up = new Set<string>(), down = new Set<string>();
    const walk = (n: string, dir: "from" | "to", acc: Set<string>) =>
      catalog.lineage.filter((e) => e[dir === "from" ? "to" : "from"] === n).forEach((e) => {
        const next = e[dir];
        if (!acc.has(next)) { acc.add(next); walk(next, dir, acc); }
      });
    walk(focus, "from", up);
    walk(focus, "to", down);
    return { up, down };
  }, [catalog, focus]);
  return (
    <>
      <p className="small muted" style={{ marginTop: 0 }}>
        Cliquez un jeu de données : ses <span className="lineage-key up">sources amont</span> et ses
        <span className="lineage-key down"> usages aval</span> s'allument (lignage déduit du catalogue).
      </p>
      <div className="lineage">
        {LAYERS.map((l) => (
          <div key={l.key} className="lineage-col">
            <div className="lineage-head">{l.label}</div>
            {catalog.datasets.filter((d) => d.layer === l.key).map((d) => (
              <button key={d.name} type="button" onClick={() => setFocus(d.name)}
                      className={`lineage-node${d.name === focus ? " focus" : related.up.has(d.name) ? " up" : related.down.has(d.name) ? " down" : ""}`}>
                {d.name.split(".")[1]}
              </button>
            ))}
          </div>
        ))}
      </div>
    </>
  );
}

function Rgpd({ catalog }: { catalog: Catalog }) {
  const personal = catalog.datasets.filter((d) => d.sensitivity === "personnelle" || d.sensitivity === "pseudonymisee");
  return (
    <>
      <div className="grid grid-2" style={{ marginBottom: 16 }}>
        <div>
          <h3>Droits des personnes (« Mon espace »)</h3>
          <ul className="small">
            <li><strong>Accès et portabilité</strong> (art. 15, 20) : export JSON de toutes les données du compte.</li>
            <li><strong>Rectification</strong> (art. 16) : profil modifiable.</li>
            <li><strong>Effacement</strong> (art. 17) : suppression du compte, de l'historique de l'assistant, des
              notifications et du segment ; fiche passager pseudonymisée (réservations passées gardées sans identité,
              obligation comptable) ; événements CDC purgés de Bronze par le job <code>rgpd_purge</code>.</li>
            <li><strong>Opposition</strong> (art. 21) : alertes de retard désactivables dans les préférences.</li>
          </ul>
        </div>
        <div>
          <h3>Mesures techniques</h3>
          <ul className="small">
            <li><strong>Minimisation</strong> : e-mail et téléphone exclus par Debezium ; nom et prénom absents de Silver et Gold.</li>
            <li><strong>Conservation</strong> : flux Bronze 90 jours, puis VACUUM Delta (7 jours) qui efface physiquement les fichiers.</li>
            <li><strong>Sécurité</strong> : mots de passe scrypt, sessions HttpOnly, jeton admin, secrets hors Git, MinIO et PostgreSQL non exposés publiquement.</li>
            <li><strong>Données de démonstration</strong> : passagers simulés (SIM-…, @sim.example.com), aucun envoi réel d'e-mail ou SMS.</li>
          </ul>
        </div>
      </div>
      <h3>Registre : jeux contenant des données liées à des personnes</h3>
      <div className="table-scroll">
        <table>
          <thead><tr><th>Jeu</th><th>Sensibilité</th><th>Données</th><th>Mesure</th><th>Conservation</th></tr></thead>
          <tbody>
            {personal.map((d) => (
              <tr key={d.name}>
                <td className="code">{d.name}</td>
                <td><StatusBadge tone={SENSITIVITY_TONE[d.sensitivity]}>{SENSITIVITY_LABEL[d.sensitivity]}</StatusBadge></td>
                <td className="small">{d.pii_columns.join(", ") || "identifiant technique"}</td>
                <td className="small">{d.rgpd_measure ?? "—"}</td>
                <td className="small">{d.retention}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export default function Governance() {
  const [tab, setTab] = useState<Tab>("qualite");
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  useEffect(() => { get<Catalog>("/catalog").then(setCatalog).catch(() => undefined); }, []);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Gouvernance des données</h1>
          <div className="muted small">Qualité, catalogue de métadonnées, lignage Bronze → Silver → Gold et conformité RGPD</div>
        </div>
        <SegmentedTabs<Tab> label="Section" value={tab} onChange={setTab} options={[
          ["qualite", "Qualité"], ["catalogue", "Catalogue"], ["lignage", "Lignage"], ["rgpd", "RGPD"],
        ] as const} />
      </div>
      <section className="card">
        {tab === "qualite" && <Quality />}
        {tab !== "qualite" && !catalog && <Skeleton />}
        {tab === "catalogue" && catalog && <CatalogTable catalog={catalog} />}
        {tab === "lignage" && catalog && <Lineage catalog={catalog} />}
        {tab === "rgpd" && catalog && <Rgpd catalog={catalog} />}
      </section>
    </>
  );
}
