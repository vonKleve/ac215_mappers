import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { setSessionExpiredHandler, setSessionToken } from "@/api/client";
import type { Role, Session } from "@/api/endpoints";

/**
 * Who is signed in. The token lives in memory only, so reloading the page logs out.
 * The API client gets the token directly at login, so the next request already carries it.
 */
interface AuthContextValue {
  isAuthenticated: boolean;
  role: Role | null;
  patientId: string | null;
  label: string | null;
  login: (session: Session) => void;
  logout: (notice?: string) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null);
  const navigate = useNavigate();

  const login = useCallback((next: Session) => {
    setSessionToken(next.token);
    setSession(next);
  }, []);

  const logout = useCallback((notice?: string) => {
    setSessionToken(null);
    setSession(null);
    navigate(notice ? `/login?notice=${encodeURIComponent(notice)}` : "/login");
  }, [navigate]);

  // A 401 from any call means the session expired
  useEffect(() => {
    setSessionExpiredHandler(() => logout("Your session expired. Log in again."));
  }, [logout]);

  return (
    <AuthContext.Provider
      value={{
        isAuthenticated: session !== null,
        role: session?.role ?? null,
        patientId: session?.patient_id ?? null,
        label: session?.label ?? null,
        login,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within an AuthProvider");
  return ctx;
}
