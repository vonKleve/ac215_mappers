import {
  createContext,
  useContext,
  useState,
  useCallback,
  useRef,
  useEffect,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router-dom";
import { setTokenAccessor, registerSessionExpiryHandler } from "@/api/client";
import type { LoginResponse } from "@/api/types";

interface AuthState {
  token: string | null;
  expiresAt: string | null;
  role: "patient" | "admin" | null;
  patientId: string | null;
  label: string | null;
}

interface AuthContextValue extends AuthState {
  isAuthenticated: boolean;
  login: (session: LoginResponse) => void;
  logout: (notice?: string) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({
    token: null,
    expiresAt: null,
    role: null,
    patientId: null,
    label: null,
  });
  const navigate = useNavigate();

  // Keep a ref so the API client interceptor always reads the current token.
  // setTokenAccessor captures a closure; the ref makes it indirection-free.
  const tokenRef = useRef<string | null>(null);
  useEffect(() => {
    tokenRef.current = state.token;
  }, [state.token]);

  // Wire the interceptor once.
  useEffect(() => {
    setTokenAccessor(() => tokenRef.current);
    registerSessionExpiryHandler(() => {
      setState({ token: null, expiresAt: null, role: null, patientId: null, label: null });
      navigate("/login?notice=Your+session+expired.+Log+in+again.");
    });
  }, [navigate]);

  const login = useCallback((session: LoginResponse) => {
    // Set the ref now, not in the effect: a request started right after login must carry the token
    tokenRef.current = session.token;
    setState({
      token: session.token,
      expiresAt: session.expires_at,
      role: session.role,
      patientId: session.patient_id,
      label: session.label,
    });
  }, []);

  const logout = useCallback((notice?: string) => {
    tokenRef.current = null;
    setState({ token: null, expiresAt: null, role: null, patientId: null, label: null });
    const target = notice
      ? `/login?notice=${encodeURIComponent(notice)}`
      : "/login";
    navigate(target);
  }, [navigate]);

  return (
    <AuthContext.Provider
      value={{ ...state, isAuthenticated: state.token !== null, login, logout }}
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
