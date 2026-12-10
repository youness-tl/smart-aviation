import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { ApiError, get, post, put } from "./api";

// Compte client : la session est un cookie HttpOnly posé par l'API (jamais lisible en JavaScript).

export interface Preferences {
  classe: "ECONOMY" | "BUSINESS";
  siege: "fenetre" | "couloir" | "indifferent";
  repas: "standard" | "vegetarien" | "halal" | "sans_gluten" | "enfant";
  notifications: boolean;
}

export interface Account {
  id: number;
  prenom: string;
  nom: string;
  email: string;
  telephone: string | null;
  preferences: Preferences;
  created_at: string;
}

export interface RegisterForm {
  prenom: string;
  nom: string;
  email: string;
  password: string;
  telephone?: string;
}

interface AuthState {
  user: Account | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<Account>;
  register: (form: RegisterForm) => Promise<Account>;
  logout: () => Promise<void>;
  update: (changes: Partial<Pick<Account, "prenom" | "nom" | "telephone">> & { preferences?: Partial<Preferences> }) => Promise<Account>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<Account | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    get<Account>("/auth/me")
      .then(setUser)
      .catch((e) => { if (!(e instanceof ApiError && e.status === 401)) console.warn(e); setUser(null); })
      .finally(() => setLoading(false));
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const u = await post<Account>("/auth/login", { email, password });
    setUser(u);
    return u;
  }, []);
  const register = useCallback(async (form: RegisterForm) => {
    const u = await post<Account>("/auth/register", { ...form, telephone: form.telephone || null });
    setUser(u);
    return u;
  }, []);
  const logout = useCallback(async () => {
    await post("/auth/logout", {}).catch(() => undefined);
    setUser(null);
  }, []);
  const update = useCallback<AuthState["update"]>(async (changes) => {
    const u = await put<Account>("/me/profile", changes);
    setUser(u);
    return u;
  }, []);

  return <AuthContext.Provider value={{ user, loading, login, register, logout, update }}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth hors de AuthProvider");
  return ctx;
}

/** Page réservée aux clients connectés : sinon, connexion puis retour à la page demandée (avec sa ?q=). */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) return <p className="muted">Chargement…</p>;
  if (!user) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/connexion?next=${next}`} replace />;
  }
  return <>{children}</>;
}

/** N'accepte qu'un chemin interne (« /chatbot?q=… ») comme destination après connexion. */
export function safeNext(raw: string | null): string {
  return raw && raw.startsWith("/") && !raw.startsWith("//") ? raw : "/mon-espace";
}
