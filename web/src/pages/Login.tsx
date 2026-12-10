import { FormEvent, useState } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { safeNext, useAuth } from "../lib/auth";

/** Connexion (mode « login ») et inscription (mode « register ») : même carte, champs différents. */
export default function Login({ mode }: { mode: "login" | "register" }) {
  const { user, login, register } = useAuth();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const next = safeNext(params.get("next"));
  const [form, setForm] = useState({ prenom: "", nom: "", email: "", telephone: "", password: "", confirm: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const isRegister = mode === "register";

  if (user) return <Navigate to={next} replace />;

  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (isRegister && form.password !== form.confirm) {
      setError("Les deux mots de passe ne sont pas identiques.");
      return;
    }
    setBusy(true);
    try {
      if (isRegister) {
        await register({ prenom: form.prenom, nom: form.nom, email: form.email, password: form.password,
                         telephone: form.telephone });
      } else {
        await login(form.email, form.password);
      }
      navigate(next, { replace: true });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const other = `${isRegister ? "/connexion" : "/inscription"}${params.get("next") ? `?next=${encodeURIComponent(next)}` : ""}`;

  return (
    <div className="auth-page">
      <section className="card auth-card">
        <h1>{isRegister ? "Créer un compte" : "Connexion"}</h1>
        <p className="muted small">
          {isRegister
            ? "Votre compte garde vos conversations avec l'assistant, vos réservations et vos préférences de voyage."
            : "Accédez à votre espace client, à l'assistant et à vos réservations."}
        </p>
        <form onSubmit={submit} className="auth-form">
          {isRegister && (
            <div className="auth-row">
              <label>Prénom<input required maxLength={100} autoComplete="given-name" value={form.prenom} onChange={set("prenom")} /></label>
              <label>Nom<input required maxLength={100} autoComplete="family-name" value={form.nom} onChange={set("nom")} /></label>
            </div>
          )}
          <label>E-mail<input type="email" required maxLength={150} autoComplete="email" value={form.email} onChange={set("email")} /></label>
          {isRegister && (
            <label>Téléphone <span className="muted">(facultatif)</span>
              <input type="tel" maxLength={20} autoComplete="tel" value={form.telephone} onChange={set("telephone")} />
            </label>
          )}
          <label>Mot de passe
            <input type="password" required minLength={isRegister ? 8 : 1} maxLength={128}
                   autoComplete={isRegister ? "new-password" : "current-password"} value={form.password} onChange={set("password")} />
          </label>
          {isRegister && (
            <>
              <label>Confirmer le mot de passe
                <input type="password" required minLength={8} maxLength={128} autoComplete="new-password"
                       value={form.confirm} onChange={set("confirm")} />
              </label>
              <p className="small muted" style={{ margin: 0 }}>8 caractères minimum, avec au moins une lettre et un chiffre.</p>
            </>
          )}
          {error && <div className="error-box" role="alert">{error}</div>}
          <button type="submit" disabled={busy}>
            {busy ? "Un instant…" : isRegister ? "Créer mon compte" : "Se connecter"}
          </button>
        </form>
        <p className="small" style={{ marginBottom: 0 }}>
          {isRegister ? "Déjà un compte ? " : "Pas encore de compte ? "}
          <Link to={other}>{isRegister ? "Se connecter" : "Créer un compte"}</Link>
        </p>
        <p className="small muted" style={{ marginBottom: 0 }}>
          Projet de démonstration : n'utilisez pas un mot de passe qui protège un vrai compte.
        </p>
      </section>
    </div>
  );
}
